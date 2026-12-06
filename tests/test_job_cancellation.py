"""Shutdown and post-commit cancellation regressions for execution jobs."""

from __future__ import annotations

import threading
import time

import fnirs_flow.api.jobs as jobs_module
from fnirs_flow.api.jobs import ExecutionJobManager
from fnirs_flow.api.models import ExecuteResult
from fnirs_flow.api.projects import ProjectStore


def _wait_for_terminal(manager: ExecutionJobManager, project_id: str, attempt_id: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = manager.get(project_id, attempt_id)
        if job is not None and job.status in {"completed", "failed", "cancelled"}:
            return job
        time.sleep(0.02)
    raise AssertionError("job did not reach a terminal state")


def test_shutdown_cancels_in_flight_jobs(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Jobs")
    started = threading.Event()
    release = threading.Event()

    def runner(_store, _project_id, **_kwargs):
        started.set()
        release.wait(5)
        return ExecuteResult(total_runs=0, successful=0, failed=0)

    manager = ExecutionJobManager(store, runner=runner, max_workers=1, recover=False)
    job = manager.create(project.id)
    assert started.wait(5)

    manager.shutdown(wait=False)
    release.set()

    finished = _wait_for_terminal(manager, project.id, job.attempt_id)
    assert finished.status == "cancelled"
    assert finished.cancel_requested is True


def test_cancel_requested_after_commit_keeps_completed_status(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    project = store.create("Jobs")
    manager: ExecutionJobManager
    seen: dict[str, str] = {}

    def runner(_store, _project_id, **kwargs):
        seen["attempt_id"] = kwargs["attempt_id"]
        return ExecuteResult(total_runs=0, successful=0, failed=0)

    original = jobs_module._canonicalize_execute_result

    def late_cancel(_store, project_id, result):
        # Only the post-commit result is non-None; poll calls pass None.
        attempt_id = seen.get("attempt_id")
        if result is not None and attempt_id:
            with manager._lock:
                manager._cancel_events[(project_id, attempt_id)].set()
                pending = manager._jobs.get((project_id, attempt_id))
                if pending is not None:
                    pending.cancel_requested = True
        return original(_store, project_id, result)

    monkeypatch.setattr(jobs_module, "_canonicalize_execute_result", late_cancel)
    manager = ExecutionJobManager(store, runner=runner, max_workers=1, recover=False)
    job = manager.create(project.id)

    finished = _wait_for_terminal(manager, project.id, job.attempt_id)
    assert finished.status == "completed"
    assert finished.cancel_requested is True
