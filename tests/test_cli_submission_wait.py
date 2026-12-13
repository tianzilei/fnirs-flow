"""Regression coverage for waiting after a confirmed guided submission."""

import json
from hashlib import sha256
from http.client import RemoteDisconnected
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from fnirs_flow import cli_task
from fnirs_flow.api.app import app
from fnirs_flow.api.guided_actions import guided_action_catalog
from fnirs_flow.cli import main


@pytest.mark.parametrize("action", ("start_preview", "start_formal"))
@pytest.mark.parametrize("save_details", (False, True))
@pytest.mark.parametrize(("scenario", "status", "reads"), (
    ("read_completed", "completed", 1),
    ("already_completed", "completed", 0),
    ("lost_submission", "completed", 1),
    ("lost_read", "completed", 2),
    ("http_502", "completed", 2),
    ("http_503", "completed", 2),
    ("http_504", "completed", 2),
    ("persistent_503", "queued", 2),
    ("pending", "queued", 2),
    ("forbidden", "queued", 1),
    ("cancelled", "cancelled", 1),
    ("partial", "partial", 1),
    ("failed", "failed", 1),
    ("wrong_confirmation", None, 1),
    ("wrong_digest", None, 1),
    ("unsafe_path", None, 0),
))
def test_wait_uses_only_the_accepted_attempt(
    monkeypatch, tmp_path, capsys, action, scenario, status, reads, save_details,
):
    preview = action == "start_preview"
    key = "original-key"
    body = {
        "record_id" if preview else "preview_id": "source",
        "confirmation_id": "approved",
        "idempotency_key": key,
    }
    inputs = tmp_path / "submission.json"
    inputs.write_text(json.dumps(body))
    attempt_path = f"/api/projects/demo/{'guided-task/previews' if preview else 'guided-task/attempts'}/attempt-real"
    view = "full" if save_details else "receipt"
    status_path = f"{attempt_path}?view={view}"
    post_path = f"/api/projects/demo/guided-task/{'previews' if preview else 'runs'}?view={view}"
    catalog_path = f"/api/guided-task/actions?only={action}"
    recovery_path = f"/api/projects/demo/guided-task/submission?idempotency_key={key}&view={view}"
    receipt = {
        "project_id": "demo",
        "attempt_id": "attempt-real",
        "confirmation_id": "approved",
        "submission_scope": f"{'preview' if preview else 'formal'}:source",
        "submission_digest": sha256(key.encode()).hexdigest(),
        "status_url": attempt_path,
        "status": "queued",
    }
    calls = []
    now = 0.0
    terminal = {**receipt, "status": status}
    if save_details and status in cli_task._TERMINAL_STATUSES:
        terminal["result"] = {"total_runs": 1, "successful": int(status == "completed"), "records": ["record-1"]}

    def advance(seconds):
        nonlocal now
        now += seconds

    def request(self, method, path, data=None, *, timeout=None):
        calls.append((method, path))
        if path == catalog_path:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)}
        if method == "POST":
            assert path == post_path and data == body
            if scenario == "lost_submission":
                raise RemoteDisconnected("Lost the accepted submission reply")
            if scenario == "unsafe_path":
                return {**receipt, "status_url": "/api/projects/foreign/attempts/attempt-real"}
            if scenario == "already_completed":
                return terminal
            return receipt
        if path == recovery_path:
            assert scenario == "lost_submission"
            return receipt
        assert path == status_path
        if calls.count(("GET", status_path)) == 1:
            if scenario == "lost_read":
                raise RemoteDisconnected("Lost the first status reply")
            if scenario.startswith("http_"):
                raise HTTPError(path, int(scenario[-3:]), "unavailable", {}, BytesIO(b"{}"))
        if scenario in {"persistent_503", "forbidden"}:
            code = 503 if scenario == "persistent_503" else 403
            raise HTTPError(path, code, "status unavailable", {}, BytesIO(b"{}"))
        if scenario == "wrong_confirmation":
            return {**receipt, "status": "completed", "confirmation_id": "other"}
        if scenario == "wrong_digest":
            return {**receipt, "status": "completed", "submission_digest": "other"}
        return terminal

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", advance)
    args = ["task", action, "--wait", "--project-id", "demo", "--input", str(inputs), "--timeout", "1.5"]
    destination = tmp_path / "terminal.json"
    if save_details:
        args.extend(("--output", str(destination)))
    code = main(args)
    output = capsys.readouterr()
    expected_calls = [("GET", catalog_path), ("POST", post_path)]
    if scenario == "lost_submission":
        expected_calls.append(("GET", recovery_path))
    assert calls == expected_calls + [("GET", status_path)] * reads
    if status is None:
        assert code == 1 and not output.out and "does not match" in output.err
        assert not destination.exists()
        return
    assert code == 0, output.err
    result = json.loads(output.out)
    expected_result = terminal.copy()
    if scenario == "lost_submission":
        expected_result["submission_recovered"] = True
    if status == "queued":
        expected_result["wait_status"] = "status_unavailable" if scenario == "forbidden" else "timed_out"
    if scenario == "forbidden":
        expected_result["wait_http_status"] = 403
    if save_details and status in cli_task._TERMINAL_STATUSES:
        assert result["details_status"] == "saved"
        assert result["details_path"] == str(destination)
        assert result["attempt_id"] == receipt["attempt_id"]
        assert result["submission_digest"] == receipt["submission_digest"]
        assert json.loads(destination.read_text()) == expected_result
    else:
        if save_details:
            expected_result["details_status"] = "pending"
        assert result == expected_result
        assert not destination.exists()


@pytest.mark.parametrize("scenario", ("without_wait", "existing", "dangling_symlink", "missing_parent"))
def test_invalid_submission_output_is_rejected_before_network(monkeypatch, tmp_path, capsys, scenario):
    def no_requests(*args, **kwargs):
        raise AssertionError("Invalid output should be rejected locally")

    monkeypatch.setattr(cli_task._TaskClient, "request", no_requests)
    destination = tmp_path / "terminal.json"
    args = ["task", "start_preview", "--project-id", "demo"]
    if scenario != "without_wait":
        args.append("--wait")
    if scenario == "existing":
        destination.write_text("keep")
    if scenario == "dangling_symlink":
        destination.symlink_to(tmp_path / "absent.json")
    if scenario == "missing_parent":
        destination = tmp_path / "absent" / "terminal.json"
    assert main([*args, "--output", str(destination)]) == 1
    assert capsys.readouterr().err
    if scenario == "existing":
        assert destination.read_text() == "keep"
    if scenario == "dangling_symlink":
        assert destination.is_symlink()


@pytest.mark.parametrize("scenario", ("late_existing", "brief", "missing_result", "legacy_no_view"))
def test_submission_output_preserves_original_run_when_details_cannot_be_saved(
    monkeypatch, tmp_path, capsys, scenario,
):
    destination = tmp_path / "terminal.json"
    target = "/api/projects/demo/attempts/attempt-real"
    submit = "/api/projects/demo/guided-task/runs"
    catalog_path = "/api/guided-task/actions?only=start_formal"
    key = "key"
    status = {
        "project_id": "demo", "attempt_id": "attempt-real", "confirmation_id": "approved",
        "submission_scope": "formal:preview", "submission_digest": sha256(key.encode()).hexdigest(),
        "status_url": target, "status": "completed",
    }
    if scenario != "missing_result":
        status["result"] = {"total_runs": 5, "successful": 5, "diagnostics": []}
    if scenario == "brief":
        status["view"] = "receipt"
    contract = guided_action_catalog(app.openapi(), only="start_formal")
    modifier = "?view=full"
    if scenario == "legacy_no_view":
        contract[0]["tool"]["function"]["parameters"]["properties"].pop("view")
        contract[0]["http"]["arguments"]["query"].remove("view")
        modifier = ""
    calls = []

    def request(self, method, path, data=None, *, timeout=None):
        calls.append((method, path))
        if path == catalog_path:
            return {"enabled": True, "actions": contract}
        assert (method, path) == ("POST", submit + modifier)
        if scenario == "late_existing":
            destination.write_text("keep")
        return status

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    values = {"preview_id": "preview", "confirmation_id": "approved", "idempotency_key": key}
    assert main(["task", "start_formal", "--wait", "--output", str(destination), "--project-id", "demo",
                 "--input", json.dumps(values)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["attempt_id"] == status["attempt_id"] and receipt["submission_digest"] == status["submission_digest"]
    assert calls == [("GET", catalog_path), ("POST", submit + modifier)]
    if scenario == "late_existing":
        assert receipt["details_status"] == "write_failed" and destination.read_text() == "keep"
    elif scenario == "legacy_no_view":
        assert receipt["details_status"] == "saved" and json.loads(destination.read_text()) == status
    else:
        assert receipt["details_status"] == "unavailable" and not destination.exists()


@pytest.mark.parametrize("http_status", (401, 403, 429))
@pytest.mark.usefixtures("legacy_guided_cli_reads")
def test_standalone_wait_reports_http_rejection(monkeypatch, tmp_path, capsys, http_status):
    calls = []
    catalog_path = "/api/guided-task/actions?only=read_formal"
    status_path = "/api/projects/demo/guided-task/attempts/attempt-real?view=receipt"
    inputs = tmp_path / "status.json"
    inputs.write_text(json.dumps({"attempt_id": "attempt-real"}))

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path))
        if path == catalog_path:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="read_formal")}
        assert method == "GET" and path == status_path
        raise HTTPError(path, http_status, "status unavailable", {}, BytesIO(b'{"detail":"status unavailable"}'))

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    assert main(["task", "read_formal", "--wait", "--project-id", "demo", "--input", str(inputs)]) == 1
    output = capsys.readouterr()
    assert not output.out and "status unavailable" in output.err
    assert calls == [("GET", catalog_path), ("GET", status_path)]


@pytest.mark.parametrize("http_status", (502, 503, 504))
@pytest.mark.usefixtures("legacy_guided_cli_reads")
def test_standalone_wait_retries_transient_errors_on_the_same_attempt(monkeypatch, capsys, http_status):
    action = "read_formal"
    catalog = {"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)}
    status = {"project_id": "demo", "attempt_id": "attempt-real", "status": "completed"}
    reads = []
    now = 0.0

    def advance(seconds):
        nonlocal now
        now += seconds

    def request(self, method, target, body=None, *, timeout=None):
        assert method == "GET" and body is None
        if target == "/api/guided-task/actions?only=read_formal":
            return catalog
        reads.append((target, timeout))
        if len(reads) == 1:
            raise HTTPError(target, http_status, "temporarily unavailable", {}, BytesIO(b"{}"))
        return status

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", advance)
    payload = json.dumps({"attempt_id": status["attempt_id"]})
    assert main(["task", action, "--wait", "--project-id", "demo", "--input", payload, "--timeout", "3"]) == 0
    assert json.loads(capsys.readouterr().out) == status
    route = "/api/projects/demo/guided-task/attempts/attempt-real?view=receipt"
    assert reads == [(route, 3), (route, 2)]


@pytest.mark.parametrize(("http_status", "case"), (
    (502, "accepted"), (503, "accepted"), (504, "accepted"),
    (503, "not_recorded"), (504, "different_receipt"), (403, "denied"),
))
def test_gateway_error_after_submission_checks_only_the_original_key(monkeypatch, tmp_path, capsys, http_status, case):
    calls = []
    catalog = {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="start_formal")}
    now = 0.0
    key = "original"
    receipt = {
        "project_id": "demo", "attempt_id": "original-attempt", "confirmation_id": "approved",
        "submission_scope": "formal:previous", "submission_digest": sha256(key.encode()).hexdigest(),
        "status_url": "/api/projects/demo/attempts/original-attempt", "status": "completed",
        "result": {"successful": 5},
    }
    if case == "different_receipt":
        receipt["submission_digest"] = sha256(b"different").hexdigest()

    def advance(seconds):
        nonlocal now
        now += seconds

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path))
        if path == "/api/guided-task/actions?only=start_formal":
            return catalog
        if method == "POST":
            error = BytesIO(b'{"detail":"write service response"}')
            raise HTTPError(path, http_status, "gateway response", {}, error)
        assert method == "GET" and body is None
        if case == "not_recorded":
            missing = BytesIO(b'{"detail":{"code":"TASK_SUBMISSION_NOT_FOUND"}}')
            raise HTTPError(path, 404, "not found", {}, missing)
        assert case in {"accepted", "different_receipt"}
        return receipt

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", advance)
    args = json.dumps({"preview_id": "previous", "confirmation_id": "approved", "idempotency_key": key})
    path = tmp_path / "details.json"
    code = main(["task", "start_formal", "--wait", "--project-id", "demo", "--input", args,
                 "--timeout", "0.6", "--output", str(path)])
    output = capsys.readouterr()
    lookups = 0 if case == "denied" else 2 if case == "not_recorded" else 1
    assert calls[:2] == [("GET", "/api/guided-task/actions?only=start_formal"),
                         ("POST", "/api/projects/demo/guided-task/runs?view=full")]
    recovery_path = "/api/projects/demo/guided-task/submission?idempotency_key=original&view=full"
    assert calls[2:] == [("GET", recovery_path)] * lookups
    if case == "accepted":
        assert code == 0 and json.loads(output.out)["details_status"] == "saved"
        assert json.loads(path.read_text()) == {**receipt, "submission_recovered": True}
        return
    assert code == 1 and not output.out and not path.exists()
    if case == "denied":
        assert "write service response" in output.err
    else:
        assert "original idempotency_key" in output.err


@pytest.mark.parametrize("server_support", (True, False))
@pytest.mark.usefixtures("legacy_guided_cli_reads")
def test_status_wait_negotiates_a_bounded_get_and_keeps_legacy_polling(monkeypatch, tmp_path, capsys, server_support):
    action = "read_formal"
    catalog = {"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)}
    if server_support:
        catalog["status_wait_max_seconds"] = 5
    route = "/api/projects/demo/guided-task/attempts/attempt-real"
    arguments = tmp_path / "status.json"
    arguments.write_text(json.dumps({"attempt_id": "attempt-real"}))
    now = 0.0
    attempts = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def request(self, method, target, body=None, *, timeout=None):
        if target == "/api/guided-task/actions?only=read_formal":
            return catalog
        path = urlsplit(target)
        query = parse_qs(path.query)
        assert (method, path.path, query["view"], body) == ("GET", route, ["receipt"], None)
        wait = float(query["wait_seconds"][0]) if "wait_seconds" in query else None
        attempts.append((now, wait))
        if server_support:
            assert 0 < wait < timeout and wait <= 5
            advance(wait if len(attempts) == 1 else 0.1)
        else:
            assert wait is None
        status = "running" if len(attempts) == 1 else "completed"
        return {"project_id": "demo", "attempt_id": "attempt-real", "status": status}

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", advance)
    assert main(["task", action, "--wait", "--project-id", "demo", "--input", str(arguments), "--timeout", "7"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "completed"
    if server_support:
        assert attempts[0] == (0, 5)
        assert attempts[1] == pytest.approx((5, 1.8), abs=0.001)
    else:
        assert attempts == [(0, None), (1, None)]
