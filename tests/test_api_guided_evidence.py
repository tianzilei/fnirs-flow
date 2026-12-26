"""Preview files and history must agree with approved submissions."""

import asyncio
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from fnirs_flow.api.routers import guided_task as routes
from fnirs_flow.application import guided_task as guided
from fnirs_flow.application.models import ExecuteResult, ExecutionJobRead
from tests.test_guided_task import _choice
from tests.test_guided_task import prepared as prepared


def rejected(code, fn, *args):
    with pytest.raises(HTTPException) as exc:
        asyncio.run(fn(*args))
    assert exc.value.status_code == code
    return exc.value.detail


@pytest.fixture
def jobs(monkeypatch):
    monkeypatch.setattr(routes, "_guided_store", lambda pid: Mock())
    manager = Mock()
    monkeypatch.setattr(routes, "current_job_manager", lambda: manager)
    return manager


def test_stale_writes_and_conflicting_parameters(monkeypatch, jobs):
    monkeypatch.setenv("FNIRS_GUIDED_TASK", "0")
    with pytest.raises(HTTPException) as error:
        routes._require_guided_enabled()
    assert error.value.status_code == 404
    assert routes._confirmation_error(routes.ProjectBundleCapacityError("full")).status_code == 507
    monkeypatch.setattr(
        routes, "get_guided_task", lambda *a: SimpleNamespace(revision=3, active=False, next_request=None)
    )
    with pytest.raises(routes.ProjectRevisionConflictError):
        asyncio.run(routes._read_committed_setup(None, "p", 1))
    rejected(422, routes.guided_task_status, "p", "r", ["r"])
    assert rejected(409, routes.guided_bind, "p", None)["code"] == "TASK_NOT_STARTED"
    for label in ["task", "task" * 2000]:
        monkeypatch.setattr(routes, "prepare_guided_task", Mock(side_effect=guided.GuidedTaskConditionError([label])))
        detail = rejected(422, routes.guided_prepare, "p", SimpleNamespace(record_id="r"))
        assert ("allowed_conditions" in detail) == (label == "task")


def test_preview_must_match_approved_record_and_previous_request(monkeypatch, jobs):
    monkeypatch.setattr(routes, "_guided_store_and_revision", lambda pid: (None, 1))
    req = routes.TaskPreviewRequest(record_id="r", idempotency_key="same", confirmation_id="approval")
    jobs.find_submission.return_value = SimpleNamespace(confirmation_id="other")
    rejected(409, routes.guided_preview_start, "p", req)
    jobs.find_submission.return_value = None
    monkeypatch.setattr(
        routes, "check_confirmation", lambda *a: (None, SimpleNamespace(preview_record_id="other"), None)
    )
    rejected(409, routes.guided_preview_start, "p", req)
    jobs.create.assert_not_called()


def test_in_flight_removal(jobs):
    jobs.get.return_value = None
    rejected(404, routes.guided_preview_cancel, "p", "x")
    job = SimpleNamespace(confirmation_id="approval", submission_scope="preview:r")
    jobs.get.return_value = job
    jobs.cancel.return_value = None
    rejected(404, routes.guided_preview_cancel, "p", "x")
    job.submission_scope = "formal:attempt-01"
    jobs.wait_for_status = AsyncMock(return_value=None)
    rejected(404, routes.guided_formal_status_read, "p", "x", "full", 0)


def test_verified_artifact_is_not_replaceable_by_name(jobs, tmp_path):
    jobs.preview_output_dir.return_value = tmp_path

    def resolve(path):
        return routes._completed_preview_artifact("p", "attempt", path)

    jobs.get.return_value = None
    with pytest.raises(HTTPException):
        resolve("data")
    file = tmp_path / "data"
    file.write_bytes(b"approved")
    item = SimpleNamespace(relative_path="data", checksum=sha256(b"approved").hexdigest())
    run = SimpleNamespace(run_id="r", artifacts=[item])
    jobs.get.return_value = SimpleNamespace(
        confirmation_id="approval", submission_scope="preview:r", status="completed", result=SimpleNamespace(runs=[run])
    )
    assert resolve("data") == file
    with pytest.raises(HTTPException):
        resolve("other")
    file.unlink()
    with pytest.raises(HTTPException):
        resolve("data")
    file.write_bytes(b"changed")
    with pytest.raises(HTTPException) as changed:
        resolve("data")
    assert changed.value.status_code == 409


def test_history_counts_short_channels_only_for_consistent_batches(prepared, monkeypatch):
    store, pid, _ = prepared

    def inspect(state, *args):
        state.event_counts = {"task": 1, "control": 1}
        state.short_channels = 2

    monkeypatch.setattr(guided, "_inspect_record", inspect)
    guided.configure_guided_task(store, pid, _choice(store, pid, short_channel="apply"))
    snapshot = store.create_snapshot(pid)
    result = ExecuteResult(
        total_runs=1,
        successful=1,
        failed=0,
        runs=[
            dict(
                run_id="r",
                status="completed",
                atom_results=[dict(atom_id=guided.GUIDED_SHORT_CHANNEL_ID, status="completed")],
            )
        ],
    )
    job = ExecutionJobRead(
        attempt_id="job",
        project_id=pid,
        confirmation_id="approved",
        submission_scope="formal:attempt-01",
        snapshot_id=snapshot.snapshot_id,
        status="completed",
        created_at="now",
        result=result,
    )
    jobs = Mock()
    jobs.list.side_effect = lambda *a, **kw: [] if kw.get("preview") else [job]
    jobs.formal_export_request.return_value = None

    def summary():
        return routes._guided_history(store, jobs, pid, None).attempts[0]

    assert summary().short_channel_completed == 1
    job.result.successful = 2
    assert summary().completed_record_ids is None
    job.result.runs *= 2
    assert summary().short_channel_completed is None
