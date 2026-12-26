"""Inspect original files, cache reuse, and historical choices."""

from collections import OrderedDict
from unittest.mock import Mock

import pytest

from fnirs_flow.application import guided_task as guided
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.infrastructure.project_store import ProjectStore
from tests.test_guided_task import _RECORD, _choice, _prepare
from tests.test_guided_task import prepared as prepared


def test_missing_and_unbound_projects(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    with pytest.raises(KeyError):
        guided.get_guided_task(store, "missing")
    with pytest.raises(KeyError):
        guided._check_preflight_revision(store, "missing", 1)
    project = store.create("example")
    pid = project.id
    with pytest.raises(ValueError, match="Start"):
        guided.preflight_guided_records(store, pid, [_RECORD])
    guided.start_guided_task(store, pid, guided.GuidedTaskStart(mode="example", revision=project.revision))
    preflight = guided.read_guided_full_preflight(store, pid)
    assert preflight.batch_preflight is None and preflight.state.mode == "example"
    with pytest.raises(ValueError, match="new project"):
        guided.start_guided_task(store, pid, guided.GuidedTaskStart(mode="own", revision=preflight.state.revision))
    with pytest.raises(guided.GuidedTaskDataUnboundError):
        guided.preflight_guided_records(store, pid, [_RECORD])


def test_missing_record_inputs(tmp_path, monkeypatch):
    root = tmp_path
    raw = tmp_path / "input.hdr"
    raw.touch()
    record = RunContext(run_id="r")
    assert not guided._binding_signals_are_self_contained(root, [record])
    assert guided._binding_input_seal(root, [record]) is None
    for name, code in [("", "SIGNAL_MISSING"), (str(raw), "EVENTS_MISSING")]:
        state = guided.GuidedRecordPreflight(record_id="r")
        record.data_path = name
        guided._inspect_record(state, record, root, None)
        assert [d.code for d in state.diagnostics] == [code]
    assert not guided._binding_signals_are_self_contained(root, [record])
    store = Mock()
    store.get_output_dir.return_value = tmp_path
    store.get_dataset_binding.return_value = root
    monkeypatch.setattr(guided, "load_data_manifest", lambda *_: dict(dataset_id="d"))
    assert guided.resolve_guided_records(store, "p", "d") == (root, [])
    with pytest.raises(ValueError, match="Select"):
        guided.selected_guided_record(store, "p", "d", "r")
    monkeypatch.setattr(guided, "resolve_guided_records", lambda *_: (root, [record]))
    with pytest.raises(ValueError, match="Relink"):
        guided.selected_guided_record(store, "p", "d", "r")
    monkeypatch.setattr(guided, "_inspect_preflight_records", lambda *a: "inspected")
    assert guided._binding_preflight_replay(store, "p", 1, "r", None, root, [record]) == "inspected"


def test_checked_hdf_storage_and_replay_eviction(prepared, monkeypatch):
    h5py = pytest.importorskip("h5py")
    store, pid, events = prepared
    state, flow, root, records = guided._read_guided_task_state(store, pid)
    raw = guided.guided_record_inputs(records[0], root)[0]
    with h5py.File(raw, "w") as h:
        h.create_group("nirs").create_dataset("data", data=[1.0, 2.0])
    assert guided._binding_signals_are_self_contained(root, records)
    monkeypatch.setattr(guided, "_binding_replays", OrderedDict())
    monkeypatch.setattr(guided, "_BINDING_REPLAY_ENTRIES", 1)
    for request in ["one", "two"]:
        batch = guided._binding_preflight_replay(store, pid, state.revision, request, flow, root, records)
        assert batch.inspections[0].event_counts["control"] == 1
    assert len(guided._binding_replays) == 1 and next(iter(guided._binding_replays))[3] == "two"
    with h5py.File(raw, "a") as h:
        h.create_dataset("external", shape=(2,), dtype="d", external=[("raw.bin", 0, 16)])
    assert not guided._binding_signals_are_self_contained(root, records)
    with monkeypatch.context() as patch:
        patch.setattr(guided, "_BINDING_REPLAY_MAX_INPUT_BYTES", 1)
        assert guided._binding_input_seal(root, records) is None
    with monkeypatch.context() as patch:
        patch.setattr(guided, "guided_record_inputs", Mock(side_effect=[(raw, events), (raw, raw)]))
        assert guided._binding_input_seal(root, records) is None

    def inspect(*args):
        events.write_text("now changed")
        return "digest"

    monkeypatch.setattr(guided, "guided_input_seal", inspect)
    assert guided._binding_input_seal(root, records) is None


def test_snapshot_cannot_claim_another_contrast_or_regression(prepared):
    store, pid, _ = prepared
    _prepare(store, pid)
    flow = guided._read_flow(store, pid)

    def snapshot():
        return guided.guided_snapshot_design(flow.model_dump(mode="json", by_alias=True, exclude_none=True))

    assert snapshot().positive == "task"
    settings = flow.metadata.checklist[guided._GUIDE]
    settings["version"] = 2
    assert snapshot() is None
    settings["version"] = 1
    settings["selection"]["short_channel"] = "apply"
    assert snapshot() is None
    settings["selection"]["short_channel"] = "omit"
    settings["selection"]["negative"] = "new"
    assert snapshot() is None
    flow.flow_atoms = []
    with pytest.raises(ValueError, match="custom"):
        guided._guided_atoms(flow)


def test_preserve_custom_wiring(prepared, monkeypatch):
    store, pid, _ = prepared
    flow = guided._read_flow(store, pid)
    omit = _choice(store, pid)
    apply = _choice(store, pid, short_channel="apply")
    guided._configure_short_channel(flow, apply)
    flow.edge_map()["e-guided-short-glm"].target = "design_matrix"
    for choice in [omit, apply]:
        with pytest.raises(ValueError, match="custom"):
            guided._configure_short_channel(flow, choice)
    monkeypatch.setattr(guided, "get_import_metadata", lambda *a: {"read_only": True})
    with pytest.raises(ValueError, match="editable"):
        guided._apply_guided_task_choice(store, pid, omit)


def test_inspect_available_files_with_selected_threshold(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Own")
    guided.start_guided_task(store, project.id, guided.GuidedTaskStart(mode="own", revision=project.revision))
    flow = guided._read_flow(store, project.id)
    flow.metadata.checklist.clear()
    monkeypatch.setattr(guided, "_read_flow", lambda *_: flow)
    state = guided.get_guided_task(store, project.id)
    assert not state.active and state.next_request is None
    raw = tmp_path / "signal"
    raw.touch()
    events = tmp_path / "events.tsv"
    events.write_text("onset\tduration\ttrial_type\n0\t2\tA\n")
    record = RunContext(run_id="r", data_path=str(raw), events_path=str(events))
    check = Mock(return_value=({"A": 1}, 2))
    monkeypatch.setattr(guided, "inspect_mne_task_inputs", check)
    guided._inspect_record(state, record, tmp_path, flow)
    assert state.raw_event_counts == state.event_counts == {"A": 1} and state.short_channels == 2
    assert state.short_distance_mm == check.call_args.kwargs["threshold"] * 1000
