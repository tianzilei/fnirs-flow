"""Verify the combined binding and read-only preflight action."""

import json
from http.client import RemoteDisconnected
from io import BytesIO
from urllib.error import HTTPError

import pytest

from fnirs_flow import cli_task
from fnirs_flow.api.app import app
from fnirs_flow.api.guided_actions import guided_action_catalog
from fnirs_flow.application.guided_writes import guided_write_sha256
from fnirs_flow.cli import main


@pytest.mark.parametrize(
    ("scenario", "expected"),
    (
        ("normal", "completed"),
        ("lost_bind", "completed"),
        ("lost_batch", "completed"),
        ("batch_timeout", "timed_out"),
        ("unverified_bind", "binding_unverified"),
        ("duplicate_records", "binding_unverified"),
        ("wrong_project", "unverified"),
        ("wrong_revision", "revision_changed"),
        ("wrong_order", "unverified"),
        ("incomplete_batch", "unverified"),
        ("diagnostics", "diagnostics"),
        ("refused", "unavailable"),
    ),
)
def test_bind_preflight_uses_the_confirmed_binding(monkeypatch, tmp_path, capsys, scenario, expected):
    task = "/api/projects/demo/guided-task"
    catalog_path = "/api/guided-task/actions?only=bind_task_data"
    batch_path = f"{task}?record_ids=b&record_ids=a"
    submitted = {"revision": 4}
    binding = {
        "active": True, "revision": 5,
        "records": [{"record_id": "b"}, {"record_id": "a"}],
        "guided_write_sha256": guided_write_sha256("demo", "bind_task_data", {"data_path": None, **submitted}),
        "next_request": {"action": "read_task_state", "method": "GET", "path": task},
    }
    scoped_path = f"{task}/read/v1/binding-preflight?base_revision=4&request_sha256={binding['guided_write_sha256']}"
    if scenario == "unverified_bind":
        binding["guided_write_sha256"] = "different-write"
    if scenario == "duplicate_records":
        binding["records"][1]["record_id"] = "b"
    batch = {"project_id": "demo", "revision": 5,
             "inspections": [{"record_id": "b", "diagnostics": []}, {"record_id": "a", "diagnostics": []}]}
    if scenario == "wrong_project":
        batch["project_id"] = "other"
    if scenario == "wrong_revision":
        batch["revision"] = 6
    if scenario == "wrong_order":
        batch["inspections"].reverse()
    if scenario == "incomplete_batch":
        batch["inspections"].pop()
    if scenario == "diagnostics":
        batch["inspections"][0]["diagnostics"] = [{"code": "TEST_DIAGNOSTIC", "message": "Check the input."}]
    calls = []
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path))
        if path == catalog_path:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="bind_task_data")}
        if method == "POST":
            assert path == f"{task}/bind" and body == submitted
            if scenario == "lost_bind":
                raise RemoteDisconnected("Lost the binding response")
            return binding
        if scenario == "lost_bind" and path == scoped_path:
            raise HTTPError(path, 404, "Not Found", {}, BytesIO(b'{"detail":"Not Found"}'))
        if path == task:
            assert scenario == "lost_bind"
            return binding
        assert method == "GET" and path == batch_path
        if scenario == "refused":
            raise HTTPError(path, 403, "forbidden", {}, BytesIO(b"{}"))
        if scenario == "batch_timeout" or (scenario == "lost_batch" and calls.count(("GET", batch_path)) == 1):
            raise RemoteDisconnected("Lost the preflight response")
        return batch

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", sleep)
    args = tmp_path / "input.json"
    args.write_text(json.dumps(submitted), encoding="utf-8")
    assert main(["task", "bind_task_data", "--preflight", "--project-id", "demo", "--input", str(args),
                 "--timeout", "0.5"]) == 0
    stdout = json.loads(capsys.readouterr().out)
    expected_calls = [("GET", catalog_path), ("POST", f"{task}/bind")]
    if scenario == "lost_bind":
        expected_calls.extend((("GET", scoped_path), ("GET", task)))
        assert stdout["binding_recovered"] is True
    if expected != "binding_unverified":
        expected_calls += [("GET", batch_path)] * (2 if scenario in {"lost_batch", "batch_timeout"} else 1)
    assert calls == expected_calls
    assert stdout["revision"] == binding["revision"] and stdout["records"] == binding["records"]
    assert stdout["preflight_status"] == expected
    if expected in {"completed", "diagnostics"}:
        assert stdout["batch_preflight"] == batch
    else:
        assert "batch_preflight" not in stdout
    if expected == "completed":
        assert stdout["next_request"] == {
            "action": "prepare_task", "method": "POST", "path": f"{task}/prepare", "body": {"revision": 5},
            "required_fields": ["record_id", "positive", "negative", "short_channel"],
        }
    else:
        assert stdout["next_request"] == binding["next_request"]
    if scenario == "refused":
        assert stdout["preflight_http_status"] == 403


def test_preflight_option_requires_bind(capsys):
    assert main(["task", "actions", "--preflight"]) == 1
    assert "--preflight is supported for bind_task_data" in capsys.readouterr().err


@pytest.mark.parametrize("scenario", ["saved", "pending", "retry", "wrong_binding", "wrong_batch", "occupied"])
def test_binding_recovery_and_preflight_save_use_one_verified_read(monkeypatch, tmp_path, capsys, scenario):
    task = "/api/projects/demo/guided-task"
    catalog = "/api/guided-task/actions?only=bind_task_data"
    digest = guided_write_sha256("demo", "bind_task_data", {"revision": 4, "data_path": None})
    lookup = f"{task}/read/v1/binding-preflight?base_revision=4&request_sha256={digest}"
    destination = tmp_path / "preflight.json"
    binding = {"active": True, "revision": 5, "guided_write_sha256": digest,
               "records": [{"record_id": "b"}, {"record_id": "a"}]}
    batch = {"project_id": "demo", "revision": 5,
             "inspections": [{"record_id": "b", "diagnostics": []}, {"record_id": "a", "diagnostics": []}]}
    if scenario == "wrong_binding":
        binding["guided_write_sha256"] = "wrong-fingerprint"
    if scenario == "wrong_batch":
        batch["revision"] = 6
    calls = []

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path))
        if path == catalog:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="bind_task_data")}
        if method == "POST":
            assert path == f"{task}/bind" and body == {"revision": 4}
            raise RemoteDisconnected("Lost the binding response")
        assert path == lookup
        if calls.count(("GET", lookup)) == 1:
            if scenario == "pending":
                return {"project_id": "demo", "state": {"active": True, "revision": 4}, "batch_preflight": None}
            if scenario == "retry":
                raise HTTPError(path, 503, "retry", {}, BytesIO(b"Temporarily unavailable"))
        if scenario == "occupied":
            destination.write_text("concurrent file", encoding="utf-8")
        return {"project_id": "demo", "state": binding, "batch_preflight": batch}

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "sleep", lambda seconds: None)
    rc = main(["task", "bind_task_data", "--preflight", "--project-id", "demo", "--input", '{"revision":4}',
               "--output", str(destination)])
    out = capsys.readouterr()
    assert calls == [("GET", catalog), ("POST", f"{task}/bind")] + [("GET", lookup)] * (
        2 if scenario in {"pending", "retry"} else 1
    )
    if scenario == "wrong_binding":
        assert rc == 1 and not out.out and "No saved revision matches" in out.err
        assert not destination.exists()
        return
    receipt = json.loads(out.out)
    assert rc == 0 and receipt["binding_recovered"] and receipt["revision"] == 5
    if scenario == "occupied":
        assert receipt["details_status"] == "write_failed"
        assert destination.read_text(encoding="utf-8") == "concurrent file"
        return
    evidence = json.loads(destination.read_text(encoding="utf-8"))
    assert receipt["details_status"] == "saved" and evidence["binding_recovered"]
    if scenario == "wrong_batch":
        assert evidence["preflight_status"] == "revision_changed" and "batch_preflight" not in evidence
    else:
        assert evidence["batch_preflight"] == batch and receipt["inspection_count"] == 2


def test_bind_preflight_refuses_existing_output_before_writing(monkeypatch, capsys, tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("An existing file must be rejected before the binding request")

    destination = tmp_path / "preflight.json"
    destination.write_text("existing", encoding="utf-8")
    monkeypatch.setattr(cli_task._TaskClient, "request", unexpected)
    assert main(["task", "bind_task_data", "--preflight", "--output", str(destination)]) == 1
    assert "already exists" in capsys.readouterr().err and destination.read_text(encoding="utf-8") == "existing"
