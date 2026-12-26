"""The readiness check and execution must select the same recording."""

import json
from unittest.mock import MagicMock, Mock

import pytest

from fnirs_flow.application import execution_use_cases as app
from fnirs_flow.application import flow_use_cases as flows
from fnirs_flow.application.execution_receipts import compact_run_receipt, load_run_receipt
from fnirs_flow.execution import plan_loader, service
from fnirs_flow.execution.models import ExecutionRequest, ExecutionResult
from fnirs_flow.infrastructure.project_store import ProjectStore


def manifest(root, **fields):
    compiled = root / "compiled"
    compiled.mkdir(exist_ok=True)
    (compiled / "data_manifest.json").write_text(json.dumps(dict(dataset_id="source", **fields)))
    return compiled


def test_signal_identity_after_rebinding(tmp_path):
    root = tmp_path / "current"
    root.mkdir()
    old = tmp_path / "a.snirf"
    old.write_text("old")
    (root / "a.snirf").write_text("new")
    (root / "link").symlink_to(old)
    rows = [
        dict(uri="external-data://source/a.snirf"),
        dict(uri="external-data://source/link"),
        dict(uri="external-data://other/a.snirf"),
        dict(uri="external-data://source/../a.snirf"),
        dict(path=str(old), relative_path="gone"),
        dict(path=str(old), relative_path="../a.snirf"),
        dict(path=str(old), relative_path="a.snirf"),
        dict(uri="external-data://source/missing"),
        dict(uri="external-data://source/a.snirf", relative_path="different"),
    ]
    compiled = manifest(tmp_path, subject_session_runs=[dict(subject=str(i), **r) for i, r in enumerate(rows)])
    req = ExecutionRequest(project_dir=str(tmp_path), data_root=str(root))
    result = plan_loader.resolve_runs(compiled, req)
    expected = str(root / "a.snirf")
    assert [r.data_path for r in result] == [expected, "", "", "", "", "", expected, "", ""]
    assert app._runnable_manifest_runs(compiled, root) == 2


def test_vendor_ready_uses_preflight_resolution(tmp_path):
    root = tmp_path / "new"
    root.mkdir()
    (root / "signal.csv").touch()
    old = tmp_path / "old.csv"
    old.touch()
    (root / "link").symlink_to(old)
    urls = [
        "external-data://source/nested/signal.csv",
        "external-data://source/signal.csv",
        "external-data://source/../old.csv",
        "external-data://source/link",
        "external-data://source/missing",
        "signal.csv",
        str(old),
        "",
    ]
    compiled = manifest(tmp_path, data_branch="vendor_processed_hb", runs=[dict(signal_uri=v) for v in urls])
    assert app._runnable_manifest_runs(compiled, root) == 4
    assert app._runnable_manifest_runs(compiled) == 1


def test_partial_receipts_and_typed_metadata():
    first = dict(path="a", count=1)
    second = dict(path="b", count=True)
    rows = [
        dict(artifacts=[first], atom_results=[dict(artifacts=[first])]),
        dict(artifacts=[second], atom_results=[dict(artifacts=[dict(second, count=1)])]),
    ]
    receipt = dict(result=dict(runs=rows))
    original = json.dumps(receipt)
    compact_run_receipt(receipt)
    assert "artifacts" not in rows[0]
    restored = load_run_receipt(json.dumps(receipt).encode())
    assert restored == json.loads(original)
    assert restored["result"]["runs"][1]["artifacts"][0]["count"] is True
    for invalid in ([], dict(artifact_storage="v2")):
        with pytest.raises(ValueError):
            load_run_receipt(json.dumps(invalid).encode())


def test_disappearing_flow_never_publishes(tmp_path, monkeypatch):
    real = ProjectStore(tmp_path / "store")
    assert not flows.validate_project_flow(real, "missing").is_valid
    assert not flows.check_flow({}).is_valid
    store = MagicMock()
    store.get.return_value = None
    assert app.get_project_status(store, "p") is None
    assert flows.load_project_compile_result(store, "p") is None
    store.get.return_value = object()
    store.read_committed_outputs.return_value = None
    assert flows.load_project_compile_result(store, "p") is None
    store.get_flow.return_value = None
    assert not flows.validate_project_flow(store, "p").is_valid
    assert app.execute_project_runs(store, "p") is None
    assert flows.compile_project_flow_to_staging(store, "p", tmp_path) is None
    store.get_flow.side_effect = [{"id": "a"}, None]
    monkeypatch.setattr(flows, "assert_project_editable", Mock())
    assert flows.compile_project_flow(store, "p") is None
    store.write_transaction.return_value.__enter__.return_value.commit.assert_not_called()
    store.update_state.assert_not_called()


def test_quarantined_and_missing_inputs(monkeypatch, tmp_path):
    store = Mock()
    store.get_output_dir.return_value = tmp_path
    store.get_flow.return_value = {"id": "flow"}
    assert not app.validate_project_execution(store, "p")
    compiled = manifest(tmp_path, subject_session_runs=[dict(path=str(tmp_path / "data"))])
    (tmp_path / "data").touch()
    (compiled / "execution_dag.json").write_text('{"atoms":[]}')
    monkeypatch.setattr(app, "get_import_metadata", lambda *_: dict(quarantined_atoms=["custom"]))
    store.get_dataset_binding.return_value = None
    with pytest.raises(app.ProjectQuarantineError, match="custom"):
        app.validate_project_execution(store, "p")


def test_processed_dry_run_propagates_eligibility(monkeypatch, tmp_path):
    from fnirs_flow.execution import processed_hb_pipeline

    store = Mock()
    store.get_flow.return_value = None
    store.get_output_dir.return_value = tmp_path
    store.get_dataset_binding.return_value = tmp_path
    compiled = manifest(tmp_path, data_branch="vendor_processed_hb")
    dry = Mock(
        return_value={
            "records": [
                dict(fnirs_record_id="a", eligible=True, record_pair_id="1"),
                dict(fnirs_record_id="b", eligible=False, record_pair_id="2"),
            ]
        }
    )
    monkeypatch.setattr(processed_hb_pipeline, "dry_run_processed_hb", dry)
    result = app.dry_run_project(store, "p")
    dry.assert_called_once_with(compiled, data_root=tmp_path)
    assert [(r["run_id"], r["status"]) for r in result.planned_runs] == [("a", "planned"), ("b", "skipped")]


def test_execution_errors_cannot_mark_success(monkeypatch, tmp_path):
    store = Mock()
    store.get_flow.return_value = {"metadata": {}}
    store.get_output_dir.return_value = tmp_path
    store.get_design_head.return_value = None
    monkeypatch.setattr(app, "validate_project_execution", lambda *_: True)
    monkeypatch.setattr(app, "create_snapshot", lambda *_: None)
    monkeypatch.setattr(app, "read_recommendation_decision", lambda *_: None)
    worker = Mock(return_value=ExecutionResult(total_runs=1, successful_runs=1))
    monkeypatch.setattr(service.ExecutionService, "execute", worker)
    assert app.execute_project_runs(store, "p", confirmed_data_root=tmp_path).successful == 1
    assert worker.call_args.args[0].data_root == str(tmp_path)
    store.update_state.reset_mock()
    for error in [app.ProjectDataNotReadyError("not ready"), RuntimeError("crash")]:
        worker.side_effect = error
        with pytest.raises(type(error), match=str(error)):
            app.execute_project_runs(store, "p")
        store.update_state.assert_not_called()
    store.get_flow.return_value = {"metadata": {"checklist": {"guided_task": {"mode": "own"}}}}
    with pytest.raises(ValueError, match="snapshot"):
        app.execute_project_runs(store, "p", attempt_id="attempt", confirmation={})
    assert worker.call_count == 3
