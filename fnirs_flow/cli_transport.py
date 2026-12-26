"""Loopback guided HTTP, receipt recovery, and exclusive JSON output."""

from __future__ import annotations

import ipaddress
import json
import math
import os
import re
from collections.abc import Callable
from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, OpenerDirector, ProxyHandler, Request, build_opener

from fnirs_flow.application.guided_contract import GUIDED_READ_VERSION_HEADER, GUIDED_WRITE_CONTRACT_HEADER


class _GuidedReadUnavailable(Exception):
    """The live endpoint did not advertise the guided read protocol."""


class _GuidedWriteUnavailable(Exception):
    """The checked write route rejected the request before execution."""


class _WriteOutcomeUnknown(ConnectionError):
    """The response did not establish whether the write committed."""


class _InvalidGuidedResponse(ValueError):
    """The service sent a response outside the guided JSON contract."""


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TaskClient:
    def __init__(
        self, url: str, timeout: float, *, opener_factory: Callable[..., OpenerDirector] = build_opener,
    ) -> None:
        parts = urlsplit(url)
        host = parts.hostname
        if (
            parts.scheme not in {"http", "https"} or not host
            or parts.username is not None or parts.password is not None
            or parts.path not in {"", "/"} or parts.query or parts.fragment
        ):
            raise ValueError("--api-url must be a local HTTP server origin, such as http://127.0.0.1:8000")
        if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
            raise ValueError("--api-url must point to a loopback address")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("--timeout must be a positive number of seconds")
        self.origin = url.rstrip("/")
        self.timeout = timeout
        self.opener = opener_factory(ProxyHandler({}), _NoRedirects())
        self.headers = {"Accept": "application/json"}
        if key := os.environ.get("FNIRS_API_KEY"):
            self.headers["X-API-Key"] = key
        self.checked_write: tuple[str, str, str] | None = None

    def request(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, timeout: float | None = None,
        creation_key: str = "",
    ) -> dict[str, Any]:
        headers = dict(self.headers)
        if creation_key:
            headers["Idempotency-Key"] = creation_key
        if body is not None:
            headers["Content-Type"] = "application/json"
        digest = None
        if method == "POST" and self.checked_write is not None:
            canonical, alternate, expected_contract = self.checked_write
            route, separator, query = path.partition("?")
            if route == canonical:
                path = alternate + separator + query
                digest = expected_contract
                headers[GUIDED_WRITE_CONTRACT_HEADER] = digest
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Guided requests require a path on the configured origin.")
        request = Request(self.origin + path, method=method, headers=headers,
                          data=json.dumps(body).encode("utf-8") if body is not None else None)
        try:
            with self.opener.open(request, timeout=self.timeout if timeout is None else timeout) as response:
                if (
                    "/guided-task/read/v1/" in path.partition("?")[0]
                    and response.headers.get(GUIDED_READ_VERSION_HEADER) != "1"
                ):
                    raise _GuidedReadUnavailable
                if digest and response.headers.get(GUIDED_WRITE_CONTRACT_HEADER) != digest:
                    raise ConnectionError("The write response did not confirm its contract.")
                value = json.load(response)
        except HTTPError as exc:
            if digest and exc.code in (405, 412):
                _check_write_fallback(exc)
            raise
        if not isinstance(value, dict):
            raise _InvalidGuidedResponse("The guided API returned a response other than a JSON object")
        return value


def _check_write_fallback(exc: HTTPError) -> None:
    try:
        body = _read_http_error(exc)
    except (OSError, IncompleteRead):
        body = b""
    detail = _http_error_payload(body).get("detail")
    if (
        exc.code == 405 and detail == "Method Not Allowed" and exc.headers.get("Allow", "").strip() == "GET"
        or exc.code == 412 and detail == {"code": "GUIDED_WRITE_CONTRACT_MISMATCH"}
    ):
        raise _GuidedWriteUnavailable from exc
    raise HTTPError(exc.url, exc.code, exc.msg, exc.headers, BytesIO(body)) from exc


def _request_for_action(
    catalog: dict[str, Any], name: str, project_id: str | None, values: dict[str, Any],
    *, prefer_receipt: bool = False, full_output: bool = False,
) -> tuple[str, str, dict[str, Any] | None]:
    entry = next((item for item in catalog["actions"] if item["tool"]["function"]["name"] == name), None)
    if entry is None:
        raise ValueError(f"Unknown guided action {name!r}. Use 'task actions' to list available actions.")
    schema = entry["tool"]["function"]["parameters"]
    view = schema["properties"].get("view")
    view_options = view.get("enum", []) if view is not None else []
    if full_output:
        if values.get("view", "full") not in ("receipt", "full"):
            raise ValueError("Invalid status view. Use 'receipt' or 'full'.")
        if view_options and "full" not in view_options:
            raise ValueError("The server does not offer the full status view required by --output.")
        values = dict(values)
        if view is None:
            # Older servers return the full status without a view parameter.
            values.pop("view", None)
        else:
            values["view"] = "full"
    elif prefer_receipt and "receipt" in view_options and "view" not in values:
        values = {**values, "view": "receipt"}
    extra = values.keys() - schema["properties"].keys()
    missing = set(schema["required"]) - values.keys()
    if extra or missing:
        raise ValueError(f"Invalid action input. Missing: {', '.join(sorted(missing)) or 'none'}. "
                         f"Unknown: {', '.join(sorted(extra)) or 'none'}. "
                         f"Allowed: {', '.join(sorted(schema['properties'])) or 'none'}.")
    binding = entry["http"]
    method, path = binding["method"], binding["path"]
    scoped_creation = name == "create_project" and method == "POST" and path == "/api/guided-task/projects"
    if method not in {"GET", "POST"} or (
        not scoped_creation and not re.fullmatch(r"/api/projects(?:/[A-Za-z0-9_{}-]+)*", path)
    ):
        raise ValueError("The server supplied an invalid guided action route")
    if "{project_id}" in path:
        if not project_id:
            raise ValueError("This action requires --project-id")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", project_id):
            raise ValueError("Invalid project ID")
        path = path.replace("{project_id}", project_id)
    elif project_id is not None:
        raise ValueError("This action does not take --project-id")
    arguments = binding["arguments"]
    for key in arguments["path"]:
        value = str(values[key])
        if value in {".", ".."}:
            raise ValueError(f"Invalid path argument {key!r}")
        path = path.replace("{" + key + "}", quote(value, safe=""))
    query = {key: values[key] for key in arguments["query"] if key in values}
    if name == "read_task_state" and "record_ids" in query:
        record_ids = query["record_ids"]
        if (
            not isinstance(record_ids, list) or not record_ids
            or not all(isinstance(record_id, str) and record_id for record_id in record_ids)
            or len(set(record_ids)) != len(record_ids) or query.get("record_id")
        ):
            raise ValueError("Use record_ids with distinct, nonempty IDs, or one record_id.")
        path += "?" + urlencode([("record_ids", record_id) for record_id in record_ids])
    elif query:
        path += "?" + urlencode(query)
    body = {key: values[key] for key in arguments["body"] if key in values} if method == "POST" else None
    return method, path, body


_TRANSPORT_ERRORS = (URLError, ConnectionError, TimeoutError, IncompleteRead, json.JSONDecodeError)


_TRANSIENT_HTTP = frozenset({502, 503, 504})


_TERMINAL_STATUSES = {"completed", "partial", "failed", "cancelled"}


_RECEIPT_BYTES = 8192


def _read_http_error(exc: HTTPError) -> bytes:
    with exc:
        body = exc.read(_RECEIPT_BYTES) if exc.fp is not None else b""
    return body if len(body) < _RECEIPT_BYTES else b""


def _http_error_payload(body: bytes) -> dict[str, Any]:
    try:
        reply = json.loads(body)
    except ValueError:
        return {}
    return reply if isinstance(reply, dict) else {}


def _post_for_recovery(
    client: TaskClient, path: str, body: dict[str, Any], *, creation_key: str = "",
) -> dict[str, Any]:
    try:
        if creation_key:
            return client.request("POST", path, body, creation_key=creation_key)
        return client.request("POST", path, body)
    except HTTPError as exc:
        if exc.code not in _TRANSIENT_HTTP:
            raise
        # A gateway error may arrive after the service accepted the write.
        exc.close()
        raise _WriteOutcomeUnknown(f"HTTP {exc.code} did not confirm the write outcome.") from exc
    except (*_TRANSPORT_ERRORS, _InvalidGuidedResponse) as exc:
        raise _WriteOutcomeUnknown("The write response was interrupted or invalid.") from exc


def _read_with_retries(
    client: TaskClient, path: str, retryable: tuple[tuple[int, str], ...] = (),
    *, wait_while: Callable[[dict[str, Any]], bool] | None = None, creation_key: str = "",
    deadline: float | None = None, initial_delay: float = 0.25, server_wait: float = 0,
    clock: Callable[[], float] = monotonic, pause_for: Callable[[float], None] = sleep,
) -> dict[str, Any] | None:
    base_path, _, query = path.partition("?")
    # Keep repeated record IDs and their order when adjusting the long-poll deadline.
    fields = parse_qsl(query, keep_blank_values=True) if server_wait else []
    waits = [value for key, value in fields if key == "wait_seconds"]
    params = [(key, value) for key, value in fields if key != "wait_seconds"]
    if len(waits) > 1:
        raise ValueError("wait_seconds may be specified only once.")
    if waits:
        requested_wait = float(waits[0])
        if not 0 <= requested_wait <= server_wait:
            raise ValueError("wait_seconds is outside the server's supported range.")
        server_wait = requested_wait
        path = base_path + ("?" + urlencode(params) if params else "")
    if deadline is None:
        deadline = clock() + client.timeout
    delay = initial_delay
    while (started := clock()) < deadline:
        remaining = deadline - started
        # Leave time for the server to serialize the receipt before the client deadline.
        wait = int(min(server_wait, max(remaining - 0.2, 0)) * 1000) / 1000
        route = f"{base_path}?{urlencode([*params, ('wait_seconds', wait)])}" if wait else path
        pause = delay
        try:
            if creation_key:
                receipt = client.request("GET", route, timeout=remaining, creation_key=creation_key)
            else:
                receipt = client.request("GET", route, timeout=remaining)
        except HTTPError as exc:
            if exc.code in _TRANSIENT_HTTP:
                exc.close()
            elif any(status == exc.code for status, _ in retryable):
                try:
                    body = _read_http_error(exc)
                except (ConnectionError, TimeoutError, IncompleteRead):
                    pass
                else:
                    detail = _http_error_payload(body).get("detail")
                    if not isinstance(detail, dict) or (exc.code, detail.get("code")) not in retryable:
                        raise HTTPError(exc.url, exc.code, exc.msg, exc.headers, BytesIO(body)) from exc
            else:
                raise
        except _TRANSPORT_ERRORS:
            pass  # Retry the same receipt lookup within the read deadline.
        else:
            if clock() >= deadline:
                break
            if wait_while is None or not wait_while(receipt):
                return receipt
            if wait:
                pause = max(0, delay - (clock() - started))
        pause_for(max(0, min(pause, deadline - clock())))
        delay = min(delay * 2, 1)
    return None


def _status_details_header(result: dict[str, Any]) -> dict[str, Any]:
    return {
        field: result[field]
        for field in ("attempt_id", "project_id", "confirmation_id", "snapshot_id", "status", "status_url",
                      "next_request", "details_request", "error_code")
        if field in result
    }


def _compact_json(value: dict[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"))


def idempotency_digest(key: str) -> str:
    """Identify a received submission by its original idempotency key."""
    return sha256(key.encode("utf-8")).hexdigest()


def _fits_receipt(value: dict[str, Any]) -> bool:
    return len(_compact_json(value).encode("utf-8")) < _RECEIPT_BYTES


def _write_receipt_file(result: dict[str, Any], destination: Path) -> tuple[Path, bytes]:
    output = destination.expanduser().absolute()
    data = (_compact_json(result) + "\n").encode("utf-8")
    stream = output.open("xb")
    try:
        with stream:
            stream.write(data)
    except OSError:
        output.unlink(missing_ok=True)
        raise
    return output, data


def _export_evidence_summary(evidence: dict[str, Any]) -> dict[str, Any]:
    summary = {field: evidence[field] for field in ("include_history", "result_table_count") if field in evidence}
    if isinstance(method := evidence.get("method_evidence"), dict):
        method_summary = {field: method[field] for field in (
            "confirmation_id", "execution_plan_sha256",
        ) if field in method}
        recordings = method.get("recordings")
        if isinstance(recordings, list) and all(isinstance(row, dict) for row in recordings):
            method_summary["short_channel_completed"] = sum(
                row.get("short_channel_status") == "completed" for row in recordings
            )
        summary["method_evidence"] = method_summary
    return summary


def _save_export_details(result: dict[str, Any], destination: Path, project_id: str) -> dict[str, Any]:
    receipt = {field: result[field] for field in (
        "project_id", "run_id", "snapshot_id", "package_path", "verified", "export_recovered",
    ) if field in result}
    package_path = result.get("package_path")
    if result.get("project_id") != project_id or not isinstance(package_path, str) or not package_path:
        return {**receipt, "details_status": "unavailable"}
    try:
        output, data = _write_receipt_file(result, destination)
    except OSError as exc:
        return {**receipt, "details_status": "write_failed", "details_error": str(exc)}
    receipt.update(details_status="saved", details_path=str(output), details_sha256=sha256(data).hexdigest())
    if isinstance(evidence := result.get("run_evidence"), dict):
        with_evidence = {**receipt, "run_evidence": _export_evidence_summary(evidence)}
        if _fits_receipt(with_evidence):
            return with_evidence
    return receipt


def _save_status_details(
    result: dict[str, Any], destination: Path, *, recovering_submission: bool = False,
) -> dict[str, Any]:
    if result.get("view") == "receipt":
        raise ValueError("The server returned a brief receipt. No full status file was written.")
    output, data = _write_receipt_file(result, destination)
    receipt = {"details_path": str(output), **_status_details_header(result)}
    if recovering_submission:
        receipt["details_sha256"] = sha256(data).hexdigest()
        receipt.update({field: result[field] for field in (
            "submission_digest", "submission_scope", "export_status", "export_http_status",
        ) if field in result})
        if result.get("export_status") == "available":
            exported = result["export_receipt"]
            receipt["export_receipt"] = {field: exported[field] for field in (
                "project_id", "run_id", "snapshot_id", "package_path", "verified",
            )}
    if isinstance(details := result.get("result"), dict):
        receipt["result"] = {field: details[field] for field in ("total_runs", "successful", "failed")
                             if field in details}
        from fnirs_flow.application.execution_receipts import summarize_execution_result
        from fnirs_flow.application.models import ExecuteResult

        try:
            condensed = summarize_execution_result(ExecuteResult.model_validate(details)).model_dump(mode="json")
        except ValueError:
            pass
        else:
            expanded = {**receipt, "result": condensed}
            # Keep long recording lists and failure details in the saved file.
            if _fits_receipt(expanded):
                receipt = expanded
    if "export_receipt" in receipt:
        summary = _export_evidence_summary(result["export_receipt"]["run_evidence"])
        with_evidence = {**receipt, "export_receipt": {
            **receipt["export_receipt"], "run_evidence": summary,
        }}
        if _fits_receipt(with_evidence):
            return with_evidence
    return receipt


def _save_submission_details(status: dict[str, Any], destination: Path) -> dict[str, Any]:
    if status.get("status") not in _TERMINAL_STATUSES:
        return {**status, "details_status": "pending"}
    if status.get("view") == "receipt" or (
        status["status"] == "completed" and not isinstance(status.get("result"), dict)
    ):
        return {**status, "details_status": "unavailable"}
    try:
        receipt = _save_status_details(status, destination)
    except OSError as exc:
        receipt = {**_status_details_header(status), "details_status": "write_failed", "details_error": str(exc)}
    else:
        receipt["details_status"] = "saved"
    return {**receipt, **{field: status[field] for field in (
        "submission_digest", "submission_scope", "submission_recovered",
    ) if field in status}}


def _save_task_state(
    state: dict[str, Any], destination: Path, *, preserve_binding: bool = False,
) -> dict[str, Any]:
    receipt = _status_details_header(state)
    receipt.update({field: state[field] for field in (
        "active", "revision", "dataset_id", "record_id", "next_action", "binding_recovered",
        "preflight_status", "preflight_http_status",
    ) if field in state})
    if isinstance(records := state.get("records"), list):
        receipt["record_count"] = len(records)
    batch = state.get("batch_preflight")
    inspected = batch.get("inspections") if isinstance(batch, dict) else state.get("inspections")
    if isinstance(inspected, list):
        receipt["inspection_count"] = len(inspected)
    try:
        output, data = _write_receipt_file(state, destination)
    except OSError as exc:
        if not preserve_binding:
            raise
        return {**receipt, "details_status": "write_failed", "details_error": str(exc)}
    return {
        **receipt, "details_status": "saved", "details_path": str(output), "details_sha256": sha256(data).hexdigest(),
    }


def _unused_output_path(filename: str) -> Path:
    output = Path(filename).expanduser().absolute()
    if os.path.lexists(output):
        raise ValueError(f"Output file already exists: {output}")
    if not output.parent.is_dir():
        raise ValueError(f"Output directory does not exist: {output.parent}")
    return output
