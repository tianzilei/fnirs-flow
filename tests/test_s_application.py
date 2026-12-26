"""Service adapters, fail-closed task eligibility and recording identity."""

import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from fnirs_flow.application import (
    atom_trials,
)
from fnirs_flow.application import (
    data_use_cases as data,
)
from fnirs_flow.application import (
    execution_receipts as receipts,
)
from fnirs_flow.application import (
    execution_use_cases as execution,
)
from fnirs_flow.application import (
    flow_use_cases as flows,
)
from fnirs_flow.application import (
    guided_task as guided,
)
from fnirs_flow.application import (
    task_confirmation as confirm,
)
from fnirs_flow.application import (
    task_events as events,
)
from fnirs_flow.application.guided_task import _inspect_record
from fnirs_flow.application.history_use_cases import HistoryUseCases
from fnirs_flow.application.package_use_cases import PackageUseCases
from fnirs_flow.application.project_service import ProjectApplicationService
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.infrastructure.project_store import ProjectStore
from tests.test_atom_install_integrity import source
from tests.test_guided_task import _choice, _prepare, prepared  # noqa: F401
from tests.test_project_integrity import _flow


def test_ports_forward_scope_and_run_identity():
    repo = object()
    call = Mock(return_value=42)
    assert data.DataUseCases(discover=call).discover(repo, "p", "d") == 42
    call.assert_called_with(repo, "p", "d")
    assert HistoryUseCases(list_history=call).list(repo, "p") == 42
    assert PackageUseCases(export=call).export(repo, "p", profile="x") == 42
    call.assert_called_with(repo, "p", profile="x")
    flow = flows.FlowUseCases(validate=call, compile=call)
    assert flow.validate(repo, "p") == flow.compile(repo, "p") == 42
    ports = execution.ExecutionUseCases(dry_run=call, execute=call)
    assert ports.dry_run(repo, "p") == 42
    service = ProjectApplicationService(repo, ports)
    assert service.execute("p", attempt_id="run") == 42
    call.assert_called_with(repo, "p", attempt_id="run", progress_callback=None, cancel_check=None)


def test_missing_environment_and_invalid_receipt(monkeypatch):
    monkeypatch.setattr(confirm, "version", Mock(side_effect=confirm.PackageNotFoundError()))
    assert confirm._environment()["mne"] == "unavailable"
    with pytest.raises(ValueError, match="artifact references"):
        receipts.load_run_receipt(b'{"artifact_storage":"atom-artifacts-v1","result":{"runs":[null]}}')
    monkeypatch.setattr(
        atom_trials.subprocess, "run", Mock(side_effect=atom_trials.subprocess.TimeoutExpired("test", 40))
    )
    with pytest.raises(ValueError, match="40 seconds"):
        atom_trials.test_python_source(source(), None)
    monkeypatch.setattr(flows, "prepare_project_flow", Mock(side_effect=flows.ProjectBundleError("incomplete")))
    report = flows.preview_flow_validation({}, {})
    assert not report.is_valid and report.errors == ["incomplete"]


@pytest.mark.parametrize(
    "name,broken",
    [
        ("flow.json", "{"),
        ("execution_dag.json", "{"),
        ("execution_dag.json", '{"atoms":[0]}'),
        ("execution_dag.json", None),
        ("plan.json", "["),
        ("plan.json", None),
    ],
)
def test_damaged_plan_is_not_a_current_compilation(tmp_path, name, broken):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Study").id
    store.update_flow(pid, _flow("study"))
    flows.compile_project_flow(store, pid)
    assert execution.get_project_status(store, pid).compiled
    file = store.get_output_dir(pid) / "compiled" / name
    if broken is None:
        file.unlink()
    else:
        file.write_text(broken)
    status = execution.get_project_status(store, pid)
    assert not status.compiled and status.compiled_revision == status.runnable_runs == 0


def test_corrupt_manifest_does_not_silently_disable_participant_matching(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Study").id
    with store.write_transaction(pid, "setup") as tx:
        file = tx.output_dir / "compiled" / "data_manifest.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('{"runs":false}')
        tx.commit()
    before = store.get_package_path(pid).read_bytes()
    table = tmp_path / "table.csv"
    table.write_text("participant_id,group,include\nP1,A,1\n")
    with pytest.raises(ValueError, match="manifest"):
        data.import_project_participant_table(store, pid, str(table))
    assert store.get_package_path(pid).read_bytes() == before


def test_unreadable_folders_and_event_files(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Study").id
    root = tmp_path / "data"
    child = root / "private"
    child.mkdir(parents=True)
    store.set_project_data_root(pid, str(root))
    original = Path.iterdir

    def fail(path):
        if path == child:
            raise OSError("busy")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", fail)
    assert data.list_project_data_folders(store, pid)["folders"] == [
        dict(name="private", path="private", has_children=False)
    ]
    (root / "data_manifest.json").write_text("{")
    assert data.load_data_manifest(root) is None
    (root / "events.tsv").write_bytes(b"\xff")
    run = NS(source_file_role="raw_snirf", events_path="events.tsv")
    monkeypatch.setattr(events, "inspect_local_bids_nirs", lambda *a, **kw: NS(subject_session_runs=[run]))
    summary = events.read_task_event_coverage(store, pid)
    assert summary.recordings == summary.unreadable_recordings == 1 and not summary.labels


def test_failed_preflight_cannot_be_reused(prepared, tmp_path, monkeypatch):  # noqa: F811
    store, pid, _ = prepared
    _prepare(store, pid)
    flow = guided._read_flow(store, pid)
    raw = tmp_path / "bad.snirf"
    raw.write_bytes(b"truncated")
    table = tmp_path / "events.tsv"
    table.write_text("onset\tduration\ttrial_type\n0\t1\ttask\n")
    record = RunContext(run_id="test", data_path=str(raw), events_path=str(table))
    assert not guided._binding_signals_are_self_contained(tmp_path, [record])
    with monkeypatch.context() as patch:
        patch.setattr(guided, "guided_input_seal", Mock(side_effect=OSError("gone")))
        assert guided._binding_input_seal(tmp_path, [record]) is None
    for error, code in [
        (ImportError(), "BACKEND_MISSING"),
        (guided.TaskSignalStageError("stage"), "SIGNAL_STAGE_MISMATCH"),
        (guided.TaskSignalError("raw"), "SIGNAL_UNREADABLE"),
        (ValueError(), "EVENTS_INVALID"),
    ]:
        monkeypatch.setattr(guided, "inspect_mne_task_inputs", Mock(side_effect=error))
        state = guided.GuidedRecordPreflight(record_id="test")
        _inspect_record(state, record, tmp_path, flow)
        assert state.diagnostics[-1].code == code
    guided._configure_short_channel(flow, _choice(store, pid, short_channel="apply"))
    flow.get_atom(guided.GUIDED_SHORT_CHANNEL_ID).config["short_channel_threshold"] = -1
    flow.metadata.checklist[guided._GUIDE]["selection"]["short_channel"] = "apply"
    state = guided.GuidedRecordPreflight(record_id="test")
    _inspect_record(state, record, tmp_path, flow)
    assert state.diagnostics[-1].code == "SHORT_CHANNEL_CONFIG_INVALID"
    assert guided.guided_snapshot_design(flow.model_dump(mode="json", by_alias=True, exclude_none=True)) is None


def test_vendor_manifest_checks_only_included_subjects(tmp_path):
    import json

    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Study").id
    with store.write_transaction(pid, "setup") as tx:
        file = tx.output_dir / "compiled" / "data_manifest.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(
            json.dumps(
                {
                    "data_branch": "vendor_processed_hb",
                    "runs": [
                        dict(
                            linked_record_id=i,
                            fnirs_record_id=i,
                            record_pair_id=i,
                            subject_id=i,
                            signal_uri=i,
                            analysis_included=i == "01",
                        )
                        for i in ["01", "02"]
                    ],
                }
            )
        )
        tx.commit()
    table = tmp_path / "table.csv"
    table.write_text("participant_id,group,include\nsub-01,A,1\n")
    result = data.import_project_participant_table(store, pid, str(table))
    join = result["validation_report"]["join_preview"]
    assert join["matched_subjects"] == ["sub-01"] and not join["unmatched_results"]


@pytest.mark.parametrize(
    "name,replacement",
    [
        ("plan.json", {}),
        ("plan.json", ["read"]),
        ("flow.json", None),
        ("execution_dag.json", {}),
        ("plan.json", {"flow_id": "another"}),
        ("execution_dag.json", {"flow_id": "study", "atoms": [{"atom_id": "read"}]}),
        ("reproducibility_manifest.json", {}),
        ("reproducibility_manifest.json", ["invalid"]),
        ("reproducibility_manifest.json", "missing"),
        ("plan.json", "missing"),
        ("plan.json", "parameter"),
        ("execution_dag.json", "parameter"),
    ],
)
def test_compilation_is_bound_to_its_documents(tmp_path, name, replacement):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Study").id
    store.update_flow(pid, _flow("study", bandpass=True))
    flows.compile_project_flow(store, pid)
    target = store.get_output_dir(pid) / "compiled" / name
    saved = json.loads(target.read_text())
    if replacement == "parameter":
        replacement = json.loads(target.read_text())
        key = "method_atoms" if name == "plan.json" else "atoms"
        replacement[key][-1]["parameters"]["h_freq"] = 3.75
    if replacement == "missing":
        target.unlink()
    else:
        target.write_text(json.dumps(replacement))
    state = execution.get_project_status(store, pid)
    assert not state.compiled and state.compiled_revision == state.runnable_runs == 0
    with pytest.raises(flows.StaleCompiledPlanError):
        flows.assert_compiled_plan_current(store, pid)
    with pytest.raises(flows.StaleCompiledPlanError):
        execution.validate_project_execution(store, pid)
    target.write_text(json.dumps(saved, sort_keys=True))
    flows.assert_compiled_plan_current(store, pid)
    assert execution.get_project_status(store, pid).compiled


def test_local_legacy_plan_without_compiler_digests(tmp_path):
    store = ProjectStore(tmp_path / "legacy")
    pid = store.create("Legacy").id
    store.update_flow(pid, _flow("legacy"))
    flows.compile_project_flow(store, pid)
    directory = store.get_output_dir(pid) / "compiled"
    (directory / "plan.json").write_text('{"flow_id":"legacy"}')
    (directory / "reproducibility_manifest.json").unlink()
    flows.assert_compiled_plan_current(store, pid)
    assert execution.get_project_status(store, pid).compiled


@pytest.mark.parametrize("mode", ["current", "legacy", "altered"])
def test_trust_decision_preserves_compilation_integrity(mode, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from fnirs_flow.api import app as api
    from tests.test_api_export import _create_and_compile_flow

    store = ProjectStore(tmp_path / "store")
    monkeypatch.setattr(api, "_store", store)
    client = TestClient(api.app)
    pid = _create_and_compile_flow(client, tmp_path)
    key = store.get_flow(pid)["flow_atoms"][0]["id"]
    if mode != "current":
        with store.write_transaction(pid, "restore") as tx:
            directory = tx.output_dir / "compiled"
            path = directory / "plan.json"
            plan = json.loads(path.read_text())
            if mode == "legacy":
                (directory / "reproducibility_manifest.json").unlink()
                plan.pop("schema_version")
            else:
                plan["flow_id"] = "other"
            path.write_text(json.dumps(plan))
            tx.commit()
    rev = store.get(pid).revision
    reply = client.post(f"/api/projects/{pid}/trust-atom/{key}")
    if mode == "altered":
        assert reply.status_code == 409 and store.get(pid).revision == rev
        assert not execution.get_project_status(store, pid).compiled
    else:
        assert reply.status_code == 200, reply.text
        flows.assert_compiled_plan_current(store, pid)
        assert execution.get_project_status(store, pid).compiled


def test_preview_refuses_missing_graph_and_unrelated_parameter_drift(prepared):  # noqa: F811
    from fnirs_flow.application import task_preview
    from tests.test_guided_task import _RECORD

    store, pid, _ = prepared
    _prepare(store, pid)
    target = store.get_output_dir(pid) / "compiled" / "execution_dag.json"
    original = json.loads(target.read_text())
    target.unlink()
    with pytest.raises(ValueError, match="compile"):
        task_preview.prepare_task_preview(store, pid, _RECORD)
    original["atoms"][0]["parameters"]["sample_limit"] = 10
    target.write_text(json.dumps(original))
    with pytest.raises(flows.StaleCompiledPlanError):
        task_preview.prepare_task_preview(store, pid, _RECORD)
