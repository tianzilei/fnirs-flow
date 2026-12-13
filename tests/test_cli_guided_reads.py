"""Verify direct guided reads and unambiguous fallback to the live catalog."""

import json
from email.message import Message
from hashlib import sha256
from io import BytesIO
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from fnirs_flow import cli_task, cli_transport
from fnirs_flow.api.app import app
from fnirs_flow.api.guided_actions import GUIDED_READ_VERSION_HEADER, guided_action_catalog
from fnirs_flow.cli import main


class ReadResponse(BytesIO):
    def __init__(self, value, *, versioned=False):
        super().__init__(value if isinstance(value, bytes) else json.dumps(value).encode())
        self.headers = Message()
        if versioned:
            self.headers[GUIDED_READ_VERSION_HEADER] = "1"


def test_transport_scopes_credentials_and_creation_key_to_its_origin(monkeypatch):
    class Opener:
        def open(self, request, timeout):
            assert request.full_url == "http://127.0.0.1:8000/api/projects"
            assert request.get_header("X-api-key") == "test-key"
            assert request.get_header("Idempotency-key") == "creation-key"
            assert timeout == 2.0
            return ReadResponse({"id": "demo"})

    def opener_factory(proxy, redirects):
        assert proxy.proxies == {}
        assert redirects.redirect_request(None, None, 302, "", {}, "http://example.com") is None
        return Opener()

    monkeypatch.setenv("FNIRS_API_KEY", "test-key")
    client = cli_transport.TaskClient("http://127.0.0.1:8000", 2.0, opener_factory=opener_factory)
    with pytest.raises(ValueError, match="configured origin"):
        client.request("GET", "@example.com/api/projects")
    assert client.request("POST", "/api/projects", {"name": "Demo"}, creation_key="creation-key") == {"id": "demo"}


def test_transport_retries_the_same_keyed_receipt_and_discards_a_late_response():
    calls = []
    now = 0.0
    path = "/api/projects/creation/receipt?view=receipt"
    body = ReadResponse({"detail": {"code": "PROJECT_CREATION_NOT_FOUND"}})

    class Client:
        timeout = 1.0

        def request(self, method, route, *, timeout, creation_key):
            nonlocal now
            calls.append((method, route, timeout, creation_key))
            if len(calls) == 1:
                raise HTTPError(route, 404, "Not Found", {}, body)
            now += timeout
            return {"id": "demo"}

    def advance(seconds):
        nonlocal now
        now += seconds

    assert cli_transport._read_with_retries(
        Client(), path, ((404, "PROJECT_CREATION_NOT_FOUND"),),
        creation_key="creation-key", clock=lambda: now, pause_for=advance,
    ) is None
    assert calls == [("GET", path, 1.0, "creation-key"), ("GET", path, 0.75, "creation-key")]
    assert body.closed


def test_transport_output_never_replaces_a_file_created_after_preflight(tmp_path):
    output = cli_transport._unused_output_path(str(tmp_path / "receipt.json"))
    output.write_text("other writer's receipt", encoding="utf-8")
    with pytest.raises(FileExistsError):
        cli_transport._write_receipt_file({"project_id": "demo"}, output)
    assert output.read_text(encoding="utf-8") == "other writer's receipt"


@pytest.mark.parametrize(("action", "arguments", "suffix"), (
    ("read_preview", {"attempt_id": "attempt-1"}, "previews/attempt-1"),
    ("read_formal", {"attempt_id": "attempt-1"}, "attempts/attempt-1"),
    ("recover_submission", {"idempotency_key": "key"}, "submission"),
    ("read_export", {"run_id": "attempt-1"}, "export-package"),
))
def test_versioned_guided_read_needs_no_catalog(monkeypatch, tmp_path, capsys, action, arguments, suffix):
    path = "/api/projects/demo/guided-task/read/v1/" + suffix
    status = {"project_id": "demo", "attempt_id": "attempt-1", "status": "completed",
              "submission_digest": sha256(b"key").hexdigest()}
    export = {"project_id": "demo", "run_id": "attempt-1", "snapshot_id": "snapshot-1", "verified": True,
              "contents": ["action_attempt.json"]}
    expected = export if action == "read_export" else status
    seen = []

    class Opener:
        def open(self, request, timeout):
            parts = urlsplit(request.full_url)
            seen.append(parts.path)
            assert request.get_method() == "GET" and parts.path == path
            assert request.data is None
            query = parse_qs(parts.query)
            if action == "read_formal":
                assert 0 < float(query["wait_seconds"][0]) <= 5
            if action != "read_export":
                assert query["view"] == ["receipt"]
            return ReadResponse(expected, versioned=True)

    monkeypatch.setattr(cli_task, "build_opener", lambda *_: Opener())
    infile = tmp_path / "request.json"
    infile.write_text(json.dumps(arguments))
    opts = ["--wait"] if action == "read_formal" else []
    assert main(["task", action, "--project-id", "demo", "--input", str(infile), *opts]) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert seen == [path]


@pytest.mark.parametrize(("action", "suffix", "arguments", "query"), (
    ("read_task_state", "state", {}, {}),
    ("read_task_state", "state", {"record_id": "target"}, {"record_id": ["target"]}),
    ("read_task_state", "state", {"record_ids": ["b", "a"]}, {"record_ids": ["b", "a"]}),
    ("read_task_plan", "plan", {}, {"view": ["receipt"]}),
    ("read_task_plan", "plan", {"view": "full"}, {"view": ["full"]}),
    ("read_confirmation", "confirmation", {}, {"view": ["receipt"]}),
    ("read_confirmation", "confirmation", {"view": "full"}, {"view": ["full"]}),
))
def test_versioned_project_read_uses_same_scope_query_and_view(monkeypatch, capsys, action, suffix, arguments, query):
    path = f"/api/projects/demo/guided-task/read/v1/{suffix}"
    expected = {"project_id": "demo", "revision": 4}
    seen = []

    class Opener:
        def open(self, request, timeout):
            parts = urlsplit(request.full_url)
            seen.append((request.get_method(), parts.path, parse_qs(parts.query)))
            assert request.data is None
            return ReadResponse(expected, versioned=True)

    monkeypatch.setattr(cli_task, "build_opener", lambda *_: Opener())
    assert main(["task", action, "--project-id", "demo", "--input", json.dumps(arguments)]) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert seen == [("GET", path, query)]


@pytest.mark.parametrize(("responses", "timeouts", "code"), (
    ((502, 503, 504, 200), (2, 1.75, 1.25, .25), 0),
    ((409, 200), (2, 1.75), 0),
    ((503,), (2, 1.75, 1.25, .25), 1),
    ((502, 403), (2, 1.75), 1),
    ((504, 404), (2, 1.75), 1),
))
def test_versioned_run_lookup_retries_only_transient_errors(monkeypatch, capsys, responses, timeouts, code):
    route = "/api/projects/demo/guided-task/read/v1/export-package?run_id=original"
    result = {"project_id": "demo", "run_id": "original", "snapshot_id": "snapshot", "verified": True,
              "contents": ["action_attempt.json"]}
    reads = []
    bodies = []
    now = 0.0

    def advance(seconds):
        nonlocal now
        now += seconds

    class Opener:
        def open(self, request, timeout):
            assert (request.get_method(), request.full_url) == ("GET", "http://127.0.0.1:8000" + route)
            response = responses[min(len(reads), len(responses) - 1)]
            reads.append(timeout)
            if response == 200:
                return ReadResponse(result, versioned=True)
            detail = {"code": "RUN_PACKAGE_CHANGED"} if response == 409 else "preserve this error"
            body = ReadResponse({"detail": detail})
            bodies.append(body)
            raise HTTPError(route, response, "unavailable", {}, body)

    monkeypatch.setattr(cli_task, "build_opener", lambda *_: Opener())
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", advance)
    monkeypatch.delenv("FNIRS_TASK_API_URL", raising=False)
    args = ["task", "read_export", "--project-id", "demo", "--input", '{"run_id":"original"}', "--timeout", "2"]
    assert main(args) == code
    out = capsys.readouterr()
    assert reads == list(timeouts) and all(body.closed for body in bodies)
    if not code:
        assert json.loads(out.out) == result
    elif responses[-1] in {403, 404}:
        assert "preserve this error" in out.err
    else:
        assert "Lookup timed out" in out.err and now == 2


def test_guided_read_does_not_print_oversize_http_error(monkeypatch, capsys):
    class Opener:
        def open(self, request, timeout):
            error = ReadResponse({"detail": "internal diagnostic " * 2048})
            raise HTTPError(request.full_url, 403, "Forbidden", {}, error)

    monkeypatch.setattr(cli_task, "build_opener", lambda *_: Opener())
    assert main(["task", "read_export", "--project-id", "demo", "--run-id", "original"]) == 1
    out = capsys.readouterr()
    assert not out.out
    assert out.err == "Guided API returned HTTP 403\n"


@pytest.mark.parametrize(("scenario", "expected_exit", "catalog_fallback"), (
    ("legacy_html", 0, True),
    ("legacy_absent_endpoint", 0, True),
    ("disabled", 1, False),
    ("missing_run", 1, False),
    ("denied", 1, False),
    ("wrong_attempt", 1, False),
))
def test_guided_read_v1_requires_the_version_signal_and_preserves_rejections(
    monkeypatch, tmp_path, capsys, scenario, expected_exit, catalog_fallback,
):
    action = "read_formal"
    fast = "/api/projects/demo/guided-task/read/v1/attempts/attempt-1"
    canonical = "/api/projects/demo/guided-task/attempts/attempt-1"
    catalog = "/api/guided-task/actions"
    status = {"project_id": "demo", "attempt_id": "attempt-1", "status": "completed"}
    seen = []

    class Opener:
        def open(self, request, timeout):
            parts = urlsplit(request.full_url)
            assert request.get_method() == "GET"
            seen.append(parts.path)
            if parts.path == catalog:
                assert catalog_fallback
                return ReadResponse({"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)})
            if parts.path == canonical:
                assert catalog_fallback
                return ReadResponse(status)
            assert parts.path == fast
            if scenario == "legacy_html":
                # Earlier WebUI servers can answer unknown paths with the SPA.
                return ReadResponse(b"<html>Legacy WebUI</html>")
            if scenario == "wrong_attempt":
                return ReadResponse({**status, "attempt_id": "different"}, versioned=True)
            error = {"legacy_absent_endpoint": (404, "Not Found"),
                     "disabled": (404, "Guided task is disabled."),
                     "missing_run": (404, "Execution attempt not found"),
                     "denied": (401, "Authentication failed")}[scenario]
            raise HTTPError(request.full_url, error[0], error[1], {}, ReadResponse({"detail": error[1]}))

    monkeypatch.setattr(cli_task, "build_opener", lambda *_: Opener())
    infile = tmp_path / "request.json"
    infile.write_text(json.dumps({"attempt_id": "attempt-1"}))
    assert main(["task", action, "--project-id", "demo", "--input", str(infile), "--wait"]) == expected_exit
    output = capsys.readouterr()
    assert seen == ([fast, catalog, canonical] if catalog_fallback else [fast])
    if catalog_fallback:
        assert json.loads(output.out) == status
    else:
        assert not output.out and output.err


@pytest.mark.parametrize("scope", ("state", "selected", "all", "changed", "wrong_project"))
def test_save_task_preflight_on_the_requested_revision(monkeypatch, tmp_path, capsys, scope):
    project = "/api/projects/demo/guided-task"
    state_path = f"{project}/read/v1/state"
    full_path = f"{project}/read/v1/preflight"
    state = {
        "active": True, "revision": 4, "records": [{"record_id": "b"}, {"record_id": "a"}],
        "next_request": {
            "action": "read_task_state", "method": "GET",
            "path": project if scope != "wrong_project" else "/api/projects/other/guided-task",
        },
    }
    batch = {
        "project_id": "demo", "revision": 5 if scope == "changed" else 4,
        "inspections": [{"record_id": "b", "diagnostics": []}, {"record_id": "a", "diagnostics": []}],
    }
    seen = []

    def request(self, method, path, body=None, *, timeout=None):
        seen.append((method, path))
        if path == full_path:
            raise HTTPError(path, 404, "Not Found", {}, ReadResponse({"detail": "Not Found"}))
        if path == state_path:
            return state
        if path == f"{state_path}?record_ids=b&record_ids=a":
            return batch
        assert path == f"{project}?record_ids=b&record_ids=a"
        return batch

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    destination = tmp_path / "preflight.json"
    arguments = ["task", "read_task_state", "--project-id", "demo", "--output", str(destination)]
    if scope != "state":
        arguments += ["--preflight"]
    if scope == "selected":
        arguments += ["--input", '{"record_ids":["b","a"]}']
    assert main(arguments) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["details_status"] == "saved"
    assert receipt["details_sha256"] == sha256(destination.read_bytes()).hexdigest()
    saved = json.loads(destination.read_text())
    if scope == "selected":
        assert seen == [("GET", f"{state_path}?record_ids=b&record_ids=a")]
        assert saved == batch and receipt["inspection_count"] == 2
    elif scope == "state":
        assert seen == [("GET", state_path)] and saved == state
        assert receipt["record_count"] == 2
    elif scope == "wrong_project":
        assert seen == [("GET", full_path), ("GET", state_path)] and saved["preflight_status"] == "unverified"
        assert "batch_preflight" not in saved
    else:
        assert seen == [("GET", full_path), ("GET", state_path), ("GET", f"{project}?record_ids=b&record_ids=a")]
        if scope == "all":
            assert saved["batch_preflight"] == batch and saved["preflight_status"] == "completed"
            assert receipt["inspection_count"] == 2
            assert receipt["next_request"]["body"] == {"revision": 4}
        else:
            assert saved["preflight_status"] == "revision_changed"
            assert "batch_preflight" not in saved and receipt["next_request"] == state["next_request"]


@pytest.mark.parametrize("case", ("saved", "not_ready", "changed", "wrong_project", "denied", "conflict"))
def test_full_preflight_reads_one_versioned_response(monkeypatch, tmp_path, capsys, case):
    project = "/api/projects/demo/guided-task"
    path = f"{project}/read/v1/preflight"
    state = {
        "active": case != "not_ready", "revision": 4, "records": [{"record_id": "a"}],
        "next_request": {"action": "read_task_state", "method": "GET", "path": project},
    }
    batch = {"project_id": "demo", "revision": 5 if case == "changed" else 4,
             "inspections": [{"record_id": "a", "diagnostics": []}]}
    seen = []

    def request(self, method, url, body=None, *, timeout=None):
        seen.append((method, url))
        assert url == path
        if case in {"denied", "conflict"}:
            status = 401 if case == "denied" else 409
            raise HTTPError(url, status, "request rejected", {}, ReadResponse({"detail": "request rejected"}))
        return {"project_id": "other" if case == "wrong_project" else "demo",
                "state": state, "batch_preflight": None if case == "not_ready" else batch}

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    target = tmp_path / "preflight.json"
    refused = case in {"wrong_project", "denied", "conflict"}
    arguments = ["task", "read_task_state", "--preflight", "--project-id", "demo", "--output", str(target)]
    assert main(arguments) == int(refused)
    assert seen == [("GET", path)]
    output = capsys.readouterr()
    if refused:
        assert not target.exists() and not output.out
        return
    expected = {"saved": "completed", "not_ready": "not_ready", "changed": "revision_changed"}[case]
    saved = json.loads(target.read_text())
    assert json.loads(output.out)["details_sha256"] == sha256(target.read_bytes()).hexdigest()
    assert saved["preflight_status"] == expected
    if case == "saved":
        assert saved["batch_preflight"] == batch and saved["next_request"]["body"] == {"revision": 4}
    else:
        assert "batch_preflight" not in saved
