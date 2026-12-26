"""Bind approval, copied inputs, and task execution to one revision."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fnirs_flow.api.jobs import ExecutionJobManager
from fnirs_flow.application import guided_writes, task_events
from fnirs_flow.application import task_confirmation as tc
from tests.test_guided_task import _RECORD, _choice
from tests.test_guided_task import prepared as prepared


@pytest.fixture
def approved_inputs(prepared, monkeypatch):
    store, pid, events = prepared
    monkeypatch.setattr(tc, "inspect_mne_task_inputs", lambda *a, **kw: ({"task": 1, "control": 1}, 0))
    plan = tc.prepare_guided_task(store, pid, _choice(store, pid))
    req = tc.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="Owner", preview_record_id=_RECORD, formal_record_ids=[_RECORD]
    )
    return store, pid, events, plan, req


def test_formal_job_freezes_exact_event_table(approved_inputs, monkeypatch):
    store, pid, events, plan, req = approved_inputs
    with pytest.raises(ValueError, match="signature"):
        tc.confirm_task(store, pid, req.model_copy(update={"approved_by": "  "}))
    confirmation = tc.confirm_task(store, pid, req)
    manager = ExecutionJobManager(store, recover=False)
    try:
        result = object()

        def runner(*a, confirmed_data_root, confirmation, **kw):
            assert confirmation["plan"]["plan_id"] == plan.plan_id
            original = events.read_bytes()
            events.write_text("changed")
            assert (confirmed_data_root / events.relative_to(events.parents[2])).read_bytes() == original
            return result

        manager.runner = runner
        job = SimpleNamespace(project_id=pid, confirmation_id=confirmation.confirmation_id, attempt_id="attempt")
        with monkeypatch.context() as p:
            p.setattr(tc, "validate_project_execution", lambda *_: False)
            with pytest.raises(tc.TaskConfirmationError, match="compiled"):
                manager._execute_formal(job, lambda: False, lambda _: None)
        assert manager._execute_formal(job, lambda: False, lambda _: None) is result
        with pytest.raises(tc.TaskConfirmationError):
            tc.check_confirmation(store, pid, confirmation.confirmation_id)
    finally:
        manager.shutdown()


def test_unavailable_record_or_project_cannot_be_confirmed(approved_inputs, monkeypatch):
    store, pid, events, plan, _ = approved_inputs
    state = tc.get_guided_task(store, pid)
    with pytest.raises(tc.TaskConfirmationError, match="Bind"):
        tc._read_plan(store, pid, state=state.model_copy(update={"active": False}))
    with monkeypatch.context() as p:
        p.setattr(tc, "guided_record_inputs", lambda *_: (None, events))
        with pytest.raises(tc.TaskConfirmationError, match="Relink"):
            tc.read_task_plan(store, pid)
    with monkeypatch.context() as p:
        p.setattr(tc, "resolve_guided_records", lambda *_: (None, []))
        with pytest.raises(tc.TaskConfirmationError, match="Relink"):
            tc.read_task_plan(store, pid)
    with monkeypatch.context() as p:
        p.setattr(tc, "load_data_manifest", lambda *_: {"subject_session_runs": []})
        with pytest.raises(tc.TaskConfirmationError, match="outside"):
            tc.read_task_plan(store, pid)
    monkeypatch.setattr(tc, "get_guided_task", lambda *_: state)
    monkeypatch.setattr(tc, "_read_plan", lambda *a, **k: (plan, None))
    monkeypatch.setattr(store, "get", lambda _: None)
    with pytest.raises(KeyError):
        tc.read_prepared_task(store, pid, state.revision - 1, state.guided_write_sha256)


def test_validation_failure_rolls_back_choice(prepared, monkeypatch):
    store, pid, _ = prepared
    choice = _choice(store, pid)
    monkeypatch.setattr(tc, "validate_project_flow", lambda *_: SimpleNamespace(is_valid=False, errors=["unsafe"]))
    with pytest.raises(ValueError, match="unsafe"):
        tc.prepare_guided_task(store, pid, choice)
    assert store.get(pid).revision == choice.revision
    assert guided_writes.read_guided_write_sha256({"revision": 1, "request_sha256": "invalid"}, 1) is None


def test_required_metadata_and_copy_guards(tmp_path):
    root = tmp_path / "root"
    raw = root / "nirs" / "signal"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"data")
    table = root / "notes.tsv"
    table.write_bytes(b"meta")
    info = dict(
        files=[dict(path="nirs/signal"), dict(path="other/x")],
        metadata_tables=[dict(uri="external-data://x/notes.tsv")],
    )
    hashes = tc._inputs(root, set(), {raw.parent}, info)
    assert set(hashes) == {"nirs/signal", "notes.tsv"}
    plan = SimpleNamespace(input_files=hashes)
    table.write_text("altered")
    with pytest.raises(tc.TaskConfirmationError, match="changed"):
        tc.copy_confirmed_inputs(plan, root, tmp_path / "frozen")
    raw.unlink()
    with pytest.raises(tc.TaskConfirmationError, match="moved"):
        tc.copy_confirmed_inputs(plan, root, tmp_path / "attempt")
    with pytest.raises(tc.TaskConfirmationError, match="missing"):
        tc._inputs(root, set(), {raw.parent}, info)


def test_confirmed_inputs_cannot_escape_target(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    (root / "part").mkdir()
    source = root / "part" / "signal"
    source.write_bytes(b"new")
    dest = tmp_path / "frozen"
    dest.mkdir()
    (dest / "part").symlink_to(tmp_path)
    prior = tmp_path / "signal"
    prior.write_bytes(b"old")
    plan = SimpleNamespace(input_files={"part/signal": tc.sha256_file(source)})
    with pytest.raises(tc.TaskConfirmationError):
        tc.copy_confirmed_inputs(plan, root, dest)
    assert prior.read_bytes() == b"old"
    with pytest.raises(tc.TaskConfirmationError):
        tc._inputs(root, {root / "part" / ".." / "part" / "signal"}, set(), {})


def test_unreadable_table_not_counted_twice(tmp_path, monkeypatch):
    store = Mock()
    store.get_output_dir.return_value = tmp_path
    store.get_dataset_binding.return_value = tmp_path
    (tmp_path / "events.tsv").write_text("onset\tduration\ttrial_type\n0\t1\ttask\n1\t1\ttask\n")
    runs = [SimpleNamespace(events_path=name, source_file_role="raw_snirf") for name in ["events.tsv", ""]]
    monkeypatch.setattr(
        task_events, "inspect_local_bids_nirs", Mock(return_value=SimpleNamespace(subject_session_runs=runs))
    )
    result = task_events.read_task_event_coverage(store, "p")
    assert (result.recordings, result.unreadable_recordings) == (2, 1)
    assert [(x.name, x.recordings) for x in result.labels] == [("task", 1)]


def test_nested_dependency_is_part_of_approval(approved_inputs, monkeypatch):
    from fnirs_flow.data import native

    store, pid, events, plan, _ = approved_inputs
    side = events.parent / "Conditions" / "signal.evt"
    side.parent.mkdir()
    side.write_text("0 1")
    monkeypatch.setattr(native, "native_files", lambda path: [path, side])
    newer = tc.read_task_plan(store, pid)
    assert newer.plan_id != plan.plan_id
    assert newer.input_files[side.relative_to(events.parents[2]).as_posix()] == tc.sha256_file(side)
