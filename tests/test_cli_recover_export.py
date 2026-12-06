"""Check the read-only handoff from an original submission key to its package."""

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


@pytest.mark.parametrize(
    ("scenario", "expected", "reads", "save_details"),
    (
        ("available", "available", 1, False), ("lost_package_reply", "available", 2, False),
        ("changing_package", "available", 2, False), ("package_missing", "missing", 1, False),
        ("unrelated_404", "unavailable", 1, False), ("refused", "unavailable", 1, False),
        ("lookup_timeout", "timed_out", 2, False), ("wrong_snapshot", "unverified", 1, False),
        ("wrong_confirmation", "unverified", 1, False), ("preview", "not_ready", 0, False),
        ("partial", "not_ready", 0, False), ("legacy_key_receipt", "unverified", 0, False),
        ("bad_target", "unverified", 0, False), ("wrong_digest", None, 0, False),
        ("lost_package_reply", "available", 2, True), ("package_missing", "missing", 1, True),
        ("partial", "not_ready", 0, True), ("wrong_digest", None, 0, True),
        ("existing_file", "available", 1, True), ("save_without_export", None, 0, True),
        ("large_export_evidence", "available", 1, True), ("wrong_snapshot", "unverified", 1, True),
    ),
)
@pytest.mark.usefixtures("legacy_guided_cli_reads")
def test_recover_submission_reads_only_its_verified_export(
    monkeypatch, tmp_path, capsys, scenario, expected, reads, save_details,
):
    key = "original&key"
    root = "/api/projects/demo"
    run_id = "attempt-real"
    export_path = f"{root}/export-package"
    view = "full" if save_details else "receipt"
    recover_path = f"{root}/guided-task/submission?idempotency_key=original%26key&view={view}"
    lookup_path = f"{export_path}?run_id={run_id}"
    catalog_path = "/api/guided-task/actions?only=recover_submission"
    status = {
        "attempt_id": run_id, "project_id": "demo", "confirmation_id": "confirmation", "snapshot_id": "snapshot",
        "submission_scope": "formal:preview", "status": "completed", "status_url": f"{root}/attempts/{run_id}",
        "submission_digest": sha256(key.encode()).hexdigest(),
        "result": {"total_runs": 5, "successful": 5, "failed": 0, "failure_ids": []},
        "next_request": {"action": "export_formal", "method": "POST", "path": export_path, "body": {"run_id": run_id}},
    }
    exported = {"project_id": "demo", "run_id": run_id, "snapshot_id": "snapshot", "verified": True,
                "package_path": "/tmp/verified.zip", "contents": ["action_attempt.json"],
                "run_evidence": {"include_history": False, "method_evidence": {
                    "confirmation_id": "confirmation", "execution_plan_sha256": "b" * 64,
                    "recordings": [{"record_id": "record-1", "short_channel_status": "completed"},
                                   {"record_id": "record-2", "short_channel_status": "not_required"}],
                },
                                 "result_table_count": 1, "result_tables_sha256": {"result.csv": "a" * 64}}}
    if scenario == "large_export_evidence":
        exported["run_evidence"]["result_tables_sha256"] = {f"result-{i}.csv": "a" * 64 for i in range(150)}
        exported["run_evidence"]["result_table_count"] = 150
    if scenario == "preview":
        status["submission_scope"] = "preview:record"
    if scenario == "partial":
        status["status"] = "partial"
    if scenario == "legacy_key_receipt":
        status.pop("submission_digest")
    if scenario == "bad_target":
        status["next_request"]["body"]["run_id"] = "another-attempt"
    if scenario == "wrong_digest":
        status["submission_digest"] = "different"
    if scenario == "wrong_snapshot":
        exported["snapshot_id"] = "different"
    if scenario == "wrong_confirmation":
        exported["run_evidence"]["method_evidence"]["confirmation_id"] = "different"
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps({"idempotency_key": key, "view": "receipt"}), encoding="utf-8")
    destination = tmp_path / "recovery.json"
    if scenario == "existing_file":
        destination.write_text("preserved", encoding="utf-8")
    calls = []
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    def request(self, method, path, body=None, *, timeout=None):
        assert method == "GET" and body is None
        calls.append(path)
        if path == catalog_path:
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="recover_submission")}
        if path == recover_path:
            return status
        assert path == lookup_path
        initial = calls.count(lookup_path) == 1
        if scenario == "lookup_timeout" or scenario == "lost_package_reply" and initial:
            raise RemoteDisconnected("Lost saved-package response")
        if scenario == "changing_package" and initial:
            raise HTTPError(path, 409, "package changed", {}, BytesIO(b'{"detail":{"code":"RUN_PACKAGE_CHANGED"}}'))
        if scenario == "package_missing":
            raise HTTPError(path, 404, "missing package", {}, BytesIO(b'{"detail":{"code":"RUN_EXPORT_NOT_FOUND"}}'))
        if scenario == "unrelated_404":
            raise HTTPError(path, 404, "unknown endpoint", {}, None)
        if scenario == "refused":
            raise HTTPError(path, 403, "forbidden", {}, BytesIO(b"{}"))
        return exported

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    monkeypatch.setattr(cli_task, "monotonic", lambda: now)
    monkeypatch.setattr(cli_task, "sleep", sleep)
    args = ["task", "recover_submission", "--project-id", "demo", "--input", str(input_path),
            "--timeout", "0.5"]
    if scenario != "save_without_export":
        args.append("--read-export")
    if save_details:
        args.extend(("--output", str(destination)))
    code = main(args)
    output = capsys.readouterr()
    assert calls == [catalog_path, recover_path] + [lookup_path] * reads
    if scenario == "wrong_digest":
        assert code == 1 and "does not match" in output.err and not output.out
        assert not destination.exists()
        return
    if scenario == "existing_file":
        assert code == 1 and not output.out
        assert destination.read_text(encoding="utf-8") == "preserved"
        return
    assert code == 0
    receipt = json.loads(output.out)
    assert receipt["attempt_id"] == run_id and receipt["status"] == status["status"]
    assert receipt.get("export_status") == expected and key not in output.out
    if expected == "available":
        if save_details:
            expected_export = {field: exported[field] for field in (
                "project_id", "run_id", "snapshot_id", "package_path", "verified",
            )}
            expected_export["run_evidence"] = {
                "include_history": False, "result_table_count": exported["run_evidence"]["result_table_count"],
                "method_evidence": {"confirmation_id": "confirmation", "execution_plan_sha256": "b" * 64,
                                    "short_channel_completed": 1},
            }
            assert receipt["export_receipt"] == expected_export
            assert len(output.out.encode("utf-8")) <= 8192
        else:
            assert receipt["export_receipt"] == exported
    else:
        assert "export_receipt" not in receipt
    if scenario == "package_missing":
        assert receipt["export_http_status"] == 404
    if save_details:
        assert receipt["details_path"] == str(destination)
        assert receipt["details_sha256"] == sha256(destination.read_bytes()).hexdigest()
        assert receipt["submission_digest"] == status["submission_digest"]
        saved = json.loads(destination.read_text(encoding="utf-8"))
        assert all(saved[field] == status[field] for field in status) and saved.get("export_status") == expected
        assert saved.get("export_receipt") == (exported if expected == "available" else None)
        if scenario == "package_missing":
            assert saved["export_http_status"] == 404


def test_read_export_option_requires_recover_submission(capsys):
    assert main(["task", "read_export", "--project-id", "demo", "--read-export"]) == 1
    assert "--read-export is supported for recover_submission" in capsys.readouterr().err
