"""Persistent execution job and attempt API tests."""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.api.jobs import ExecutionJobManager, TaskSubmissionConflict
from fnirs_flow.api.models import ExecuteResult, ExecutionJobRead
from fnirs_flow.api.projects import ProjectStore
from fnirs_flow.execution.service import ExecutionCancelledError


def _result(attempt_id: str) -> ExecuteResult:
    return ExecuteResult(
        attempt_id=attempt_id,
        total_runs=1,
        successful=1,
        failed=0,
    )


def _wait_for(manager: ExecutionJobManager, project_id: str, attempt_id: str, status: str):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = manager.get(project_id, attempt_id)
        if job is not None and job.status == status:
            return job
        time.sleep(0.01)
    raise AssertionError(f"attempt {attempt_id} did not reach {status}")


def test_job_persists_result_and_supports_attempt_query(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("job")

    def runner(store, project_id, *, attempt_id, **kwargs):
        return _result(attempt_id)

    manager = ExecutionJobManager(store, runner=runner, recover=False)
    job = manager.create(project.id)
    assert job.status_url == f"/api/projects/{project.id}/attempts/{job.attempt_id}"
    completed = _wait_for(manager, project.id, job.attempt_id, "completed")

    assert completed.result is not None
    assert completed.result.attempt_id == job.attempt_id
    persisted = json.loads(
        (store.get_output_dir(project.id) / "attempts" / job.attempt_id / "job.json").read_text(encoding="utf-8")
    )
    assert persisted["status"] == "completed"
    manager.shutdown()


def test_status_wait_deadline_and_cancellation_leave_the_job_running(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Wait with a live worker")
    started = threading.Event()
    release = threading.Event()

    def runner(store, project_id, *, attempt_id, **kwargs):
        started.set()
        assert release.wait(timeout=5)
        return _result(attempt_id)

    manager = ExecutionJobManager(store, runner=runner, recover=False)
    observer = ExecutionJobManager(ProjectStore(tmp_path), recover=False)
    try:
        job = manager.create(project.id)
        assert started.wait(timeout=5)

        async def check():
            async def read(seconds):
                return await manager.wait_for_status(project.id, job.attempt_id, seconds=seconds)

            pending = await read(0.01)
            assert pending is not None and pending.status == "running"
            remote = await asyncio.wait_for(observer.wait_for_status(project.id, job.attempt_id, seconds=5), timeout=1)
            assert remote is not None and remote.status in {"queued", "running"}
            waiting = asyncio.create_task(read(5))
            await asyncio.sleep(0.02)
            assert not waiting.done()
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            release.set()
            completed = await read(5)
            assert completed is not None and completed.status == "completed"
            assert completed.attempt_id == job.attempt_id and not completed.cancel_requested

        asyncio.run(check())
    finally:
        release.set()
        manager.shutdown()
        observer.shutdown()


def test_formal_result_and_receipt_are_visible_in_the_same_commit(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    project = store.create("Atomic formal result")
    save = store._bundles.save_from_staging
    committed = []
    publishing = threading.Event()
    finish_publication = threading.Event()
    bundle_observed = threading.Event()

    def save_and_read(project_id, staging, *, reason, keep_previous=True):
        if reason.startswith("execute_"):
            publishing.set()
            assert finish_publication.wait(timeout=5)
        manifest = save(project_id, staging, reason=reason, keep_previous=keep_previous)
        if reason.startswith("execute_"):
            attempt_id = reason.removeprefix("execute_")
            with zipfile.ZipFile(store._bundles.bundle_path(project_id)) as bundle:
                receipt = json.loads(bundle.read(f"outputs/attempts/{attempt_id}/job.json"))
                artifact = bundle.read("outputs/derivatives/result.csv")
            committed.append((receipt, artifact))
            bundle_observed.set()
        return manifest

    def runner(store, project_id, *, attempt_id, **kwargs):
        result = store.get_output_dir(project_id) / "derivatives" / "result.csv"
        result.parent.mkdir()
        result.write_text("channel,beta\n1,2\n", encoding="utf-8")
        artifact = {"artifact_id": "beta", "type": "table", "relative_path": "derivatives/result.csv"}
        return ExecuteResult.model_validate({
            **_result(attempt_id).model_dump(),
            "runs": [{"run_id": "record-01", "status": "completed", "artifacts": [artifact],
                      "atom_results": [{"atom_id": "model", "status": "completed", "artifacts": [artifact]}]}],
        })

    monkeypatch.setattr(store._bundles, "save_from_staging", save_and_read)
    manager = ExecutionJobManager(store, runner=runner, recover=False)
    observer = ExecutionJobManager(ProjectStore(tmp_path), recover=False)
    try:
        job = manager.create(project.id, idempotency_key="atomic-formal")
        assert publishing.wait(timeout=5)
        late_cancel = manager.cancel(project.id, job.attempt_id)
        assert late_cancel is not None and not late_cancel.cancel_requested
        assert late_cancel.status == "running"
        remote_cancel = observer.cancel(project.id, job.attempt_id)
        assert remote_cancel is not None and not remote_cancel.cancel_requested
        assert remote_cancel.attempt_id == job.attempt_id
        finish_publication.set()
        _wait_for(manager, project.id, job.attempt_id, "completed")
        assert bundle_observed.wait(timeout=5)
        [(receipt, artifact)] = committed
        assert receipt["status"] == "completed"
        assert receipt["result"]["attempt_id"] == job.attempt_id
        assert receipt["submission_digest"] == job.submission_digest
        assert "artifacts" not in receipt["result"]["runs"][0]
        assert artifact == b"channel,beta\n1,2\n"
    finally:
        finish_publication.set()
        manager.shutdown()
        observer.shutdown()

    shutil.rmtree(store._bundles.workspace_path(project.id))
    restarted = ExecutionJobManager(ProjectStore(tmp_path), recover=True)
    try:
        restored = restarted.find_submission(project.id, "atomic-formal")
        assert restored is not None and restored.status == "completed"
        assert restored.recovery_count == 0
        assert restored.result is not None and restored.result.attempt_id == job.attempt_id
        (run,) = restored.result.runs
        assert run.artifacts == run.atom_results[0].artifacts
        assert run.artifacts[0].exists
    finally:
        restarted.shutdown()


def test_bundle_capacity_failure_keeps_prior_outputs_and_recovers_failed_receipt(tmp_path, monkeypatch):
    from fnirs_flow.infrastructure import project_bundle

    store = ProjectStore(tmp_path)
    project = store.create("Bounded job")
    monkeypatch.setattr(project_bundle, "MAX_BUNDLE_UNCOMPRESSED_BYTES", 4096)

    def runner(store, project_id, *, attempt_id, **kwargs):
        output = store.get_output_dir(project_id)
        (output / "too-large.json").write_text(json.dumps("x" * 5000), encoding="utf-8")
        return _result(attempt_id)

    manager = ExecutionJobManager(store, runner=runner, recover=False)
    try:
        job = manager.create(project.id, idempotency_key="capacity")
        failed = _wait_for(manager, project.id, job.attempt_id, "failed")
        assert failed.error_code == "PROJECT_BUNDLE_CAPACITY_EXCEEDED"
        assert failed.result is None
        assert not (store.get_output_dir(project.id) / "too-large.json").exists()
    finally:
        manager.shutdown()

    restarted = ExecutionJobManager(ProjectStore(tmp_path), recover=True)
    try:
        receipt = restarted.find_submission(project.id, "capacity")
        assert receipt is not None and receipt.status == "failed" and receipt.recovery_count == 0
        assert receipt.error_code == failed.error_code
    finally:
        restarted.shutdown()


def test_idempotent_submission_survives_concurrency_and_reload(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("recover accepted submission")
    calls = []

    def runner(store, project_id, *, attempt_id, **kwargs):
        calls.append(attempt_id)
        return _result(attempt_id)

    manager = ExecutionJobManager(store, runner=runner, recover=False)
    args = {"idempotency_key": "formal-request", "submission_scope": "formal:one-preview"}
    try:
        with ThreadPoolExecutor(max_workers=2) as callers:
            jobs = list(callers.map(lambda _: manager.create(project.id, **args), range(2)))
        run_id = jobs[0].attempt_id
        assert jobs[1].attempt_id == run_id
        _wait_for(manager, project.id, run_id, "completed")
        assert calls == [run_id]
        with pytest.raises(TaskSubmissionConflict):
            manager.create(project.id, **{**args, "submission_scope": "formal:another-preview"})
    finally:
        manager.shutdown()

    loaded = ExecutionJobManager(ProjectStore(tmp_path), runner=runner, recover=False)
    try:
        assert loaded.find_submission(project.id, args["idempotency_key"]).attempt_id == run_id
        assert loaded.create(project.id, **args).attempt_id == run_id
        assert calls == [run_id]
    finally:
        loaded.shutdown()


def test_attempt_queries_rewrite_staging_artifact_paths(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("artifact paths")
    attempt_id = "attempt-paths"
    artifact_file = store.get_output_dir(project.id) / "derivatives" / "qc" / "summary.json"
    artifact_file.parent.mkdir(parents=True)
    artifact_file.write_text("{}", encoding="utf-8")
    stale_path = tmp_path / ".staging" / "tx" / project.id / "outputs" / "derivatives" / "qc" / "summary.json"
    artifact = {
        "artifact_id": "qc-summary",
        "type": "QC",
        "uri": "project://outputs/derivatives/qc/summary.json",
        "path": "project://outputs/derivatives/qc/summary.json",
        "resolved_path": str(stale_path),
        "relative_path": "derivatives/qc/summary.json",
        "checksum": "",
        "exists": True,
        "atom_id": "qc_metrics",
        "step_id": "qc_metrics",
    }
    job = ExecutionJobRead(
        attempt_id=attempt_id,
        project_id=project.id,
        status="completed",
        created_at="2026-01-01T00:00:00+00:00",
        result=ExecuteResult(
            attempt_id=attempt_id,
            total_runs=1,
            successful=1,
            failed=0,
            runs=[
                {
                    "run_id": "sub-01",
                    "status": "completed",
                    "artifacts": [artifact],
                    "atom_results": [
                        {
                            "atom_id": "qc_metrics",
                            "status": "completed",
                            "artifacts": [artifact],
                        }
                    ],
                }
            ],
        ),
    )
    manager = ExecutionJobManager(store, recover=False)
    manager._jobs[(project.id, attempt_id)] = job

    listed = manager.list(project.id)[0]
    resolved = listed.result.runs[0].artifacts[0].resolved_path
    atom_resolved = listed.result.runs[0].atom_results[0].artifacts[0].resolved_path

    assert resolved == str(artifact_file.resolve())
    assert atom_resolved == str(artifact_file.resolve())
    assert ".staging" not in resolved
    manager.shutdown()


def test_running_job_can_be_cancelled(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("cancel")
    started = threading.Event()

    def runner(store, project_id, *, attempt_id, cancel_check, **kwargs):
        started.set()
        while not cancel_check():
            time.sleep(0.005)
        raise ExecutionCancelledError("cancelled")

    manager = ExecutionJobManager(store, runner=runner, recover=False)
    job = manager.create(project.id)
    assert started.wait(timeout=2)
    cancelling = manager.cancel(project.id, job.attempt_id)
    assert cancelling is not None
    assert cancelling.status in {"cancelling", "cancelled"}
    cancelled = _wait_for(manager, project.id, job.attempt_id, "cancelled")
    assert cancelled.cancel_requested
    manager.shutdown()


def test_project_execution_cancellation_is_not_logged_as_failure(monkeypatch, tmp_path):
    from fnirs_flow.application import execution_use_cases
    from fnirs_flow.execution.service import ExecutionService

    store = ProjectStore(tmp_path)
    project = store.create("cancel logging")
    monkeypatch.setattr(execution_use_cases, "validate_project_execution", lambda *_args: True)
    monkeypatch.setattr(execution_use_cases, "create_snapshot", lambda *_args: None)
    info_messages = []
    error_messages = []
    monkeypatch.setattr(
        execution_use_cases.logger,
        "info",
        lambda *args, **_kwargs: info_messages.append(args),
    )
    monkeypatch.setattr(
        execution_use_cases.logger,
        "exception",
        lambda *args, **_kwargs: error_messages.append(args),
    )

    def cancel(_service, _request):
        raise ExecutionCancelledError("cancelled")

    monkeypatch.setattr(ExecutionService, "execute", cancel)
    with pytest.raises(ExecutionCancelledError):
        execution_use_cases.execute_project_runs(store, project.id, attempt_id="attempt-cancel")

    assert store._projects[project.id]["state"]["last_execution_status"] == "cancelled"
    assert any("cancelled" in args[0].lower() for args in info_messages)
    assert error_messages == []


def test_restart_recovers_incomplete_attempt(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("recover")
    attempt_id = "attempt-restart"
    job_dir = store.get_output_dir(project.id) / "attempts" / attempt_id
    job_dir.mkdir(parents=True)
    (job_dir / "job.json").write_text(
        json.dumps(
            {
                "attempt_id": attempt_id,
                "project_id": project.id,
                "status": "running",
                "created_at": "2026-01-01T00:00:00+00:00",
                "started_at": "2026-01-01T00:01:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    def runner(store, project_id, *, attempt_id, **kwargs):
        return _result(attempt_id)

    manager = ExecutionJobManager(store, runner=runner)
    recovered = _wait_for(manager, project.id, attempt_id, "completed")
    assert recovered.recovery_count == 1
    assert recovered.result is not None
    manager.shutdown()


@pytest.mark.parametrize("fails", [False, True])
def test_second_manager_observes_the_running_attempt_without_replaying_it(tmp_path, monkeypatch, fails):
    first_store = ProjectStore(tmp_path)
    project = first_store.create("Shared execution store")
    started = threading.Event()
    release = threading.Event()
    second_read = threading.Event()
    calls = []

    def runner(store, project_id, *, attempt_id, **kwargs):
        calls.append(attempt_id)
        started.set()
        assert release.wait(5)
        if fails:
            raise ValueError("Deterministic execution failure")
        return _result(attempt_id)

    first = ExecutionJobManager(first_store, runner=runner, recover=False)
    second = None
    try:
        submitted = first.create(project.id, idempotency_key="same-accepted-run")
        assert started.wait(5)
        second_store = ProjectStore(tmp_path)
        read_jobs = ExecutionJobManager._read_project_jobs

        def observe_read(manager, project_id):
            jobs = read_jobs(manager, project_id)
            if manager.store is second_store:
                second_read.set()
            return jobs

        monkeypatch.setattr(ExecutionJobManager, "_read_project_jobs", observe_read)
        with ThreadPoolExecutor(max_workers=1) as opener:
            opening = opener.submit(ExecutionJobManager, second_store, runner=runner)
            try:
                assert second_read.wait(5)
            finally:
                release.set()
            second = opening.result(timeout=10)
        status = "failed" if fails else "completed"
        _wait_for(first, project.id, submitted.attempt_id, status)
        observed = _wait_for(second, project.id, submitted.attempt_id, status)
        assert observed.recovery_count == 0
        assert calls == [submitted.attempt_id]
        assert second.find_submission(project.id, "same-accepted-run").attempt_id == submitted.attempt_id
    finally:
        release.set()
        first.shutdown()
        if second:
            second.shutdown()


def test_two_managers_cannot_accept_the_same_formal_submission_twice(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Shared submissions")
    calls = []

    def runner(store, project_id, *, attempt_id, **kwargs):
        calls.append(attempt_id)
        return _result(attempt_id)

    first = ExecutionJobManager(store, runner=runner, recover=False)
    second = ExecutionJobManager(ProjectStore(tmp_path), runner=runner, recover=False)
    try:
        with ThreadPoolExecutor(max_workers=2) as callers:
            jobs = list(callers.map(
                lambda manager: manager.create(project.id, idempotency_key="once"), (first, second),
            ))
        assert jobs[0].attempt_id == jobs[1].attempt_id
        _wait_for(first, project.id, jobs[0].attempt_id, "completed")
        _wait_for(second, project.id, jobs[0].attempt_id, "completed")
        assert calls == [jobs[0].attempt_id]
    finally:
        first.shutdown()
        second.shutdown()


def test_cancellation_from_another_manager_reaches_the_running_attempt(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Shared cancellation")
    started = threading.Event()
    calls = []

    def runner(store, project_id, *, attempt_id, cancel_check, **kwargs):
        calls.append(attempt_id)
        started.set()
        deadline = time.monotonic() + 5
        while not cancel_check() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert cancel_check()
        raise ExecutionCancelledError("cancelled")

    first = ExecutionJobManager(store, runner=runner, recover=False)
    second = ExecutionJobManager(ProjectStore(tmp_path), runner=runner, recover=False)
    try:
        job = first.create(project.id)
        assert started.wait(5)
        cancellation = second.cancel(project.id, job.attempt_id)
        assert cancellation is not None and cancellation.cancel_requested
        _wait_for(first, project.id, job.attempt_id, "cancelled")
        _wait_for(second, project.id, job.attempt_id, "cancelled")
        assert calls == [job.attempt_id]
    finally:
        first.shutdown()
        second.shutdown()


def test_execute_api_returns_202_and_exposes_attempt(monkeypatch, tmp_path):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.infrastructure import project_bundle

    store = ProjectStore(tmp_path)
    project = store.create("api job")

    def runner(store, project_id, *, attempt_id, **kwargs):
        return _result(attempt_id)

    manager = ExecutionJobManager(store, runner=runner, recover=False)
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", manager)
    monkeypatch.setattr(api_module, "validate_project_execution", lambda store, project_id: True)

    client = TestClient(app)
    accepted = client.post(f"/api/projects/{project.id}/execute")
    assert accepted.status_code == 202
    attempt_id = accepted.json()["attempt_id"]
    _wait_for(manager, project.id, attempt_id, "completed")

    queried = client.get(f"/api/projects/{project.id}/attempts/{attempt_id}")
    assert queried.status_code == 200
    assert queried.json()["status"] == "completed"
    listed = client.get(f"/api/projects/{project.id}/attempts")
    assert [item["attempt_id"] for item in listed.json()] == [attempt_id]
    with zipfile.ZipFile(store._bundles.bundle_path(project.id)) as bundle:
        monkeypatch.setattr(project_bundle, "MAX_BUNDLE_FILES", len(bundle.namelist()))
    denied = client.post(f"/api/projects/{project.id}/execute")
    assert denied.status_code == 507
    assert denied.json()["detail"]["code"] == "PROJECT_BUNDLE_CAPACITY_EXCEEDED"
    assert [job.attempt_id for job in manager.list(project.id)] == [attempt_id]
    manager.shutdown()


@pytest.mark.parametrize(("scope", "status", "large_diagnostic"), [
    ("preview", "queued", False), ("preview", "completed", False), ("formal", "running", False),
    ("formal", "completed", False), ("formal", "partial", False), ("formal", "partial", True),
    ("formal", "failed", False), ("formal", "cancelling", False), ("formal", "cancelled", False),
])
def test_guided_receipt_preserves_identity_and_terminal_diagnostics(
    monkeypatch, tmp_path, scope, status, large_diagnostic,
):
    from hashlib import sha256

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.task_preview import TaskPreviewScope

    store = ProjectStore(tmp_path)
    project = store.create("receipts")
    other_project = store.create("other")
    prefix = f"/api/projects/{project.id}"
    is_preview = scope == "preview"
    bucket = "previews" if is_preview else "attempts"
    status_url = f"{prefix}/guided-task/{bucket}/attempt-01"
    project_key = (project.id, "attempt-01")
    result = None
    if status in {"completed", "partial"}:
        rows = [{
            "run_id": "record-01", "status": "completed",
            "atom_results": [{
                "atom_id": "guided_short_channel", "status": "completed", "output_handles": {"data": "x" * 8000},
            }],
        }]
        if status == "partial":
            rows.append({
                "run_id": "record-02", "status": "failed", "atom_results": [{
                    "atom_id": "first_level_glm", "status": "failed", "error": "Design matrix is rank deficient",
                    "warnings": ["A condition has no events" * (1000 if large_diagnostic else 1)],
                }],
            })
        result = ExecuteResult.model_validate({
            "total_runs": len(rows), "successful": 1, "failed": len(rows) - 1, "runs": rows,
            "failure_ids": ["record-02"] if status == "partial" else [],
        })
    job = ExecutionJobRead(
        attempt_id=project_key[1], project_id=project.id, confirmation_id="approved", snapshot_id="snap-01",
        submission_digest=sha256(b"original").hexdigest(), submission_scope=f"{scope}:source",
        status=status, status_url=status_url, created_at="start", completed_at="end",
        error="Inputs changed" if status == "failed" else None,
        error_code="TASK_CONFIRMATION_STALE" if status == "failed" else None,
        cancel_requested=status == "cancelled", result=result,
    )
    manager = ExecutionJobManager(store, recover=False)
    manager._jobs[project_key] = job
    if is_preview:
        manager._previews[project_key] = TaskPreviewScope(
            record_id="record-01", revision=1, input_seal="data", compiled_seal="plan",
            positive="Tapping/Left", negative="Control", short_channel="apply",
        )
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", manager)
    client = TestClient(app)
    try:
        compact = client.get(status_url, params={"view": "receipt"})
        assert compact.status_code == 200
        view = compact.json()
        assert len(compact.content) < 4096
        assert view["view"] == "receipt" and view["status"] == status
        assert view["status_url"] == status_url
        for key in ("attempt_id", "project_id", "confirmation_id", "snapshot_id", "submission_digest",
                    "submission_scope", "error", "error_code", "cancel_requested"):
            assert view[key] == getattr(job, key)
        lookup = client.get(f"{prefix}/guided-task/submission",
                            params={"idempotency_key": "original", "view": "receipt"})
        assert lookup.status_code == 200 and lookup.json() == view
        cross = client.get(f"/api/projects/{other_project.id}/guided-task/submission",
                           params={"idempotency_key": "original", "view": "receipt"})
        assert cross.status_code == 404
        assert cross.json()["detail"]["code"] == "TASK_SUBMISSION_NOT_FOUND"
        assert client.get(status_url, params={"view": "unknown"}).status_code == 422

        if job.status in {"queued", "running", "cancelling"}:
            assert view["next_request"] == {
                "action": "read_preview" if is_preview else "read_formal",
                "method": "GET", "path": status_url,
                "arguments": {"attempt_id": job.attempt_id, "view": "receipt"},
            }
        elif is_preview:
            assert view["preview"]["short_channel"] == "apply"
            assert view["next_request"]["action"] == "start_formal"
            assert view["next_request"]["body"]["preview_id"] == job.attempt_id
        elif status == "completed":
            assert view["next_request"]["body"] == {"run_id": job.attempt_id}
            assert view["next_request"]["path"] == f"{prefix}/guided-task/export-package"
        else:
            assert view["next_request"] is None
        if status in {"queued", "running", "cancelling"}:
            assert view["details_request"] is None
        else:
            assert view["details_request"] == {
                "action": "read_preview" if is_preview else "read_formal",
                "method": "GET", "path": status_url,
                "arguments": {"attempt_id": job.attempt_id, "view": "full"},
            }
            foreign_path = view["details_request"]["path"].replace(prefix, f"/api/projects/{other_project.id}")
            assert client.get(foreign_path, params={"view": "full"}).status_code == 404
        details = client.get(view["status_url"])
        assert details.status_code == 200 and "view" not in details.json()
        full = details.json()
        assert full["next_request"] == view["next_request"]
        assert full["details_request"] == view["details_request"]
        assert details.content.index(b'"next_request"') < details.content.index(b'"result"')
        assert compact.content.index(b'"details_request"') < compact.content.index(b'"result"')
        full_lookup = client.get(f"{prefix}/guided-task/submission", params={"idempotency_key": "original"})
        assert full_lookup.status_code == 200
        assert full_lookup.json()["next_request"] == view["next_request"]
        assert full_lookup.json()["details_request"] == view["details_request"]
        assert not ({"next_request", "details_request"} & job.model_dump().keys())
        if result:
            rows = view["result"]["runs"]
            assert rows[0]["short_channel_status"] == "completed"
            assert "atom_results" not in rows[0]
            assert len(full["result"]["runs"][0]["atom_results"][0]["output_handles"]["data"]) == 8000
        if status == "partial":
            assert view["result"]["successful"] == 1 and view["result"]["failed"] == 1
            assert view["result"]["failure_ids"] == ["record-02"]
            if large_diagnostic:
                assert view["result"]["runs"][1]["failures"] == []
                warning, = full["result"]["runs"][1]["atom_results"][0]["warnings"]
                assert len(warning) > 8192
            else:
                assert view["result"]["runs"][1]["failures"] == [{
                    "atom_id": "first_level_glm", "status": "failed", "error": "Design matrix is rank deficient",
                    "warnings": ["A condition has no events"],
                }]
        if status in {"failed", "cancelled"}:
            assert view["result"] is None
    finally:
        manager.shutdown()
