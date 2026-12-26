"""Terminal client for the local guided-analysis service."""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import sys
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import build_opener
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fnirs_flow.application.guided_contract import (
    GUIDED_HOST_ACTIONS,
    GUIDED_OPERATOR_HEADER,
    guided_formal_path,
    guided_write_contract,
    guided_write_v1,
)
from fnirs_flow.application.guided_writes import guided_write_sha256
from fnirs_flow.application.run_exports import run_export_request
from fnirs_flow.cli_transport import (
    _TERMINAL_STATUSES,
    _TRANSPORT_ERRORS,
    TaskClient,
    _compact_json,
    _fits_receipt,
    _GuidedReadUnavailable,
    _GuidedWriteUnavailable,
    _http_error_payload,
    _post_for_recovery,
    _read_http_error,
    _request_for_action,
    _save_export_details,
    _save_status_details,
    _save_submission_details,
    _save_task_state,
    _unused_output_path,
    _write_receipt_file,
    _WriteOutcomeUnknown,
    idempotency_digest,
)
from fnirs_flow.cli_transport import (
    _read_with_retries as _poll_receipt,
)


class _TaskClient(TaskClient):
    """Keep the guided command's request and opener hooks available."""

    def __init__(self, url: str, timeout: float) -> None:
        super().__init__(url, timeout, opener_factory=build_opener)

    def authenticate_operator(self) -> None:
        token = os.environ.get("FNIRS_GUIDED_OPERATOR_TOKEN")
        if not token:
            raise ValueError("The authorized host must provide FNIRS_GUIDED_OPERATOR_TOKEN for this action.")
        self.headers[GUIDED_OPERATOR_HEADER] = token


def _read_with_retries(
    client: _TaskClient, path: str, retryable: tuple[tuple[int, str], ...] = (),
    *, wait_while: Callable[[dict[str, Any]], bool] | None = None, creation_key: str = "",
    deadline: float | None = None, initial_delay: float = 0.25, server_wait: float = 0,
) -> dict[str, Any] | None:
    return _poll_receipt(
        client, path, retryable, wait_while=wait_while, creation_key=creation_key,
        deadline=deadline, initial_delay=initial_delay, server_wait=server_wait,
        clock=monotonic, pause_for=sleep,
    )


_READ_ACTIONS = {"read_preview", "read_formal"}
_SUBMISSION_ACTIONS = {"start_preview", "start_formal"}
_EXPORT_ACTIONS = {"export_formal", "read_export"}
_SAVED_RECEIPT_ACTIONS = {"recover_submission", "read_export"}
# Path, required fields, path parameters, query parameters.
_GUIDED_READ_V1 = {
    "read_task_state": ("state", (), (), ("record_id", "record_ids")),
    "read_task_plan": ("plan", (), (), ("view",)),
    "read_confirmation": ("confirmation", (), (), ("view",)),
    "read_preview": ("previews/{attempt_id}", ("attempt_id",), ("attempt_id",), ("view", "wait_seconds")),
    "read_formal": ("attempts/{attempt_id}", ("attempt_id",), ("attempt_id",), ("view", "wait_seconds")),
    "recover_submission": ("submission", ("idempotency_key",), (), ("idempotency_key", "view")),
    "read_export": ("export-package", ("run_id",), (), ("run_id",)),
}
_CREATION_RECEIPT_PATH = "/api/projects/creation/receipt"
_READ_ONLY_ACTIONS = _READ_ACTIONS | _SAVED_RECEIPT_ACTIONS | {
    "read_task_state", "read_task_plan", "read_confirmation", "read_task_history",
}
_RECEIPT_ACTIONS = _READ_ACTIONS | _SUBMISSION_ACTIONS | {
    "prepare_task", "read_task_plan", "confirm_task", "read_confirmation", "recover_submission",
}
_ATTEMPT_STATUSES = _TERMINAL_STATUSES | {"queued", "running", "cancelling"}


def _submission_identity(action: str, project_id: str, body: dict[str, Any]) -> dict[str, str]:
    scope = f"preview:{body['record_id']}" if action == "start_preview" else f"formal:{body['preview_id']}"
    return {
        "project_id": project_id, "confirmation_id": body["confirmation_id"], "submission_scope": scope,
        "submission_digest": idempotency_digest(body["idempotency_key"]),
    }


def _attempt_status(attempt: dict[str, Any], attempt_id: str, project_id: str | None) -> str:
    if attempt.get("attempt_id") != attempt_id or attempt.get("project_id", project_id) != project_id:
        raise ValueError("The returned status does not match the requested project and attempt ID.")
    status = attempt.get("status")
    if not isinstance(status, str) or status not in _ATTEMPT_STATUSES:
        raise ValueError(f"The guided API returned an unknown attempt status: {status!r}")
    return status


def _wait_for_attempt(
    client: _TaskClient, path: str, attempt_id: str, project_id: str | None,
    *, expected_submission: dict[str, str] | None = None, server_wait: float = 0,
) -> dict[str, Any]:
    def pending(attempt: dict[str, Any]) -> bool:
        status = _attempt_status(attempt, attempt_id, project_id)
        if expected_submission and any(attempt.get(key) != value for key, value in expected_submission.items()):
            raise ValueError(f"The returned status does not match the accepted submission for {attempt_id}.")
        return status not in _TERMINAL_STATUSES

    attempt = _read_with_retries(client, path, wait_while=pending, initial_delay=1.0, server_wait=server_wait)
    if attempt is not None:
        return attempt
    raise TimeoutError("Wait timed out. Read the same attempt ID again to continue checking its status.")


def _read_recovery_receipt(
    client: _TaskClient, path: str, *, interrupted: str, timed_out: str,
    retryable: tuple[tuple[int, str], ...] = (), wait_while: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    try:
        receipt = _read_with_retries(client, path, retryable, wait_while=wait_while)
    except (OSError, IncompleteRead, ValueError) as exc:
        raise ValueError(interrupted) from exc
    if receipt is None:
        raise TimeoutError(timed_out)
    return receipt


def _submit_with_recovery(
    client: _TaskClient, action: str, project_id: str, path: str, body: dict[str, Any], *, view: str | None,
) -> dict[str, Any]:
    try:
        return _post_for_recovery(client, path, body)
    except _WriteOutcomeUnknown as lost:
        query = {"idempotency_key": body["idempotency_key"]}
        if view is not None:
            query["view"] = view
        lookup = f"/api/projects/{project_id}/guided-task/submission?{urlencode(query)}"
        guidance = "Use 'task recover_submission' with the same project and original idempotency_key."
        receipt = _read_recovery_receipt(
            client, lookup, retryable=((404, "TASK_SUBMISSION_NOT_FOUND"),),
            interrupted=f"Submission response was interrupted and acceptance is unknown. {guidance}",
            timed_out=f"Timed out waiting for the submission receipt. {guidance}",
        )
        expected = _submission_identity(action, project_id, body)
        attempt_id = receipt.get("attempt_id")
        if not _valid_attempt_id(attempt_id) or any(receipt.get(key) != value for key, value in expected.items()):
            raise ValueError(
                "Submission response was interrupted and the saved receipt does not match this submission. "
                "Check the confirmation, scope and original idempotency_key before proceeding."
            ) from lost
        return {**receipt, "submission_recovered": True}


def _wait_for_submitted_attempt(
    client: _TaskClient, action: str, project_id: str, body: dict[str, Any], receipt: dict[str, Any],
    *, view: str | None, server_wait: float,
) -> dict[str, Any]:
    preview = action == "start_preview"
    expected = _submission_identity(action, project_id, body)
    attempt_id = receipt.get("attempt_id")
    if not isinstance(attempt_id, str) or not _valid_attempt_id(attempt_id):
        raise ValueError(
            "The submission response has no valid attempt ID. Use 'task recover_submission' with the original key."
        )
    path = f"/api/projects/{project_id}/guided-task/previews/{attempt_id}" if preview else (
        guided_formal_path(project_id, attempt_id)
    )
    if not preview and receipt.get("status_url") == f"/api/projects/{project_id}/attempts/{attempt_id}":
        path = receipt["status_url"]
    expected["status_url"] = path
    if any(receipt.get(key) != value for key, value in expected.items()):
        raise ValueError(f"The receipt for {attempt_id} does not match the submitted project, scope or status path.")
    if _attempt_status(receipt, attempt_id, project_id) in _TERMINAL_STATUSES:
        return receipt
    if view is not None:
        path += "?" + urlencode({"view": view})
    try:
        result = _wait_for_attempt(
            client, path, attempt_id, project_id, expected_submission=expected, server_wait=server_wait,
        )
    except TimeoutError:
        return {**receipt, "wait_status": "timed_out"}
    except HTTPError as exc:
        exc.close()
        return {**receipt, "wait_status": "status_unavailable", "wait_http_status": exc.code}
    if receipt.get("submission_recovered"):
        return {**result, "submission_recovered": True}
    return result


def _start_with_recovery(
    client: _TaskClient, project_id: str, path: str, body: dict[str, Any],
) -> dict[str, Any]:
    try:
        return _post_for_recovery(client, path, body)
    except _WriteOutcomeUnknown as lost:
        mode, revision = body.get("mode"), body.get("revision")
        guidance = "Use 'task read_task_state' on the same project and verify its mode and revision."
        if mode not in ("own", "example") or type(revision) is not int or revision < 0:
            raise ValueError(f"Startup response was interrupted. {guidance}") from lost

        lookup = f"/api/projects/{project_id}/guided-task"
        state = _read_recovery_receipt(
            client, lookup, wait_while=lambda state: (
                state.get("active") is False and type(state.get("revision")) is int and state["revision"] == revision
            ),
            interrupted=f"Startup response was interrupted. {guidance}",
            timed_out=f"Timed out waiting for the guided task to start. {guidance}",
        )
        bind_request = {
            "action": "bind_task_data", "method": "POST", "path": f"{lookup}/bind",
            "body": {"revision": revision + 1},
        }
        digest = guided_write_sha256(project_id, "start_guided_task", body)
        if (
            state.get("active") is not True or state.get("mode") != mode
            or type(state.get("revision")) is not int or state["revision"] != revision + 1
            or state.get("next_request") != bind_request
            or state.get("guided_write_sha256") not in (None, digest)
        ):
            raise ValueError(f"Startup state does not match the requested mode and revision. {guidance}") from lost
        return {"startup_state_recovered": True, **state}


def _setup_write_with_recovery(
    client: _TaskClient, action: str, project_id: str, path: str, body: dict[str, Any], *, preflight: bool = False,
) -> dict[str, Any]:
    try:
        result = _post_for_recovery(client, path, body)
    except _WriteOutcomeUnknown as lost:
        task_path = f"/api/projects/{project_id}/guided-task"
        binding = action == "bind_task_data"
        read_action = "read_task_state" if binding else "read_task_plan"
        guidance = f"Use 'task {read_action}' on the same project to verify the saved inputs and revision."
        revision = body.get("revision")
        if type(revision) is not int or revision < 0:
            raise ValueError(f"The {action} response was interrupted. {guidance}") from lost
        digest = guided_write_sha256(project_id, action, body)
        deadline = monotonic() + client.timeout
        if binding and preflight:
            recovered = _read_bound_preflight_recovery(client, project_id, revision, digest, deadline)
            if recovered is not None:
                return recovered
        _, separator, query = path.partition("?")
        preparation = None
        if not binding:
            params = {**dict(parse_qsl(query)), "base_revision": revision, "request_sha256": digest}
            combined = f"{task_path}/read/v1/preparation?{urlencode(params)}"
            try:
                preparation = _try_versioned_read(lambda: _read_with_retries(
                    client, combined, deadline=deadline, wait_while=lambda state: (
                        state.get("project_id") == project_id and state.get("status") == "pending"
                        and type(state.get("revision")) is int and state["revision"] == revision
                        and state.get("request_sha256") is None and state.get("plan") is None
                    ),
                ))
            except HTTPError:
                raise
            except (OSError, IncompleteRead, ValueError):
                raise ValueError(f"The {action} response was interrupted. {guidance}") from lost
        if preparation is None:
            try:
                state = _read_with_retries(
                    client, task_path, wait_while=lambda state: state.get("revision") == revision, deadline=deadline,
                )
            except (OSError, IncompleteRead, ValueError):
                raise ValueError(f"The {action} response was interrupted. {guidance}") from lost
            if state is None or not _matches_guided_write(state, revision, digest):
                raise ValueError(f"No saved revision matches the interrupted {action} request. {guidance}") from lost
            if binding:
                recovered_state = {"binding_recovered": True, **state}
                if preflight:
                    return _preflight_after_binding(client, project_id, body, recovered_state)
                return recovered_state
            try:
                plan = _read_with_retries(client, f"{task_path}/plan{separator}{query}", deadline=deadline)
            except (OSError, IncompleteRead, ValueError):
                raise ValueError(f"The prepared plan could not be read. {guidance}") from lost
        else:
            if (
                preparation.get("status") != "prepared" or preparation.get("project_id") != project_id
                or type(preparation.get("revision")) is not int or preparation["revision"] != revision + 1
                or preparation.get("request_sha256") != digest or not isinstance(preparation.get("plan"), dict)
            ):
                raise ValueError(f"No saved revision matches the interrupted {action} request. {guidance}") from lost
            plan = preparation["plan"]
        request = plan.get("next_request") if plan else None
        scope_fields = ("plan_id", "preview_record_id", "formal_record_ids")
        if (
            plan is None or type(plan.get("revision")) is not int or plan["revision"] != revision + 1
            or not plan.get("plan_id")
            or plan.get("preview_record_id") != body.get("record_id")
            or plan.get("short_channel") != body.get("short_channel")
            or not isinstance(request, dict) or request.get("action") != "confirm_task"
            or request.get("method") != "POST" or request.get("path") != f"{task_path}/confirmation"
            or request.get("body") != {key: plan.get(key) for key in scope_fields}
        ):
            raise ValueError(f"The plan does not match the revision saved by preparation. {guidance}") from lost
        return {"preparation_recovered": True, **plan}
    return _preflight_after_binding(client, project_id, body, result) if preflight else result


def _matches_guided_write(state: dict[str, Any], base_revision: int, digest: str) -> bool:
    return (
        state.get("active") is True and type(state.get("revision")) is int
        and state["revision"] == base_revision + 1 and state.get("guided_write_sha256") == digest
    )


def _valid_attempt_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value) is not None


def _read_bound_preflight_recovery(
    client: _TaskClient, project_id: str, revision: int, digest: str, deadline: float,
) -> dict[str, Any] | None:
    task = f"/api/projects/{project_id}/guided-task"
    params = urlencode({"base_revision": revision, "request_sha256": digest})
    path = f"{task}/read/v1/binding-preflight?{params}"

    def pending(reply: dict[str, Any]) -> bool:
        state = reply.get("state")
        return (
            reply.get("project_id") == project_id and isinstance(state, dict) and state.get("active") is True
            and state.get("project_id", project_id) == project_id
            and type(state.get("revision")) is int and state["revision"] == revision
            and reply.get("batch_preflight") is None
        )

    reply = _try_versioned_read(lambda: _read_with_retries(client, path, wait_while=pending, deadline=deadline))
    if reply is None:
        return None
    state = reply.get("state")
    if (
        reply.get("project_id") != project_id or not isinstance(state, dict)
        or state.get("project_id", project_id) != project_id or not _matches_guided_write(state, revision, digest)
    ):
        raise ValueError("No saved revision matches bind_task_data. Use 'task read_task_state' before proceeding.")
    state = {**state, "binding_recovered": True}
    record_ids = _bound_record_ids(state)
    if record_ids is None:
        return {**state, "preflight_status": "binding_unverified"}
    return _finish_preflight(project_id, state, record_ids, reply.get("batch_preflight"))


def _preflight_after_binding(
    client: _TaskClient, project_id: str, body: dict[str, Any], binding: dict[str, Any],
) -> dict[str, Any]:
    revision = body.get("revision")
    digest = guided_write_sha256(project_id, "bind_task_data", body)
    if type(revision) is not int or not _matches_guided_write(binding, revision, digest):
        return {**binding, "preflight_status": "binding_unverified"}
    return _preflight_bound_records(client, project_id, binding, unverified="binding_unverified")


def _preflight_from_state(
    client: _TaskClient, project_id: str, state: dict[str, Any],
) -> dict[str, Any]:
    if status := _preflight_state_status(project_id, state):
        return {**state, "preflight_status": status}
    return _preflight_bound_records(client, project_id, state, unverified="unverified")


def _preflight_state_status(project_id: str, state: dict[str, Any]) -> str | None:
    if state.get("active") is not True or state.get("records") == []:
        return "not_ready"
    request = state.get("next_request")
    if (
        type(state.get("revision")) is not int or state.get("project_id", project_id) != project_id
        or not isinstance(request, dict) or request.get("action") != "read_task_state"
        or request.get("method") != "GET" or request.get("path") != f"/api/projects/{project_id}/guided-task"
    ):
        return "unverified"
    return None


def _bound_record_ids(state: dict[str, Any]) -> list[str] | None:
    records = state.get("records")
    if not isinstance(records, list) or not records or not all(isinstance(row, dict) for row in records):
        return None
    record_ids = [row.get("record_id") for row in records]
    if not all(isinstance(value, str) and value for value in record_ids) or len(set(record_ids)) != len(record_ids):
        return None
    return record_ids


def _preflight_bound_records(
    client: _TaskClient, project_id: str, state: dict[str, Any], *, unverified: str,
) -> dict[str, Any]:
    record_ids = _bound_record_ids(state)
    if record_ids is None:
        return {**state, "preflight_status": unverified}

    task = f"/api/projects/{project_id}/guided-task"
    query = urlencode([("record_ids", record_id) for record_id in record_ids])
    try:
        batch = _read_with_retries(client, f"{task}?{query}")
    except HTTPError as exc:
        exc.close()
        return {**state, "preflight_status": "unavailable", "preflight_http_status": exc.code}
    except (OSError, ValueError, IncompleteRead):
        return {**state, "preflight_status": "unavailable"}
    if batch is None:
        return {**state, "preflight_status": "timed_out"}
    return _finish_preflight(project_id, state, record_ids, batch)


def _finish_preflight(
    project_id: str, state: dict[str, Any], record_ids: list[str], batch: object,
) -> dict[str, Any]:
    if not isinstance(batch, dict) or batch.get("project_id") != project_id or type(batch.get("revision")) is not int:
        return {**state, "preflight_status": "unverified"}
    if batch["revision"] != state["revision"]:
        return {**state, "preflight_status": "revision_changed"}
    inspections = batch.get("inspections")
    if (
        not isinstance(inspections, list)
        or not all(isinstance(row, dict) and isinstance(row.get("diagnostics"), list) for row in inspections)
        or [row.get("record_id") for row in inspections] != record_ids
    ):
        return {**state, "preflight_status": "unverified"}
    if any(row["diagnostics"] for row in inspections):
        return {**state, "preflight_status": "diagnostics", "batch_preflight": batch}
    return {
        **state, "preflight_status": "completed", "batch_preflight": batch,
        "next_action": "prepare",
        "next_request": {"action": "prepare_task", "method": "POST",
                         "path": f"/api/projects/{project_id}/guided-task/prepare",
                         "body": {"revision": batch["revision"]},
                         "required_fields": ["record_id", "positive", "negative", "short_channel"]},
    }


def _confirm_with_recovery(
    client: _TaskClient, project_id: str, path: str, body: dict[str, Any],
) -> dict[str, Any]:
    try:
        return _post_for_recovery(client, path, body)
    except _WriteOutcomeUnknown as lost:
        guidance = "Use 'task read_confirmation' on the same project and verify the approved plan and scope."
        receipt = _read_recovery_receipt(
            client, path, wait_while=lambda state: (
                state.get("status") == "missing" and "confirmation" in state and state["confirmation"] is None
            ),
            interrupted=f"Confirmation response was interrupted. {guidance}",
            timed_out=f"Timed out waiting for the confirmation. {guidance}",
        )

        saved = receipt.get("confirmation")
        plan = saved.get("plan") if isinstance(saved, dict) else None
        approver = body.get("approved_by")
        requested_records = body.get("formal_record_ids")
        saved_records = plan.get("formal_record_ids") if isinstance(plan, dict) else None
        if (
            receipt.get("status") != "current" or not isinstance(saved, dict) or not saved.get("confirmation_id")
            or not isinstance(plan, dict) or saved.get("project_id") != project_id
            or not isinstance(approver, str) or not approver.strip() or saved.get("approved_by") != approver.strip()
            or plan.get("plan_id") != body.get("plan_id")
            or plan.get("preview_record_id") != body.get("preview_record_id")
            or not isinstance(requested_records, list) or not isinstance(saved_records, list)
            or not all(isinstance(record, str) for record in requested_records + saved_records)
            or sorted(requested_records) != sorted(saved_records)
        ):
            raise ValueError(
                "Confirmation response was interrupted and no current confirmation matches this project, "
                "approver, plan and recording scope. Check 'task read_confirmation' before proceeding."
            ) from lost
        return {"confirmation_recovered": True, **receipt}


class _OperatorApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    project_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    approved_by: str = Field(min_length=1, max_length=200)
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    execution_plan_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    preview_record_id: str = Field(min_length=1)
    formal_record_ids: list[str] = Field(min_length=1)


def _confirm_from_approval(args: argparse.Namespace) -> dict[str, Any]:
    """Confirm only the plan and recording scope reviewed by the operator."""
    try:
        approval = _OperatorApproval.model_validate_json(args.approval.expanduser().read_bytes())
    except ValidationError as exc:
        raise ValueError("Provide a complete operator approval with the reviewed plan and recording scope.") from exc
    if approval.project_id != args.project_id:
        raise ValueError("The operator approved a different project.")
    records = approval.formal_record_ids
    if not all(records) or len(records) != len(set(records)):
        raise ValueError("The operator approval must contain distinct, nonempty formal record IDs.")

    client = _TaskClient(args.api_url, args.timeout)
    path = f"/api/projects/{approval.project_id}/guided-task"
    scope = approval.model_dump(include={"plan_id", "preview_record_id", "formal_record_ids"})
    approved_plan = {"plan_id": approval.plan_id, "preview_record_id": approval.preview_record_id,
                     "execution_plan_sha256": approval.execution_plan_sha256}
    current = _read_with_retries(client, f"{path}/plan?view=receipt")
    if current is None:
        raise TimeoutError("Timed out reading the current plan. Retry with the same operator approval.")
    if (
        any(current.get(key) != value for key, value in approved_plan.items())
        or not _same_approval_records(current, records)
    ):
        raise ValueError("The plan or recording scope differs from the operator approval. Obtain a new approval.")

    result = _confirm_with_recovery(
        client, approval.project_id, f"{path}/confirmation?view=receipt",
        {**scope, "approved_by": approval.approved_by},
    )
    saved = result.get("confirmation")
    if (
        not isinstance(saved, dict) or not saved.get("confirmation_id")
        or saved.get("project_id") != approval.project_id or saved.get("approved_by") != approval.approved_by
        or not isinstance(saved.get("plan"), dict)
        or any(saved["plan"].get(key) != value for key, value in approved_plan.items())
        or not _same_approval_records(saved["plan"], records)
    ):
        raise ValueError("The confirmation receipt does not match the operator approval. Read the saved confirmation.")
    return result


def _same_approval_records(plan: dict[str, Any], approved: list[str]) -> bool:
    received = plan.get("formal_record_ids")
    return (
        isinstance(received, list) and all(isinstance(item, str) for item in received)
        and sorted(received) == sorted(approved)
    )


def _read_creation_receipt(
    client: _TaskClient, key: str, *, submitted: dict[str, Any] | None = None,
) -> dict[str, Any]:
    retryable = ((404, "PROJECT_CREATION_NOT_FOUND"),) if submitted is not None else ()
    receipt = _read_with_retries(client, _CREATION_RECEIPT_PATH, retryable, creation_key=key)
    if receipt is None:
        raise TimeoutError(f"Creation lookup timed out. Use 'task recover_project_creation --creation-key {key}'.")
    project_id = receipt.get("id")
    if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", project_id):
        raise ValueError("No valid project ID was returned for this creation key.")
    if receipt.get("integrity_status") != "verified":
        raise ValueError("The project associated with this creation key is unverified.")
    if submitted is not None and (
        receipt.get("name") != submitted["name"]
        or receipt.get("description") != submitted.get("description", "")
        or receipt.get("data_root") != (
            str(Path(submitted["data_root"].strip()).expanduser().resolve()) if submitted.get("data_root", "").strip()
            else ""
        )
    ):
        raise ValueError("The saved project does not match the submitted project inputs.")
    return {**receipt, "creation_recovered": True}


def _create_with_recovery(
    client: _TaskClient, path: str, body: dict[str, Any], key: str,
) -> dict[str, Any]:
    try:
        return _post_for_recovery(client, path, body, creation_key=key)
    except _WriteOutcomeUnknown:
        return _read_creation_receipt(client, key, submitted=body)


def _export_with_recovery(
    client: _TaskClient, project_id: str, path: str, body: dict[str, Any],
) -> dict[str, Any]:
    try:
        return _post_for_recovery(client, path, body)
    except _WriteOutcomeUnknown as lost:
        lookup = f"{path}?{urlencode({'run_id': body['run_id']})}"
        guidance = "Use 'task read_export' with the same project and run_id."
        receipt = _read_recovery_receipt(
            client, lookup, retryable=((404, "RUN_EXPORT_NOT_FOUND"), (409, "RUN_PACKAGE_CHANGED")),
            interrupted=f"Export response was interrupted and package status is unknown. {guidance}",
            timed_out=f"Timed out waiting for the interrupted export. {guidance}",
        )
        if (
            receipt.get("project_id") != project_id or receipt.get("run_id") != body["run_id"]
            or not receipt.get("snapshot_id") or not receipt.get("package_path") or receipt.get("verified") is not True
        ):
            raise ValueError(
                "Export response was interrupted and the saved package could not be matched to the requested run."
            ) from lost
        return {**receipt, "export_recovered": True}


def _validate_export_receipt(result: dict[str, Any], project_id: str | None, run_id: str) -> None:
    contents = result.get("contents")
    if (
        not isinstance(contents, list) or not contents
        or any(not isinstance(name, str) or name.startswith("history/") for name in contents)
    ):
        raise ValueError("The returned package does not have verified single-run contents.")
    if (
        result.get("run_id") != run_id or result.get("project_id") not in (None, project_id)
        or not result.get("snapshot_id") or result.get("verified") is not True
    ):
        raise ValueError("The returned package does not match the requested project and run.")
    evidence = result.get("run_evidence")
    if evidence is not None and (
        not isinstance(evidence, dict) or evidence.get("include_history") is not False
    ):
        raise ValueError("The returned evidence does not match the requested single-run scope.")


def _export_after_status(
    client: _TaskClient, project_id: str, status: dict[str, Any], *, lookup_only: bool = False,
) -> dict[str, Any]:
    scope = status.get("submission_scope")
    if status.get("status") != "completed" or (lookup_only and isinstance(scope, str) and scope.startswith("preview:")):
        return {"export_status": "not_ready"}
    run_id = status.get("attempt_id")
    snapshot_id = status.get("snapshot_id")
    confirmation_id = status.get("confirmation_id")
    result = status.get("result")
    total = result.get("total_runs") if isinstance(result, dict) else None
    status_url = status.get("status_url")
    guided = isinstance(run_id, str) and status_url == guided_formal_path(project_id, run_id)
    if (
        status.get("project_id") != project_id
        or not isinstance(run_id, str) or not _valid_attempt_id(run_id)
        or not isinstance(snapshot_id, str) or not snapshot_id
        or not isinstance(confirmation_id, str) or not confirmation_id
        or not isinstance(result, dict)
        or not isinstance(scope, str) or not scope.startswith("formal:") or not scope.removeprefix("formal:")
        or (not guided and status_url != f"/api/projects/{project_id}/attempts/{run_id}")
        or type(total) is not int or total <= 0
        or type(result.get("successful")) is not int or result["successful"] != total
        or type(result.get("failed")) is not int or result["failed"] != 0 or result.get("failure_ids") != []
        or status.get("next_request") != run_export_request(project_id, run_id, guided=guided)
    ):
        return {"export_status": "unverified"}
    next_request = run_export_request(project_id, run_id, guided=guided)
    path, body = next_request["path"], next_request["body"]
    try:
        if lookup_only:
            exported = _read_with_retries(client, f"{path}?{urlencode(body)}", ((409, "RUN_PACKAGE_CHANGED"),))
            if exported is None:
                return {"export_status": "timed_out"}
        else:
            exported = _export_with_recovery(client, project_id, path, body)
    except HTTPError as exc:
        try:
            error = _http_error_payload(_read_http_error(exc)) if lookup_only and exc.code == 404 else {}
        except (OSError, IncompleteRead):
            error = {}
        finally:
            exc.close()
        if isinstance(detail := error.get("detail"), dict) and detail.get("code") == "RUN_EXPORT_NOT_FOUND":
            return {"export_status": "missing", "export_http_status": 404}
        return {"export_status": "unavailable", "export_http_status": exc.code}
    except TimeoutError:
        return {"export_status": "timed_out"}
    except (OSError, ValueError, IncompleteRead):
        return {"export_status": "unavailable"}
    try:
        _validate_export_receipt(exported, project_id, run_id)
    except ValueError:
        return {"export_status": "unverified"}
    method = (exported.get("run_evidence") or {}).get("method_evidence")
    if (
        exported.get("project_id") != project_id or exported.get("snapshot_id") != snapshot_id
        or not exported.get("package_path") or not isinstance(method, dict)
        or method.get("confirmation_id") != confirmation_id
    ):
        return {"export_status": "unverified"}
    return {"export_status": "available" if lookup_only else "completed", "export_receipt": exported}


def _read_action(
    client: _TaskClient, args: argparse.Namespace, values: dict[str, Any], path: str, *, server_wait: float = 0,
) -> dict[str, Any]:
    if args.wait and args.action in _READ_ACTIONS:
        return _wait_for_attempt(client, path, str(values["attempt_id"]), args.project_id, server_wait=server_wait)
    retryable = ((409, "RUN_PACKAGE_CHANGED"),) if args.action == "read_export" else ()
    result = _read_with_retries(client, path, retryable)
    if result is None:
        if args.action in _READ_ACTIONS:
            raise TimeoutError("Status read timed out. Read the same attempt ID again to check its status.")
        if args.action in _SAVED_RECEIPT_ACTIONS:
            identifier = "idempotency_key" if args.action == "recover_submission" else "run_id"
            raise TimeoutError(f"Lookup timed out. Use 'task {args.action}' with the same project and {identifier}.")
        raise TimeoutError(f"Read timed out. Retry 'task {args.action}' with the same project and arguments.")
    if args.action in _READ_ACTIONS:
        _attempt_status(result, str(values["attempt_id"]), args.project_id)
    return result


def _read_v1(client: _TaskClient, args: argparse.Namespace, values: dict[str, Any]) -> dict[str, Any] | None:
    suffix, required, path_fields, query_fields = _GUIDED_READ_V1[args.action]
    properties: dict[str, Any] = {field: {} for field in (*path_fields, *query_fields)}
    if "view" in properties:
        properties["view"] = {"enum": ["full", "receipt"]}
    entry = {
        "tool": {"function": {"name": args.action, "parameters": {"required": required, "properties": properties}}},
        "http": {"method": "GET", "path": "/api/projects/{project_id}/guided-task/read/v1/" + suffix,
                 "arguments": {"path": path_fields, "query": query_fields, "body": []}},
    }
    try:
        _, path, _ = _request_for_action({"actions": [entry]}, args.action, args.project_id, values,
                                         prefer_receipt=True,
                                         full_output=args.output is not None and args.action != "read_export")
    except (ValueError, KeyError, TypeError):
        return None  # Let the server's live catalog handle other arguments and input errors.
    return _read_versioned_action(client, args, values, path)


def _read_versioned_action(
    client: _TaskClient, args: argparse.Namespace, values: dict[str, Any], path: str,
) -> dict[str, Any] | None:
    return _try_versioned_read(lambda: _read_action(client, args, values, path, server_wait=5))


def _try_versioned_read(read: Callable[[], dict[str, Any] | None]) -> dict[str, Any] | None:
    try:
        return read()
    except _GuidedReadUnavailable:
        return None
    except HTTPError as exc:
        if exc.code != 404:
            raise
        body = _read_http_error(exc)
        if _http_error_payload(body) == {"detail": "Not Found"}:
            return None
        raise HTTPError(exc.url, exc.code, exc.msg, exc.headers, BytesIO(body)) from exc


def _read_full_preflight_v1(
    client: _TaskClient, args: argparse.Namespace, values: dict[str, Any],
) -> dict[str, Any] | None:
    project = args.project_id
    if not project or not re.fullmatch(r"[A-Za-z0-9_-]+", project) or values not in ({}, {"record_id": ""}):
        return None
    result = _read_versioned_action(client, args, values, f"/api/projects/{project}/guided-task/read/v1/preflight")
    if result is None:
        return None
    state = result.get("state")
    if result.get("project_id") != project or not isinstance(state, dict):
        raise ValueError("The full preflight response does not match the requested project.")
    if status := _preflight_state_status(project, state):
        return {**state, "preflight_status": status}
    record_ids = _bound_record_ids(state)
    if record_ids is None:
        return {**state, "preflight_status": "unverified"}
    return _finish_preflight(project, state, record_ids, result.get("batch_preflight"))


def _action_inputs(source: str | None) -> dict[str, Any]:
    if source == "-":
        values = json.load(sys.stdin)
    elif source is not None:
        path = Path(source)
        try:
            contents = path.read_text(encoding="utf-8")
        except OSError as exc:
            if not source.lstrip().startswith(("{", "[")) or exc.errno not in {
                errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG,
            }:
                raise
            if exc.errno == errno.ENOENT and path.is_symlink():
                raise
            contents = source
        values = json.loads(contents)
    else:
        values = {}
    if not isinstance(values, dict):
        raise ValueError("Action input must be a JSON object")
    return values


def _action_flag_inputs(args: argparse.Namespace) -> dict[str, Any] | None:
    flags = {field: value for field, value in (("name", args.name), ("data_root", args.data_root)) if value is not None}
    if flags and args.action != "create_project":
        raise ValueError("--name and --data-root are supported for create_project.")
    if args.run_id is not None:
        if args.action not in _EXPORT_ACTIONS:
            raise ValueError("--run-id is supported for export_formal and read_export.")
        flags["run_id"] = args.run_id
    if not flags:
        return None
    values = _action_inputs(args.input)
    for field, value in flags.items():
        if field in values and values[field] != value:
            raise ValueError(f"Conflicting values for {field!r} in --input and the command options.")
    return {**values, **flags}


def _load_saved_catalog(path: Path) -> dict[str, Any]:
    catalog = json.loads(path.expanduser().read_text(encoding="utf-8"))
    if (
        not isinstance(catalog, dict) or type(catalog.get("enabled")) is not bool
        or not isinstance(catalog.get("actions"), list)
    ):
        raise ValueError("Saved catalog must contain an enabled flag and an actions list.")
    try:
        names = [item["tool"]["function"]["name"] for item in catalog["actions"]]
    except (KeyError, TypeError) as exc:
        raise ValueError("Saved catalog contains an invalid action definition.") from exc
    if not all(isinstance(name, str) and name for name in names) or len(set(names)) != len(names):
        raise ValueError("Saved catalog must contain distinct, nonempty action names.")
    return catalog


def _list_actions(
    catalog: dict[str, Any], only: str | None, destination: Path | None, *,
    saved: bool = False, include_host: bool = False,
) -> int:
    if not include_host:
        catalog = {**catalog, "actions": [
            item for item in catalog["actions"] if item["tool"]["function"]["name"] not in GUIDED_HOST_ACTIONS
        ]}
    if only is not None and catalog.get("enabled"):
        actions = [item for item in catalog["actions"] if item["tool"]["function"]["name"] == only]
        if not actions:
            raise ValueError(f"Unknown guided action {only!r}. Use 'task actions' to list them.")
        catalog = {**catalog, "actions": actions}
    if not saved:
        catalog = deepcopy(catalog)
        for item in catalog["actions"]:
            function = item["tool"]["function"]
            view = function["parameters"]["properties"].get("view", {})
            if "receipt" in view.get("enum", []) and function["name"] in _RECEIPT_ACTIONS:
                view["default"] = "receipt"
    # Keep full descriptions in the saved catalog and single-action lookups.
    # The terminal overview can omit prose and redundant string types on enumerations.
    if only is None and destination is None and not _fits_receipt(catalog):
        for item in catalog["actions"]:
            function = item["tool"]["function"]
            function.pop("description", None)
            for field in function["parameters"]["properties"].values():
                if field.get("type") == "string" and field.get("enum") and all(
                    isinstance(value, str) for value in field["enum"]
                ):
                    field.pop("type")
        # Preserve every callable schema in the terminal overview. The complete
        # transport bindings remain available through --only and --output.
        if not _fits_receipt(catalog):
            for item in catalog["actions"]:
                item.get("http", {}).pop("arguments", None)
        if not _fits_receipt(catalog):
            for item in catalog["actions"]:
                if not item.get("http", {}).get("headers"):
                    item.pop("http", None)
    if destination is not None:
        summary = {"enabled": catalog["enabled"], "action_count": len(catalog["actions"])}
        output, data = _write_receipt_file(catalog, destination)
        catalog = {
            **summary,
            "details_status": "saved", "details_path": str(output), "details_sha256": sha256(data).hexdigest(),
        }
    print(_compact_json(catalog))
    return 0


def run_guided_action(args: argparse.Namespace) -> int:
    return _run_guided_action(args)


def _run_guided_action(
    args: argparse.Namespace, *, supplied_values: dict[str, Any] | None = None, allow_checked_writes: bool = True,
) -> int:
    values = supplied_values
    try:
        if args.preflight and args.action not in {"bind_task_data", "read_task_state"}:
            raise ValueError("--preflight is supported for bind_task_data and read_task_state.")
        if args.export_on_complete and args.action != "read_formal" and not (
            args.action == "start_formal" and args.wait
        ):
            raise ValueError("--export-on-complete is supported for start_formal --wait and read_formal.")
        export_destination = None
        if args.export_output is not None:
            if not args.export_on_complete:
                raise ValueError("--export-output requires --export-on-complete.")
            export_destination = _unused_output_path(args.export_output)
        if args.read_export and args.action != "recover_submission":
            raise ValueError("--read-export is supported for recover_submission.")
        if args.wait and args.action not in _READ_ACTIONS | _SUBMISSION_ACTIONS:
            raise ValueError("--wait is supported for start_preview, start_formal, read_preview and read_formal.")
        waiting_submission = args.wait and args.action in _SUBMISSION_ACTIONS
        binding_preflight = args.preflight and args.action == "bind_task_data"
        export_output = args.output is not None and args.action in _EXPORT_ACTIONS
        checked_output = None
        if args.output is not None:
            if (
                waiting_submission or binding_preflight or export_output
                or args.action in {"actions", "read_task_state"}
            ):
                checked_output = _unused_output_path(args.output)
            elif args.action not in _READ_ACTIONS | {"recover_submission"}:
                raise ValueError("--output requires --wait for start_preview and start_formal, "
                                 "or can be used with actions, a status read, submission recovery or export.")
            if export_destination is not None:
                status_destination = checked_output or _unused_output_path(args.output)
                if status_destination.resolve() == export_destination.resolve():
                    raise ValueError("--output and --export-output require different files.")
        if args.only is not None and args.action != "actions":
            raise ValueError("--only is supported for 'task actions'.")
        if args.audience != "model" and args.action != "actions":
            raise ValueError("--audience is supported for 'task actions'.")
        if args.catalog_file is not None and (args.action != "actions" or args.only is None):
            raise ValueError("--from is supported for 'task actions --only ACTION'.")
        if args.catalog_file is not None and args.audience == "host":
            raise ValueError("Read the host catalog from the running service so it can verify the operator credential.")
        recovering_creation = args.action == "recover_project_creation"
        if args.creation_key is not None and args.action not in {"create_project", "recover_project_creation"}:
            raise ValueError("--creation-key is supported for create_project and recover_project_creation.")
        if args.creation_key is not None and not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", args.creation_key):
            raise ValueError("--creation-key must be 16 to 128 letters, digits, underscores or hyphens.")
        if recovering_creation and (not args.creation_key or args.project_id is not None or args.input is not None):
            raise ValueError("Use 'task recover_project_creation --creation-key KEY' without project or action inputs.")
        if values is None:
            values = _action_flag_inputs(args)
        if args.approval is not None:
            if args.action != "confirm_task" or not args.project_id or args.input is not None:
                raise ValueError("Use 'task confirm_task --project-id PROJECT --approval FILE' without action inputs.")
            print(_compact_json(_confirm_from_approval(args)))
            return 0
        if args.catalog_file is not None:
            saved_catalog = _load_saved_catalog(Path(args.catalog_file))
            return _list_actions(saved_catalog, args.only, checked_output, saved=True)
        client = _TaskClient(args.api_url, args.timeout)
        host_catalog = args.action in GUIDED_HOST_ACTIONS or args.audience == "host" or recovering_creation
        if host_catalog:
            client.authenticate_operator()
        selected = args.only if args.action == "actions" else args.action
        if recovering_creation:
            selected = "create_project"
        catalog_path = "/api/guided-task/actions"
        catalog_query = {}
        if selected is not None:
            catalog_query["only"] = selected
        if host_catalog:
            catalog_query["audience"] = "host"
        if catalog_query:
            catalog_path += "?" + urlencode(catalog_query)
        direct = None
        full_preflight = None
        if args.action in _GUIDED_READ_V1:
            if values is None:
                values = _action_inputs(args.input)
            if args.action == "read_task_state" and args.preflight:
                full_preflight = _read_full_preflight_v1(client, args, values)
            direct = full_preflight if full_preflight is not None else _read_v1(client, args, values)
        catalog: dict[str, Any] | None = {"enabled": True} if direct is not None else None
        if allow_checked_writes and os.environ.get("FNIRS_TASK_WRITE_V1") == "1":
            definition = guided_write_v1(args.action)
            if definition is not None and args.project_id and re.fullmatch(r"[A-Za-z0-9_-]+", args.project_id):
                if values is None:
                    values = _action_inputs(args.input)
                suffix, entry = definition
                catalog = {"enabled": True, "actions": [entry], "status_wait_max_seconds": 5}
                client.checked_write = (
                    entry["http"]["path"].replace("{project_id}", args.project_id),
                    f"/api/projects/{args.project_id}/guided-task/write/v1/{suffix}", guided_write_contract(entry),
                )
        if catalog is None:
            catalog = _read_with_retries(client, catalog_path)
        if catalog is None:
            raise TimeoutError("Action discovery timed out. Retry the same command.")
        if args.action == "actions":
            return _list_actions(catalog, args.only, checked_output, include_host=host_catalog)
        if not catalog.get("enabled"):
            raise ValueError("Guided tasks are disabled on this server")
        creation_supported = catalog.get("creation_receipt") == _CREATION_RECEIPT_PATH
        if args.creation_key and not creation_supported:
            raise ValueError("This server does not support creation keys.")
        if recovering_creation:
            print(_compact_json(_read_creation_receipt(client, args.creation_key)))
            return 0
        if values is None:
            values = _action_inputs(args.input)
        method, path, body = ("GET", "", None) if direct is not None else _request_for_action(
            catalog, args.action, args.project_id, values,
            prefer_receipt=args.action in _RECEIPT_ACTIONS,
            full_output=args.output is not None and not (export_output or binding_preflight),
        )
        if args.action in _READ_ONLY_ACTIONS and method != "GET":
            raise ValueError("Read actions require a read-only route.")
        if binding_preflight and (
            method != "POST" or path != f"/api/projects/{args.project_id}/guided-task/bind" or not body
        ):
            raise ValueError("--preflight requires the project binding action and its revision.")
        if (
            args.action == "read_task_state" and args.preflight and direct is None
            and path.partition("?")[0] != f"/api/projects/{args.project_id}/guided-task"
        ):
            raise ValueError("--preflight requires the project state route.")
        if waiting_submission and (
            method != "POST" or not args.project_id or not body or not body.get("confirmation_id")
            or not isinstance(body.get("idempotency_key"), str) or not body["idempotency_key"]
        ):
            raise ValueError("Waiting on submission requires a project, confirmation ID and submission key.")
        offered_wait = catalog.get("status_wait_max_seconds")
        server_wait = min(offered_wait, 5) if type(offered_wait) is int and offered_wait > 0 else 0
        if direct is not None:
            result = direct
        elif args.action == "create_project" and creation_supported:
            if method != "POST" or path not in {"/api/guided-task/projects", "/api/projects"}:
                raise ValueError("Keyed project creation requires the advertised creation route.")
            if body is None or not isinstance(body.get("name"), str) or not isinstance(body.get("data_root"), str):
                raise ValueError("Provide a project name and data root before creating a project.")
            result = _create_with_recovery(client, path, body, args.creation_key or uuid4().hex)
        elif method == "GET":
            result = _read_action(client, args, values, path, server_wait=server_wait)
        elif (args.action in _SUBMISSION_ACTIONS and method == "POST" and args.project_id and body
                and isinstance(body.get("idempotency_key"), str) and body["idempotency_key"]):
            lookup_view = dict(parse_qsl(urlsplit(path).query)).get("view")
            result = _submit_with_recovery(client, args.action, args.project_id, path, body, view=lookup_view)
            if args.wait:
                result = _wait_for_submitted_attempt(
                    client, args.action, args.project_id, body, result, view=lookup_view, server_wait=server_wait,
                )
        elif args.action == "confirm_task" and method == "POST" and args.project_id and body:
            result = _confirm_with_recovery(client, args.project_id, path, body)
        elif args.action == "start_guided_task" and method == "POST" and args.project_id and body:
            result = _start_with_recovery(client, args.project_id, path, body)
        elif args.action in {"bind_task_data", "prepare_task"} and method == "POST" and args.project_id and body:
            result = _setup_write_with_recovery(
                client, args.action, args.project_id, path, body, preflight=binding_preflight,
            )
        elif (args.action == "export_formal" and method == "POST" and args.project_id and body
                and isinstance(body.get("run_id"), str) and body["run_id"]):
            result = _export_with_recovery(client, args.project_id, path, body)
        else:
            result = client.request(method, path, body)
        if (
            args.action == "read_task_state" and args.preflight and full_preflight is None
            and not values.get("record_id") and "record_ids" not in values
        ):
            result = _preflight_from_state(client, args.project_id, result)
        if args.action == "recover_submission":
            expected_digest = idempotency_digest(str(values["idempotency_key"]))
            if (
                not _valid_attempt_id(result.get("attempt_id"))
                or result.get("project_id", args.project_id) != args.project_id
                or result.get("submission_digest", expected_digest) != expected_digest
            ):
                raise ValueError("The returned receipt does not match the requested project and submission key.")
            if args.read_export:
                if result.get("submission_digest") == expected_digest:
                    export_details = _export_after_status(client, args.project_id, result, lookup_only=True)
                else:
                    export_details = {"export_status": "unverified"}
                result = {**result, **export_details}
        if args.action in _EXPORT_ACTIONS:
            _validate_export_receipt(result, args.project_id, values["run_id"])
        status = result
        if checked_output is not None:
            if export_output:
                result = _save_export_details(status, checked_output, args.project_id)
            elif args.action == "read_task_state" or binding_preflight:
                result = _save_task_state(status, checked_output, preserve_binding=binding_preflight)
            else:
                result = _save_submission_details(status, checked_output)
        elif args.output is not None:
            result = _save_status_details(
                result, Path(args.output), recovering_submission=args.action == "recover_submission",
            )
        if args.export_on_complete:
            exported = _export_after_status(client, args.project_id, status)
            export_status = exported["export_status"]
            save_status = None
            if export_destination is not None and export_status != "not_ready":
                if export_status == "completed":
                    exported["export_receipt"] = _save_export_details(
                        exported["export_receipt"], export_destination, args.project_id,
                    )
                    save_status = exported["export_receipt"]["details_status"]
            if export_status in {"unavailable", "timed_out"} or save_status in {"write_failed", "unavailable"}:
                run_id = status["attempt_id"]
                guided = status.get("status_url") == guided_formal_path(args.project_id, run_id)
                result["next_request"] = run_export_request(args.project_id, run_id, read=True, guided=guided)
            elif export_status != "not_ready":
                result.pop("next_request", None)
            result = {**result, **exported}
        print(_compact_json(result))
        return 0
    except _GuidedWriteUnavailable:
        return _run_guided_action(args, supplied_values=values, allow_checked_writes=False)
    except HTTPError as exc:
        try:
            detail = _read_http_error(exc).decode("utf-8", errors="replace")
        except _TRANSPORT_ERRORS:
            detail = ""
        print(detail or f"Guided API returned HTTP {exc.code}", file=sys.stderr)
    except (URLError, OSError, IncompleteRead, ValueError, KeyError, TypeError) as exc:
        print(f"Guided action failed: {exc}", file=sys.stderr)
    return 1
