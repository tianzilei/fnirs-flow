"""Verify the opt-in handoff from formal status to a single-run export."""

import json
from hashlib import sha256
from http.client import RemoteDisconnected
from io import BytesIO
from urllib.error import HTTPError

import pytest

from fnirs_flow import cli_task
from fnirs_flow.api.app import app
from fnirs_flow.api.guided_actions import guided_action_catalog
from fnirs_flow.cli import main


@pytest.mark.parametrize(("action", "option"), [
    ("export_formal", "--run-id"), ("export_formal", "--run_id"), ("read_export", "--run-id"),
])
def test_run_id_options_use_the_same_verified_export_paths(monkeypatch, capsys, action, option):
    run = "attempt-original"
    route = "/api/projects/demo/guided-task/export-package"
    read = f"/api/projects/demo/guided-task/read/v1/export-package?run_id={run}"
    discovery = "/api/guided-task/actions?only=export_formal"
    response = {"project_id": "demo", "run_id": run, "snapshot_id": "snap-original",
                "verified": True, "contents": ["action_attempt.json"], "package_path": "/tmp/verified.zip"}
    calls = []

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path, body))
        if path == discovery:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="export_formal")}
        return response

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    assert main(["task", action, "--project-id", "demo", option, run]) == 0
    assert json.loads(capsys.readouterr().out) == response
    assert calls == (
        [("GET", discovery, None), ("POST", route, {"run_id": run})]
        if action == "export_formal" else [("GET", read, None)]
    )


@pytest.mark.parametrize(
    ("scenario", "expected"),
    (
        ("completed", "completed"), ("lost_export_reply", "completed"), ("details_file", "completed"),
        ("late_export_file", "completed"),
        ("running", "not_ready"), ("partial", "not_ready"), ("failed", "not_ready"),
        ("cancelled", "not_ready"), ("bad_scope", "unverified"), ("bad_path", "unverified"),
        ("bad_target", "unverified"), ("failed_records", "unverified"),
        ("wrong_snapshot", "unverified"), ("wrong_confirmation", "unverified"),
        ("history_present", "unverified"), ("export_refused", "unavailable"),
    ),
)
@pytest.mark.usefixtures("legacy_guided_cli_reads")
@pytest.mark.parametrize("save_export", (False, True))
def test_read_formal_exports_only_the_verified_terminal_run(
    monkeypatch, tmp_path, capsys, scenario, expected, save_export,
):
    root = "/api/projects/demo/guided-task"
    run_id = "attempt-real"
    status_path = f"{root}/attempts/{run_id}"
    export_path = f"{root}/export-package"
    catalog_path = "/api/guided-task/actions?only=read_formal"
    status = {
        "attempt_id": run_id, "project_id": "demo", "confirmation_id": "confirmation", "snapshot_id": "snapshot",
        "submission_scope": "formal:preview", "status": "completed", "status_url": status_path,
        "result": {"total_runs": 5, "successful": 5, "failed": 0, "failure_ids": []},
        "next_request": {"action": "export_formal", "method": "POST", "path": export_path, "body": {"run_id": run_id}},
    }
    exported = {"project_id": "demo", "run_id": run_id, "snapshot_id": "snapshot", "verified": True,
                "package_path": "/tmp/verified.zip", "contents": ["action_attempt.json"],
                "run_evidence": {"include_history": False, "method_evidence": {"confirmation_id": "confirmation"}}}
    if expected == "not_ready":
        status["status"] = scenario
    if scenario == "bad_scope":
        status["submission_scope"] = "preview:record"
    if scenario == "bad_path":
        status["next_request"]["path"] = "/api/projects/other/export-package"
    if scenario == "bad_target":
        status["next_request"]["body"]["run_id"] = "another-attempt"
    if scenario == "failed_records":
        status["result"]["failure_ids"] = ["record-5"]
    if scenario == "wrong_snapshot":
        exported["snapshot_id"] = "different-snapshot"
    if scenario == "wrong_confirmation":
        exported["run_evidence"]["method_evidence"]["confirmation_id"] = "different-confirmation"
    if scenario == "history_present":
        exported["contents"].append("history/attempt-other.json")
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps({"attempt_id": run_id}), encoding="utf-8")
    calls = []

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path))
        if path == catalog_path:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="read_formal")}
        if path.startswith(status_path):
            return status
        if method == "POST":
            assert path == export_path and body == {"run_id": run_id}
            if scenario == "late_export_file" and save_export:
                export_output.write_text("concurrent local receipt")
            if scenario == "lost_export_reply":
                raise RemoteDisconnected("Lost export acknowledgement")
            if scenario == "export_refused":
                raise HTTPError(path, 403, "denied", {}, BytesIO(b"{}"))
            return exported
        assert path == f"{export_path}?run_id={run_id}"
        return exported

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    args = ["task", "read_formal", "--export-on-complete", "--project-id", "demo", "--input", str(input_path)]
    output = tmp_path / "detail.json"
    export_output = tmp_path / "export.json"
    if scenario == "details_file":
        args.extend(("--output", str(output)))
    if save_export:
        args.extend(("--export-output", str(export_output)))
    assert main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["attempt_id"] == run_id and receipt["export_status"] == expected
    view = "full" if scenario == "details_file" else "receipt"
    requests = [("GET", catalog_path), ("GET", f"{status_path}?view={view}")]
    if scenario not in {
        "running", "partial", "failed", "cancelled", "bad_scope", "bad_path", "bad_target", "failed_records",
    }:
        requests.append(("POST", export_path))
    if scenario == "lost_export_reply":
        requests.append(("GET", f"{export_path}?run_id={run_id}"))
        assert receipt["export_receipt"]["export_recovered"] is True
    assert calls == requests
    if expected == "completed":
        assert receipt["export_receipt"]["run_id"] == run_id
        if save_export:
            saved = receipt["export_receipt"]
            if scenario == "late_export_file":
                assert saved["details_status"] == "write_failed"
                assert export_output.read_text() == "concurrent local receipt"
            else:
                assert "next_request" not in receipt
                assert saved["details_status"] == "saved" and saved["details_path"] == str(export_output)
                assert saved["details_sha256"] == sha256(export_output.read_bytes()).hexdigest()
                assert json.loads(export_output.read_text()) == (
                    {**exported, "export_recovered": True} if scenario == "lost_export_reply" else exported
                )
    else:
        assert "export_receipt" not in receipt
        assert not export_output.exists()
    if scenario == "details_file":
        assert json.loads(output.read_text()) == status
    if scenario == "export_refused" or (save_export and scenario == "late_export_file"):
        assert receipt["next_request"] == {
            "action": "read_export", "method": "GET", "path": export_path, "arguments": {"run_id": run_id},
        }


@pytest.mark.parametrize("action", ("start_preview", "start_formal"))
def test_export_option_rejects_an_unsupported_action_before_dispatch(capsys, action):
    assert main(["task", action, "--project-id", "demo", "--export-on-complete"]) == 1
    assert "--export-on-complete is supported" in capsys.readouterr().err


@pytest.mark.parametrize("scenario", ("no_opt_in", "same_destination", "existing_export", "existing_status"))
def test_compound_export_destination_is_checked_before_dispatch(monkeypatch, tmp_path, capsys, scenario):
    def unexpected_request(*args, **kwargs):
        pytest.fail("A local destination error must stop before contacting the server.")

    monkeypatch.setattr(cli_task._TaskClient, "request", unexpected_request)
    status = tmp_path / "status.json"
    exported = tmp_path / "export.json"
    if scenario == "same_destination":
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path, target_is_directory=True)
        exported = alias / status.name
    if scenario == "existing_export":
        exported.write_text("already present")
    if scenario == "existing_status":
        status.write_text("already present")
    args = ["task", "read_formal", "--project-id", "demo", "--output", str(status), "--export-output", str(exported)]
    if scenario != "no_opt_in":
        args.append("--export-on-complete")
    assert main(args) == 1
    assert capsys.readouterr().err
    if scenario == "existing_status":
        assert status.read_text() == "already present"
    if scenario == "existing_export":
        assert exported.read_text() == "already present"


@pytest.mark.parametrize("action", ("export_formal", "read_export"))
@pytest.mark.parametrize("case", (
    "saved", "legacy", "limited_evidence", "wrong_project", "history", "missing_identity", "late_file",
))
def test_export_output_preserves_verified_run_scope(monkeypatch, tmp_path, capsys, action, case):
    destination = tmp_path / "evidence.json"
    run = "attempt-original"
    result = {
        "package_path": "/tmp/package.zip", "project_id": "demo", "run_id": run, "snapshot_id": "frozen",
        "verified": True, "contents": ["action_attempt.json", "results/table.csv"],
        "run_evidence": {
            "include_history": False, "result_table_count": 1, "result_tables_sha256": {"results/table.csv": "a" * 64},
            "method_evidence": {
                "confirmation_id": "confirmation", "execution_plan_sha256": "b" * 64,
                "recordings": [{"record_id": "sub-01", "short_channel_status": "completed"},
                               {"record_id": "sub-02", "short_channel_status": "not_required"}],
            },
        },
    }
    if case == "legacy":
        result.pop("run_evidence")
    if case == "limited_evidence":
        result["run_evidence"]["method_evidence"]["recordings"] = None
    if case == "wrong_project":
        result["project_id"] = "other"
    if case == "history":
        result["contents"].append("history/another.json")
    if case == "missing_identity":
        result["project_id"] = None
    catalog_path = "/api/guided-task/actions?only=export_formal"
    route = "/api/projects/demo/guided-task/export-package"
    read_path = f"/api/projects/demo/guided-task/read/v1/export-package?run_id={run}"
    calls = []

    def request(self, method, path, body=None, *, timeout=None):
        calls.append((method, path, body))
        if path == catalog_path:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="export_formal")}
        if case == "late_file":
            destination.write_text("keep existing data")
        return result

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    code = main(["task", action, "--project-id", "demo", "--input", json.dumps({"run_id": run}),
                 "--output", str(destination)])
    out = capsys.readouterr()
    if action == "export_formal":
        assert calls == [("GET", catalog_path, None), ("POST", route, {"run_id": run})]
    else:
        assert calls == [("GET", read_path, None)]
    if case in {"wrong_project", "history"}:
        assert code == 1 and out.err and not destination.exists()
        return
    assert code == 0
    receipt = json.loads(out.out)
    assert receipt["run_id"] == run and receipt["verified"] is True
    if case in {"saved", "legacy", "limited_evidence"}:
        assert receipt["details_status"] == "saved" and receipt["details_path"] == str(destination)
        assert receipt["details_sha256"] == sha256(destination.read_bytes()).hexdigest()
        assert json.loads(destination.read_text()) == result
        if case == "legacy":
            assert "run_evidence" not in receipt
        else:
            method = {"confirmation_id": "confirmation", "execution_plan_sha256": "b" * 64}
            if case == "saved":
                method["short_channel_completed"] = 1
            assert receipt["run_evidence"] == {
                "include_history": False, "result_table_count": 1, "method_evidence": method,
            }
    elif case == "late_file":
        assert receipt["details_status"] == "write_failed" and destination.read_text() == "keep existing data"
    else:
        assert receipt["details_status"] == "unavailable" and not destination.exists()


@pytest.mark.parametrize("action", ("export_formal", "read_export"))
def test_evidence_output_rejects_existing_file_before_export_requests(monkeypatch, tmp_path, capsys, action):
    output = tmp_path / "evidence.json"
    output.write_text("existing")

    def request(*args, **kwargs):
        raise AssertionError("Existing file must be rejected before dispatch")

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    code = main(["task", action, "--project-id", "demo", "--input", '{"run_id":"attempt-1"}',
                 "--output", str(output)])
    assert code == 1 and "already exists" in capsys.readouterr().err
    assert output.read_text() == "existing"
