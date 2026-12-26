"""A cancellation or invalid executor receipt must never publish a successful job."""

from concurrent.futures import Future
from contextlib import nullcontext
from threading import Event
from unittest.mock import Mock

import pytest

from fnirs_flow.api import jobs
from fnirs_flow.application.models import ExecuteResult, ExecutionJobRead
from fnirs_flow.application.task_preview import TaskPreviewScope
from fnirs_flow.infrastructure.project_store import ProjectStore


@pytest.fixture
def manager(tmp_path):
    store = ProjectStore(tmp_path / "work")
    pid = store.create("Execution").id
    instance = jobs.ExecutionJobManager(store, recover=False)
    try:
        yield instance, pid
    finally:
        instance.shutdown()


def make(pid, status="queued"):
    return ExecutionJobRead(project_id=pid, attempt_id="job", created_at="now", status=status)


def success(attempt="job"):
    return ExecuteResult(attempt_id=attempt, total_runs=1, successful=1, failed=0)


def scope():
    return TaskPreviewScope(
        record_id="r",
        revision=1,
        input_seal="raw",
        compiled_seal="plan",
        positive="A",
        negative="B",
        short_channel="omit",
    )


def test_compact_receipts_keep_totals_and_detailed_record(manager, tmp_path):
    instance, pid = manager
    item = make(pid, "failed")
    item.error = "x" * 10000
    assert len(instance.describe_receipt(item).error) == 256
    item.error = None
    item.result = ExecuteResult(
        total_runs=1,
        successful=0,
        failed=1,
        runs=[
            dict(run_id="one", status="failed", atom_results=[dict(atom_id="x", status="failed", error="z" * 10000)])
        ],
    )
    brief = instance.describe_receipt(item)
    assert not brief.result.runs[0].failures and item.result.runs[0].atom_results[0].error
    item.result.runs[0].run_id = "y" * 10000
    brief = instance.describe_receipt(item)
    assert not brief.result.runs and brief.result.failed == 1
    instance._remember(item, scope().model_copy(update={"positive": "x" * 10000}))
    brief = instance.describe_receipt(item)
    assert brief.preview is None and len(brief.model_dump_json().encode()) < 8192
    assert jobs._canonicalize_artifact_paths(tmp_path, "results", {"type": "qc"}, archived=False) == {"type": "qc"}


def test_job_storage_and_attempt_identity(manager):
    instance, pid = manager
    with pytest.raises(ValueError, match="identity"):
        instance._parse_job(pid, "other", make(pid).model_dump_json().encode(), preview=False)
    assert instance._refresh_preview((pid, "../unknown")) is None
    item = make(pid)
    item.result = success("other")
    with pytest.raises(ValueError, match="identity"):
        instance._parse_job(pid, "job", item.model_dump_json().encode(), preview=False)
    with pytest.raises(ValueError, match="attempt"):
        instance._complete(make(pid), success("other"), preview=False)


@pytest.mark.parametrize(
    "counts,rows",
    [
        ((0, 0, 0), []),
        ((1, 1, 0), [dict(run_id="r", status="failed")]),
        ((2, 2, 0), [dict(run_id="r", status="completed")] * 2),
        ((1, 2, 0), []),
    ],
)
def test_impossible_success_counters_are_not_published(manager, counts, rows):
    instance, pid = manager
    total, ok, failed = counts
    result = ExecuteResult(attempt_id="job", total_runs=total, successful=ok, failed=failed, runs=rows)
    item = make(pid)
    with pytest.raises(ValueError):
        instance._complete(item, result, preview=False)
    assert item.status != "completed"


def test_queue_cancellation_recovery_and_deduplication(manager, monkeypatch):
    instance, pid = manager
    monkeypatch.setattr(instance, "_submit", Mock())
    with monkeypatch.context() as patch:
        patch.setattr(instance, "_try_own_preview", lambda *_: None)
        with pytest.raises(RuntimeError, match="claim"):
            instance.create(pid, preview_scope=scope())
    first = instance.create(pid, preview_scope=scope(), idempotency_key="first")
    second = instance.create(pid, preview_scope=scope(), idempotency_key="second")
    key = (pid, second.attempt_id)
    assert len(instance.list(pid, preview=True)) == 2
    instance._futures[key] = Future()
    assert instance.cancel(*key, preview=True).status == "cancelled"
    assert instance._futures[key].cancelled()
    instance._release_preview(key)
    instance._recover_preview(key)
    first_key = (pid, first.attempt_id)
    instance._release_preview(first_key)
    instance._cancel_marker(*first_key).touch()
    instance._recover_preview(first_key)
    assert instance.get(*first_key, preview=True).status == "cancelled"
    other = jobs.ExecutionJobManager(instance.store, recover=False)
    try:
        other._jobs.clear()
        assert other.find_submission(pid, "second").attempt_id == second.attempt_id
        assert len(other.list(pid, preview=True)) == 2
    finally:
        other.shutdown()


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_before_preview_publication(manager, monkeypatch, cancel):
    instance, pid = manager
    item = make(pid, "running")
    key = (pid, "job")
    instance._remember(item, scope())
    stop = Event()

    def run(*args, **kw):
        if cancel:
            stop.set()
        return success()

    monkeypatch.setattr(jobs, "execute_task_preview", run)
    instance._run_preview(key, item, scope(), stop)
    assert item.status == ("cancelled" if cancel else "completed")
    assert (item.result is None) == cancel
    assert instance.cancel(*key, preview=True).status == item.status


def test_formal_pending_and_terminal_cancellation(manager, monkeypatch):
    instance, pid = manager
    item = make(pid)
    key = (pid, "job")
    instance._remember(item)
    instance._persist(item)
    assert instance.list(pid)[0].result is None
    stop = Event()
    stop.set()
    result = instance._run_formal(key, item, stop, Mock(), recovering=True)
    assert result.status == "cancelled" and result.recovery_count == 1
    assert instance.cancel(*key).status == "cancelled"
    instance._remember(make(pid))
    count = 0

    def refresh(_):
        nonlocal count
        count += 1
        if count == 2:
            instance._remember(result)

    monkeypatch.setattr(instance, "_refresh_formal_jobs", refresh)
    assert instance.cancel(*key).status == "cancelled" and count == 2


@pytest.mark.parametrize("case", ["publication_cancel", "commit_then_error", "missing", "stale", "success"])
def test_formal_result_and_receipt_publish_together(manager, monkeypatch, case):
    instance, pid = manager
    item = make(pid)
    key = (pid, "job")
    instance._remember(item)
    instance._persist(item)
    stop = instance._cancel_events[key]

    def runner(*a, progress_callback, **kw):
        progress_callback(dict(event="running"))
        if case == "publication_cancel":
            stop.set()
        if case == "stale":
            raise jobs.TaskConfirmationError("changed")
        if case == "missing":
            return None
        return success()

    instance.runner = runner
    monkeypatch.setattr(instance, "_try_lock_publication", Mock(side_effect=[None, nullcontext()]))
    if case == "commit_then_error":
        commit = jobs.ProjectTransaction.commit

        def committed(tx, *a, **kw):
            commit(tx, *a, **kw)
            raise OSError("workspace refresh failed")

        monkeypatch.setattr(jobs.ProjectTransaction, "commit", committed)
    instance._run(key)
    final = instance._committed_formal_job(*key)
    expected = {"stale": "failed", "publication_cancel": "cancelled", "missing": "failed"}.get(case, "completed")
    assert final.status == expected
    assert (final.result is not None) == (expected == "completed")
    if case == "stale":
        assert final.error_code == "TASK_CONFIRMATION_STALE"


def test_shutdown_does_not_close_active_preview(manager):
    instance, pid = manager
    key = (pid, "job")
    lease = Mock()
    instance._remember(make(pid, "running"), scope())
    instance._preview_leases[key] = lease
    instance._futures[key] = Future()
    instance.shutdown(wait=False)
    lease.close.assert_not_called()
    instance._futures[key].set_result(None)
    instance.shutdown()
    lease.close.assert_called_once()


@pytest.mark.parametrize("wrong", [True, 1.0, "1"])
def test_invalid_counts_do_not_become_successes_on_deserialization(wrong):
    from fnirs_flow.execution.models import ExecutionResult

    with pytest.raises(ValueError):
        ExecuteResult(total_runs=1, successful=wrong, failed=0)
    with pytest.raises(ValueError):
        ExecutionResult(total_runs=1, successful_runs=wrong)


def test_stage_failure_prevents_completed_status_and_no_id_cannot_publish_success():
    item = make("p")
    with pytest.raises(ValueError, match="attempt"):
        jobs.ExecutionJobManager._complete(item, success(""), preview=False)
    result = ExecuteResult(
        attempt_id="job",
        total_runs=1,
        successful=1,
        failed=0,
        runs=[dict(run_id="r", status="completed"), dict(run_id="group", status="failed")],
    )
    jobs.ExecutionJobManager._complete(item, result, preview=False)
    assert item.status == "partial"


def test_partial_preview_does_not_publish_formal_snapshot():
    item = make("p", "running")
    result = ExecuteResult(
        attempt_id="job",
        total_runs=2,
        successful=1,
        failed=1,
        snapshot_id="trial",
        commit_id="preview",
        failure_ids=["r2"],
        runs=[dict(run_id="r1", status="completed"), dict(run_id="r2", status="failed")],
    )
    jobs.ExecutionJobManager._complete(item, result, preview=True)
    assert item.status == "failed" and item.completed_at and item.result.failure_ids == ["r2"]
    assert not item.commit_id and not item.snapshot_id
