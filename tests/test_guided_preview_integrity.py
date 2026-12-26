"""Exercise the frozen single-record preview and check its scientific scope."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fnirs_flow.application import guided_task as guided
from fnirs_flow.application import task_preview as preview
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.run_executor import RunExecutor
from fnirs_flow.registry import atom_templates
from tests.test_guided_task import _RECORD, _choice, _prepare
from tests.test_guided_task import prepared as prepared


def test_first_level_dependencies_are_unambiguous():
    rows = [
        dict(atom_id="channel_output", operation="channel_output"),
        dict(atom_id="qc_metrics", operation="compute_qc"),
    ]
    for update, reason in [({"operation": "custom"}, "custom"), ({"backend_id": "other"}, "MNE"), ({}, "first-level")]:
        with pytest.raises(ValueError, match=reason):
            preview.first_level_dag(dict(atoms=[dict(rows[0], **update), rows[1]], edges=[]))
    with pytest.raises(ValueError, match="duplicate"):
        preview.first_level_dag(dict(atoms=rows + rows, edges=[]))


def test_preview_rejects_choice_drift(prepared, monkeypatch):
    store, pid, _ = prepared
    _prepare(store, pid)
    state = guided.get_guided_task(store, pid, _RECORD)

    def read():
        return preview.prepare_task_preview(store, pid, _RECORD)

    with monkeypatch.context() as m:
        m.setattr(preview, "get_import_metadata", lambda *_: dict(read_only=True))
        with pytest.raises(ValueError, match="editable"):
            read()
    for changes, reason in [
        ({"active": False}, "choices"),
        (dict(diagnostics=[SimpleNamespace(message="missing signal")]), "missing signal"),
        (dict(event_counts={"control": 2}), "contrast"),
        (dict(selection=state.selection.model_copy(update=dict(short_channel="apply"))), "applicable"),
    ]:
        with monkeypatch.context() as m:
            m.setattr(preview, "get_guided_task", Mock(return_value=state.model_copy(update=changes)))
            with pytest.raises(ValueError, match=reason):
                read()
    with monkeypatch.context() as m:
        m.setattr(preview, "validate_project_execution", lambda *_: False)
        with pytest.raises(ValueError, match="compile"):
            read()
    path = store.get_output_dir(pid) / "compiled" / "execution_dag.json"
    dag = json.loads(path.read_bytes())
    design = next(a for a in dag["atoms"] if a["atom_id"] == "design_matrix")
    design["parameters"]["conditions"].reverse()
    path.write_text(json.dumps(dag))
    with pytest.raises(ValueError, match="compiled conditions"):
        read()


def test_short_channel_round_trip_and_compiled_parameters(prepared, monkeypatch):
    store, pid, _ = prepared

    def inspect(state, *_):
        state.event_counts = {"task": 1, "control": 1}
        state.short_channels = 2

    monkeypatch.setattr(guided, "_inspect_record", inspect)
    omit = _choice(store, pid)
    choice = _choice(store, pid, short_channel="apply")
    flow = guided._read_flow(store, pid)
    original = flow.model_copy(deep=True)
    key = guided.GUIDED_SHORT_CHANNEL_ID
    with monkeypatch.context() as m:
        m.setattr(
            atom_templates, "create_method_atom_library", lambda: SimpleNamespace(create_atom=lambda *a, **kw: None)
        )
        with pytest.raises(ValueError, match="unavailable"):
            guided._configure_short_channel(flow, choice)
    guided._configure_short_channel(flow, choice)
    guided._configure_short_channel(flow, choice)
    assert sum(a.id == key for a in flow.flow_atoms) == 1
    damaged = flow.model_copy(deep=True)
    damaged.edges = [e for e in damaged.edges if e.id != "e-guided-short"]
    with pytest.raises(ValueError, match="custom"):
        guided._configure_short_channel(damaged, omit)
    guided._configure_short_channel(flow, omit)
    assert flow.edge_map() == original.edge_map()
    flow.edges = []
    with pytest.raises(ValueError, match="signal input"):
        guided._configure_short_channel(flow, choice)
    guided.configure_guided_task(store, pid, choice)
    from fnirs_flow.application.flow_use_cases import compile_project_flow

    compile_project_flow(store, pid)
    assert preview.prepare_task_preview(store, pid, _RECORD).short_channel == "apply"
    state = guided.get_guided_task(store, pid, _RECORD)
    with monkeypatch.context() as m:
        m.setattr(preview, "get_guided_task", Mock(return_value=state.model_copy(update=dict(selection=omit))))
        with pytest.raises(ValueError, match="saved Flow"):
            preview.prepare_task_preview(store, pid, _RECORD)
    path = store.get_output_dir(pid) / "compiled" / "execution_dag.json"
    dag = json.loads(path.read_bytes())
    short = next(a for a in dag["atoms"] if a["atom_id"] == key)
    short["parameters"]["short_channel_threshold"] = 0.1
    path.write_text(json.dumps(dag))
    with pytest.raises(ValueError, match="Compiled short"):
        preview.prepare_task_preview(store, pid, _RECORD)
    short["operation"] = "filtering"
    path.write_text(json.dumps(dag))
    with pytest.raises(ValueError, match="preview path"):
        preview.prepare_task_preview(store, pid, _RECORD)


@pytest.mark.parametrize(
    "case", ["cancel", "stale", "copy", "changed", "cancel_end", "failed", "confirmed", "other_run"]
)
def test_freeze_and_publish_only_the_selected_recording(prepared, monkeypatch, tmp_path, case):
    from fnirs_flow.application import task_confirmation
    from fnirs_flow.data import native

    store, pid, events = prepared
    scope = _prepare(store, pid)
    original = events.read_bytes()
    out = tmp_path / "preview"
    out.mkdir()

    def publish(self, directory, **kw):
        assert kw["input_seal"] == scope.input_seal
        item = directory / "timeline.json"
        item.write_text("{}")
        return item

    monkeypatch.setattr(preview.PreviewTimelineCapture, "publish", publish)

    def execute(record, params, dag, output, **kw):
        assert Path(record.events_path) != events and Path(record.events_path).read_bytes() == original
        assert Path(record.data_path).read_bytes() == b"placeholder"
        if case == "changed":
            events.write_bytes(original + b"\n")
        artifact = dict(type="qc", relative_path="qc.json", path="machine-specific")
        return RunExecutionResult(
            run_id="unrelated" if case == "other_run" else record.run_id,
            status="failed" if case == "failed" else "completed",
            artifacts=[artifact],
            atom_results=[dict(atom_id="qc_metrics", status="completed", artifacts=[artifact])],
            qc_summary={"qc_metrics": dict(n_channels=16, n_bad_channels=2)},
        )

    worker = Mock(side_effect=execute)
    monkeypatch.setattr(RunExecutor, "execute", worker)
    if case == "stale":
        scope = scope.model_copy(update={"compiled_seal": "old"})
    if case == "copy":
        copy = preview.copyfile

        def damaged(src, dst):
            copy(src, dst)
            dst.write_bytes(b"changed")

        monkeypatch.setattr(preview, "copyfile", damaged)
    confirmation = ""
    if case == "confirmed":
        confirmation = "signed"
        monkeypatch.setattr(task_confirmation, "check_confirmation", Mock())
        monkeypatch.setattr(native, "native_files", lambda raw: [raw, events])
    cancel = Mock(side_effect=[case == "cancel", case == "cancel_end"])

    def run():
        return preview.execute_task_preview(store, pid, scope, "attempt", out, cancel, confirmation)

    if case.startswith("cancel"):
        with pytest.raises(ExecutionCancelledError):
            run()
    elif case in {"stale", "copy", "changed", "other_run"}:
        with pytest.raises(ValueError, match="recording" if case == "other_run" else "changed"):
            run()
    else:
        result = run()
        assert result.successful == int(case == "confirmed")
        assert result.failure_ids == ([] if case == "confirmed" else [_RECORD])
        assert result.runs[0].atom_results[0].output_handles["n_bad_channels"] == 2
        assert result.runs[0].artifacts[0].path == "qc.json"
    assert (out / "timeline.json").exists() == (case == "confirmed")
    assert worker.call_count == int(case not in {"cancel", "copy", "stale"})
