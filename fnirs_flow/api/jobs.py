"""Persistent background execution jobs for API attempts."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO
from urllib.parse import urlencode

from fnirs_flow.api.models import ExecuteResult, ExecutionJobRead
from fnirs_flow.application.errors import ProjectLockTimeoutError
from fnirs_flow.application.execution_receipts import compact_run_receipt, load_run_receipt, summarize_execution_result
from fnirs_flow.application.execution_use_cases import execute_project_runs
from fnirs_flow.application.guided_contract import guided_formal_path, has_guided_formal_scope
from fnirs_flow.application.models import (
    ExecutionJobDetail,
    ExecutionJobReceipt,
    ExecutionJobView,
    ExecutionPreviewReceipt,
)
from fnirs_flow.application.run_exports import preserve_legacy_run_results, run_archive_status, run_export_request
from fnirs_flow.application.task_confirmation import TaskConfirmationError, check_confirmation, copy_confirmed_inputs
from fnirs_flow.application.task_preview import TaskPreviewRead, TaskPreviewScope, execute_task_preview
from fnirs_flow.execution.service import ExecutionCancelledError
from fnirs_flow.infrastructure.concurrency import try_open_file_lock
from fnirs_flow.infrastructure.portability import portable_json_value
from fnirs_flow.infrastructure.project_bundle import ProjectBundleCapacityError, ProjectBundleError
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.transaction import ProjectTransaction
from fnirs_flow.infrastructure.uri import create_project_uri

logger = logging.getLogger(__name__)

JobRunner = Callable[..., ExecuteResult | None]
ProgressCallback = Callable[[str, dict], None]
_RECOVERABLE_STATES = {"queued", "running"}
_TERMINAL_STATES = {"completed", "partial", "failed", "cancelled"}
STATUS_WAIT_MAX_SECONDS = 5
_STATUS_RECEIPT_BYTES = 8192


class TaskSubmissionConflict(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _status_url(job: ExecutionJobRead, *, preview: bool) -> str:
    if preview:
        return f"/api/projects/{job.project_id}/guided-task/previews/{job.attempt_id}"
    if has_guided_formal_scope(job.confirmation_id, job.submission_scope):
        return guided_formal_path(job.project_id, job.attempt_id)
    return f"/api/projects/{job.project_id}/attempts/{job.attempt_id}"


def status_read_request(job: ExecutionJobRead, *, preview: bool, view: ExecutionJobView = "receipt") -> dict:
    return {
        "action": "read_preview" if preview else "read_formal",
        "method": "GET", "path": job.status_url,
        "arguments": {"attempt_id": job.attempt_id, "view": view},
    }


def _bound_status_receipt(receipt: ExecutionJobReceipt) -> ExecutionJobReceipt:
    def fits() -> bool:
        return len(receipt.model_dump_json().encode()) < _STATUS_RECEIPT_BYTES

    if fits():
        return receipt
    if receipt.error:
        receipt.error = receipt.error[:256]
    result = receipt.result
    if result is not None and not fits():
        for run in result.runs:
            run.failures = []
        if not fits():
            result.runs = []
            result.failure_ids = []
    if not fits():
        receipt.preview = None
    return receipt


def _canonicalize_artifact_paths(outdir: Path, prefix: str, artifact: dict, *, archived: bool) -> dict:
    """Rewrite transaction-local resolved paths to committed workspace paths."""
    relative_path = str(artifact.get("relative_path", ""))
    if not relative_path:
        return artifact
    try:
        uri = str(create_project_uri(f"{prefix}/{relative_path}"))
    except ValueError:
        return artifact
    resolved_path = (outdir / relative_path).resolve() if not archived else None
    return {
        **artifact,
        "uri": uri,
        "path": uri,
        "resolved_path": str(resolved_path) if resolved_path is not None else "",
        "exists": resolved_path is not None and resolved_path.is_file(),
    }


def _canonicalize_execute_result(
    store: ProjectStore,
    project_id: str,
    result: ExecuteResult,
) -> ExecuteResult:
    store.ensure_project_loaded(project_id)
    outdir = store.get_output_dir(project_id).resolve()
    archived = outdir / "attempts" / result.attempt_id / "results"
    external, reference = run_archive_status(outdir, project_id, result.attempt_id)
    prefix = "outputs"
    if external or (archived / "run_archive.json").is_file():
        outdir = archived
        prefix = f"outputs/attempts/{result.attempt_id}/results"
    payload = result.model_dump(mode="json")
    payload["run_archive_sha256"] = reference.digest if reference else None
    payload["archived_by"] = reference.archived_by if reference else None
    payload["archived_at"] = reference.archived_at if reference else None
    for run in payload.get("runs", []):
        for artifact in run.get("artifacts", []):
            artifact.update(_canonicalize_artifact_paths(outdir, prefix, artifact, archived=external))
        for atom in run.get("atom_results", []):
            for artifact in atom.get("artifacts", []):
                artifact.update(_canonicalize_artifact_paths(outdir, prefix, artifact, archived=external))
    return ExecuteResult.model_validate(payload)


class ExecutionJobManager:
    """Runs attempts in worker threads and persists every state transition."""

    def __init__(
        self,
        store: ProjectStore,
        *,
        runner: JobRunner = execute_project_runs,
        progress_callback: ProgressCallback | None = None,
        max_workers: int = 2,
        recover: bool = True,
    ) -> None:
        self.store = store
        self.runner = runner
        self.progress_callback = progress_callback
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="fnirs-execution")
        self._jobs: dict[tuple[str, str], ExecutionJobRead] = {}
        self._previews: dict[tuple[str, str], TaskPreviewScope] = {}
        self._preview_leases: dict[tuple[str, str], BinaryIO] = {}
        self._cancel_events: dict[tuple[str, str], threading.Event] = {}
        self._futures: dict[tuple[str, str], Future[None]] = {}
        self._observed_revisions: dict[str, int] = {}
        self._lock = threading.RLock()
        self._load_persisted(recover=recover)

    def _job_dir(self, project_id: str, attempt_id: str) -> Path:
        return self.store.get_output_dir(project_id) / "attempts" / attempt_id

    def _preview_root(self, project_id: str) -> Path:
        return self.store.runtime_dir(".task_previews", project_id)

    def preview_output_dir(self, project_id: str, attempt_id: str) -> Path:
        return self._preview_root(project_id) / attempt_id / "results"

    def _cancel_marker(self, project_id: str, attempt_id: str) -> Path:
        return self.store.runtime_dir(".execution_control", project_id, f"{attempt_id}.cancel")

    def _try_own_preview(self, key: tuple[str, str]) -> BinaryIO | None:
        return try_open_file_lock(self._cancel_marker(*key).with_suffix(".preview.lock"))

    def _try_lock_publication(self, key: tuple[str, str]) -> BinaryIO | None:
        return try_open_file_lock(self._cancel_marker(*key).with_suffix(".publish.lock"))

    def _release_preview(self, key: tuple[str, str]) -> None:
        lease = self._preview_leases.pop(key, None)
        if lease is not None:
            lease.close()

    def _clear_cancel_marker(self, key: tuple[str, str]) -> None:
        try:
            self._cancel_marker(*key).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not clean up cancellation request for %s", key[1])

    def _persist(self, job: ExecutionJobRead) -> None:
        scope = self._previews.get((job.project_id, job.attempt_id))
        if scope is None and job.status in {"queued", *_TERMINAL_STATES}:
            # Serialize durable job updates with Flow edits and other runs.
            # Transient states need only be written to the workspace.
            with ProjectTransaction(self.store, job.project_id, reason=f"execution_job_{job.status}") as tx:
                self._write_job(job, scope)
                tx.commit()
        else:
            self._write_job(job, scope)

    def _write_job(self, job: ExecutionJobRead, scope: TaskPreviewScope | None) -> None:
        directory = (
            self.preview_output_dir(job.project_id, job.attempt_id).parent if scope
            else self._job_dir(job.project_id, job.attempt_id)
        )
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "job.json"
        temporary = path.with_suffix(".json.tmp")
        persisted = portable_json_value(job.model_dump(mode="json"))
        if scope:
            persisted["preview_scope"] = scope.model_dump(mode="json")
        else:
            compact_run_receipt(persisted)
        temporary.write_text(json.dumps(persisted, indent=2), encoding="utf-8")
        temporary.replace(path)

    def _read_project_jobs(self, project_id: str) -> list[tuple[ExecutionJobRead, TaskPreviewScope | None]]:
        formal: dict[str, ExecutionJobRead] = {}
        try:
            committed = self.store.read_committed_execution_jobs(project_id)
        except ProjectBundleError as exc:
            logger.warning("Could not read committed execution jobs for %s: %s", project_id, exc)
        else:
            for attempt_id, data in committed.items():
                try:
                    job, _ = self._parse_job(project_id, attempt_id, data, preview=False)
                except ValueError as exc:
                    logger.warning("Skipping invalid committed execution job %s: %s", attempt_id, exc)
                else:
                    formal[attempt_id] = job

            for path in (self.store.get_committed_output_dir(project_id) / "attempts").glob("*/job.json"):
                attempt_id = path.parent.name
                saved = formal.get(attempt_id)
                # Legacy workspace records may fill an absence, never replace an invalid commit.
                if attempt_id in committed and (saved is None or saved.status in _TERMINAL_STATES):
                    continue
                try:
                    job, _ = self._parse_job(project_id, attempt_id, path.read_bytes(), preview=False)
                except (OSError, ValueError) as exc:
                    logger.warning("Skipping invalid workspace execution job %s: %s", path, exc)
                else:
                    # Older installations could persist jobs only in the
                    # workspace. A transient cancellation also survives there.
                    same_submission = saved is not None and job.submission_digest == saved.submission_digest
                    if saved is None or (same_submission and (job.cancel_requested or job.status in _TERMINAL_STATES)):
                        formal[attempt_id] = job

        restored: list[tuple[ExecutionJobRead, TaskPreviewScope | None]] = [(job, None) for job in formal.values()]
        restored.extend(self._read_preview_jobs(project_id))
        return restored

    def _read_preview_jobs(self, project_id: str) -> list[tuple[ExecutionJobRead, TaskPreviewScope | None]]:
        restored = []
        for path in self._preview_root(project_id).glob("*/job.json"):
            try:
                restored.append(self._parse_job(project_id, path.parent.name, path.read_bytes(), preview=True))
            except (OSError, ValueError) as exc:
                logger.warning("Skipping invalid preview job %s: %s", path, exc)
        return restored

    @staticmethod
    def _parse_job(
        project_id: str, attempt_id: str, data: bytes, *, preview: bool,
    ) -> tuple[ExecutionJobRead, TaskPreviewScope | None]:
        payload = load_run_receipt(data)
        job = ExecutionJobRead.model_validate(payload)
        if (job.project_id != project_id or job.attempt_id != attempt_id
                or (job.result is not None and job.result.attempt_id not in ("", attempt_id))):
            raise ValueError("Job identity does not match its storage path.")
        scope = TaskPreviewScope.model_validate(payload.get("preview_scope")) if preview else None
        if job.status == "completed" and (
            job.result is None or ExecutionJobManager._result_status(job, job.result, preview=preview) != "completed"
        ):
            raise ValueError("Completed job requires successful results for every recording and stage.")
        job.status_url = _status_url(job, preview=preview)
        return job, scope

    def _load_persisted(self, *, recover: bool) -> None:
        recover_keys: list[tuple[str, str]] = []
        for project in self.store.list_all():
            for job, scope in self._read_project_jobs(project.id):
                key = (job.project_id, job.attempt_id)
                self._remember(job, scope)
                interrupted = job.status in _RECOVERABLE_STATES or job.status == "cancelling" or job.cancel_requested
                if recover and interrupted and job.status not in _TERMINAL_STATES:
                    if scope is None:
                        recover_keys.append(key)
                    else:
                        self._recover_preview(key)
        for key in recover_keys:
            self._submit(key, recovering=True)

    def _recover_preview(self, key: tuple[str, str]) -> None:
        lease = self._try_own_preview(key)
        if lease is None:
            return
        with lease:
            if (job := self._refresh_preview(key)) is None or job.status in _TERMINAL_STATES:
                return
            if job.status == "cancelling" or job.cancel_requested or self._cancel_marker(*key).is_file():
                self._mark_cancelled(job)
            else:
                job.status = "failed"
                job.completed_at = _now()
                job.error = "The preview was interrupted. Check the task and start another preview."
                self._persist(job)
            self._clear_cancel_marker(key)

    def _refresh_preview(self, key: tuple[str, str]) -> ExecutionJobRead | None:
        if key in self._preview_leases:
            return self._jobs[key]
        project_id, attempt_id = key
        if Path(attempt_id).name != attempt_id or attempt_id in {"", ".", ".."}:
            return None
        path = self._preview_root(project_id) / attempt_id / "job.json"
        try:
            job, scope = self._parse_job(project_id, attempt_id, path.read_bytes(), preview=True)
        except (OSError, ValueError):
            return self._jobs.get(key) if key in self._previews else None
        self._remember(job, scope)
        return job

    def _remember(self, job: ExecutionJobRead, scope: TaskPreviewScope | None = None) -> None:
        key = (job.project_id, job.attempt_id)
        self._jobs[key] = job
        self._cancel_events.setdefault(key, threading.Event())
        if scope is not None:
            self._previews[key] = scope

    def _refresh_formal_jobs(self, project_id: str) -> None:
        revision = self.store.read_current_revision(project_id)
        if revision == 0 or revision == self._observed_revisions.get(project_id):
            return
        for job, scope in self._read_project_jobs(project_id):
            if scope is not None:
                continue
            key = (project_id, job.attempt_id)
            future = self._futures.get(key)
            if job.status in _TERMINAL_STATES or future is None or future.done():
                self._remember(job)
        self._observed_revisions[project_id] = revision

    @staticmethod
    def _assert_same_intent(prior: ExecutionJobRead, submitted: ExecutionJobRead) -> None:
        if prior.confirmation_id != submitted.confirmation_id or prior.submission_scope != submitted.submission_scope:
            raise TaskSubmissionConflict("This idempotency key already refers to a different submission.")

    def find_submission(
        self, project_id: str, idempotency_key: str, *, resolve_artifacts: bool = True,
    ) -> ExecutionJobRead | None:
        digest = sha256(idempotency_key.encode()).hexdigest()
        with self._lock:
            self._refresh_formal_jobs(project_id)
            prior = next((job for job in self._jobs.values()
                          if job.project_id == project_id and job.submission_digest == digest), None)
            if prior is None:
                for candidate, scope in self._read_preview_jobs(project_id):
                    if candidate.submission_digest == digest:
                        self._remember(candidate, scope)
                        prior = candidate
                        break
                else:
                    return None
            preview = (project_id, prior.attempt_id) in self._previews
            attempt_id = prior.attempt_id
        return self.get(project_id, attempt_id, preview=preview, resolve_artifacts=resolve_artifacts)

    def create(
        self, project_id: str, *, preview_scope: TaskPreviewScope | None = None,
        confirmation_id: str = "", idempotency_key: str = "", submission_scope: str = "",
        checked_confirmation_revision: int | None = None,
    ) -> ExecutionJobRead:
        attempt_id = f"attempt-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}-{uuid.uuid4().hex[:8]}"
        job = ExecutionJobRead(
            attempt_id=attempt_id,
            project_id=project_id,
            status="queued",
            created_at=_now(),
            confirmation_id=confirmation_id,
            submission_digest=sha256(idempotency_key.encode()).hexdigest() if idempotency_key else "",
            submission_scope=submission_scope,
        )
        job.status_url = _status_url(job, preview=preview_scope is not None)
        key = (project_id, attempt_id)
        if idempotency_key:
            prior = self.find_submission(project_id, idempotency_key)
            if prior is not None:
                self._assert_same_intent(prior, job)
                return prior
        with self._lock:
            with ProjectTransaction(self.store, project_id, reason="execution_job_queued") as transaction:
                if idempotency_key:
                    for saved, saved_scope in self._read_project_jobs(project_id):
                        if saved.submission_digest == job.submission_digest:
                            self._assert_same_intent(saved, job)
                            self._remember(saved, saved_scope)
                            return saved.model_copy(deep=True)
                # A same-key replay has already returned. A new guided submission must
                # still match the confirmed plan if a competing write advanced the revision.
                if (checked_confirmation_revision is not None
                        and self.store.read_current_revision(project_id) != checked_confirmation_revision):
                    check_confirmation(self.store, project_id, confirmation_id)
                if preview_scope is None:
                    preserve_legacy_run_results(self.store, project_id, transaction.output_dir)
                    self._write_job(job, None)
                    transaction.commit()
                else:
                    lease = self._try_own_preview(key)
                    if lease is None:
                        raise RuntimeError("Unable to claim the new preview attempt")
                    try:
                        self._write_job(job, preview_scope)
                    except Exception:
                        lease.close()
                        raise
                    self._preview_leases[key] = lease
            self._remember(job, preview_scope)
            self._submit(key)
            return job.model_copy(deep=True)

    def _submit(self, key: tuple[str, str], *, recovering: bool = False) -> None:
        self._futures[key] = self._executor.submit(self._run, key, recovering=recovering)

    def _run(self, key: tuple[str, str], *, recovering: bool = False) -> None:
        project_id, attempt_id = key
        with self._lock:
            job = self._jobs[key]
            cancel_event = self._cancel_events[key]
            scope = self._previews.get(key)
            job.status = "running"
            job.started_at = _now()
            job = job.model_copy(deep=True)

        if scope is not None:
            self._run_preview(key, job, scope, cancel_event)
            return

        def emit(event: dict) -> None:
            if self.progress_callback is not None:
                self.progress_callback(project_id, {"project_id": project_id, **event})

        try:
            completed = self._run_formal(key, job, cancel_event, emit, recovering=recovering)
            self._clear_cancel_marker(key)
            with self._lock:
                self._jobs[key] = completed
        except Exception as exc:
            logger.exception("Execution attempt %s failed", attempt_id)
            with self._lock:
                self._fail(self._jobs[key], exc)

    def _run_preview(
        self, key: tuple[str, str], job: ExecutionJobRead, scope: TaskPreviewScope, cancel_event: threading.Event,
    ) -> None:
        project_id, attempt_id = key
        marker = self._cancel_marker(*key)

        def cancel_requested() -> bool:
            return cancel_event.is_set() or marker.is_file()

        try:
            try:
                if job.cancel_requested or cancel_requested():
                    raise ExecutionCancelledError("Preview cancelled before it started")
                self._persist(job)
                preview_args = {"confirmation_id": job.confirmation_id} if job.confirmation_id else {}
                result = execute_task_preview(
                    self.store, project_id, scope, attempt_id, self.preview_output_dir(project_id, attempt_id),
                    cancel_requested, **preview_args,
                )
                if cancel_requested():
                    raise ExecutionCancelledError("Preview cancelled before publication")
                self._complete(job, result, preview=True)
            except ExecutionCancelledError:
                job.status = "cancelled"
                job.cancel_requested = True
                job.completed_at = _now()
            except Exception as exc:
                logger.exception("Preview attempt %s failed", attempt_id)
                self._fail(job, exc)
            with self._lock:
                self._persist(job)
                self._jobs[key] = job
            self._clear_cancel_marker(key)
        finally:
            with self._lock:
                self._release_preview(key)

    def _run_formal(
        self, key: tuple[str, str], job: ExecutionJobRead, cancel_event: threading.Event, emit: Callable[[dict], None],
        *, recovering: bool,
    ) -> ExecutionJobRead:
        project_id, attempt_id = key
        marker = self._cancel_marker(project_id, attempt_id)

        def cancel_requested() -> bool:
            return cancel_event.is_set() or marker.is_file()

        with ExitStack() as stack:
            while True:
                try:
                    transaction = stack.enter_context(
                        ProjectTransaction(self.store, project_id, f"execute_{attempt_id}"),
                    )
                except ProjectLockTimeoutError:
                    continue
                break

            saved = self._committed_formal_job(project_id, attempt_id)
            if saved is not None:
                if saved.status in _TERMINAL_STATES:
                    return saved
                job.cancel_requested = job.cancel_requested or saved.cancel_requested or saved.status == "cancelling"
                job.recovery_count = saved.recovery_count
            if recovering:
                job.recovery_count += 1

            try:
                if job.cancel_requested or cancel_requested():
                    raise ExecutionCancelledError("Execution cancelled before it started")
                result = self._execute_formal(job, cancel_requested, emit)
                # Keep the project lock until the same bundle publishes both
                # the terminal receipt and its outputs.
                while (publication := self._try_lock_publication(key)) is None:
                    time.sleep(0.02)
                with publication:
                    if cancel_requested():
                        raise ExecutionCancelledError("Execution cancelled before publication")
                    self._complete(job, _canonicalize_execute_result(self.store, project_id, result), preview=False)
                    self._write_job(job, None)
                    transaction.commit()
            except Exception as exc:
                # A bundle replacement can succeed before refreshing the
                # disposable workspace. The published receipt wins there too.
                saved = self._committed_formal_job(project_id, attempt_id)
                if saved is not None and saved.status in _TERMINAL_STATES:
                    return saved
                transaction.discard_changes()
                job.result = None
                job.snapshot_id = job.commit_id = ""
                if isinstance(exc, ExecutionCancelledError):
                    job.status = "cancelled"
                    job.cancel_requested = True
                    job.completed_at = _now()
                else:
                    logger.exception("Execution attempt %s failed", attempt_id)
                    self._fail(job, exc)
                self._write_job(job, None)
                transaction.commit()
            return job

    def _committed_formal_job(self, project_id: str, attempt_id: str) -> ExecutionJobRead | None:
        committed = self.store.read_committed_execution_jobs(project_id).get(attempt_id)
        if committed is None:
            return None
        return self._parse_job(project_id, attempt_id, committed, preview=False)[0]

    def _execute_formal(
        self, job: ExecutionJobRead, cancel_check: Callable[[], bool], emit: Callable[[dict], None],
    ) -> ExecuteResult:
        run_args = dict(attempt_id=job.attempt_id, progress_callback=emit, cancel_check=cancel_check)
        if job.confirmation_id:
            confirmation, plan, root = check_confirmation(self.store, job.project_id, job.confirmation_id)
            with TemporaryDirectory(prefix="fnirs-confirmed-inputs-") as directory:
                frozen_root = Path(directory)
                copy_confirmed_inputs(plan, root, frozen_root)
                result = self.runner(self.store, job.project_id, **run_args, confirmed_data_root=frozen_root,
                                     confirmation=confirmation.model_dump(mode="json"))
        else:
            result = self.runner(self.store, job.project_id, **run_args)
        if result is None:
            raise RuntimeError("Project or compiled plan not found")
        return result

    @staticmethod
    def _fail(job: ExecutionJobRead, error: Exception) -> None:
        job.status = "failed"
        job.error = str(error)
        if isinstance(error, ProjectBundleCapacityError):
            job.error_code = error.code
        elif isinstance(error, TaskConfirmationError):
            job.error_code = "TASK_CONFIRMATION_STALE"
        else:
            job.error_code = "EXECUTION_FAILED"
        job.completed_at = _now()

    @staticmethod
    def _result_status(job: ExecutionJobRead, result: ExecuteResult, *, preview: bool) -> str:
        # An early failure can precede creation of an executor attempt ID.
        if result.attempt_id != job.attempt_id and (result.attempt_id or result.successful):
            raise ValueError("The executor returned results for a different attempt.")
        # Older runners can provide totals only. Project and group stages are not recordings.
        rows = [run for run in result.runs if run.run_id not in {"project", "group"}]
        if (
            result.total_runs <= 0 or min(result.successful, result.failed) < 0
            or result.successful + result.failed > result.total_runs
            or (result.runs and (
                len({run.run_id for run in rows}) != len(rows) or len(rows) > result.total_runs
                or sum(run.status == "completed" for run in rows) != result.successful
                or sum(run.status == "failed" for run in rows) != result.failed
            ))
        ):
            raise ValueError("Execution totals do not agree with the recording results.")
        if (result.failed or result.failure_ids or result.successful != result.total_runs
                or any(run.status != "completed" for run in result.runs)):
            if preview:
                return "failed"
            return "partial" if result.successful else "failed"
        return "completed"

    @staticmethod
    def _complete(job: ExecutionJobRead, result: ExecuteResult, *, preview: bool) -> None:
        job.status = ExecutionJobManager._result_status(job, result, preview=preview)
        job.result = result
        if not preview:
            job.snapshot_id = result.snapshot_id
            job.commit_id = result.commit_id
        job.completed_at = _now()

    def _mark_cancelled(self, job: ExecutionJobRead) -> None:
        job.status = "cancelled"
        job.cancel_requested = True
        job.completed_at = _now()
        self._persist(job)

    def get(
        self, project_id: str, attempt_id: str, *, preview: bool = False, resolve_artifacts: bool = True,
    ) -> ExecutionJobRead | None:
        with self._lock:
            if preview:
                job = self._refresh_preview((project_id, attempt_id))
            else:
                self._refresh_formal_jobs(project_id)
                job = self._jobs.get((project_id, attempt_id))
            if job is None or preview != ((project_id, attempt_id) in self._previews):
                return None
            copy = job.model_copy(deep=True)
        if resolve_artifacts and not preview and copy.result is not None:
            copy.result = _canonicalize_execute_result(self.store, project_id, copy.result)
        return copy

    async def wait_for_status(
        self, project_id: str, attempt_id: str, *, seconds: float, preview: bool = False,
        resolve_artifacts: bool = True,
    ) -> ExecutionJobRead | None:
        job = self.get(project_id, attempt_id, preview=preview, resolve_artifacts=resolve_artifacts)
        if not seconds or job is None or job.status in _TERMINAL_STATES:
            return job
        with self._lock:
            future = self._futures.get((project_id, attempt_id))
        if future is None:
            # A different server worker may own the job. Give the caller the current receipt.
            return job
        deadline = asyncio.get_running_loop().time() + seconds
        while not future.done() and (remaining := deadline - asyncio.get_running_loop().time()) > 0:
            # Read the in-process Future without cancelling it or repeatedly reading the project bundle.
            await asyncio.sleep(min(0.1, remaining))
        return self.get(project_id, attempt_id, preview=preview, resolve_artifacts=resolve_artifacts)

    def list(
        self, project_id: str, *, preview: bool = False, resolve_artifacts: bool = True,
    ) -> list[ExecutionJobRead]:
        with self._lock:
            if preview:
                for job, scope in self._read_preview_jobs(project_id):
                    if (project_id, job.attempt_id) not in self._preview_leases:
                        self._remember(job, scope)
            else:
                self._refresh_formal_jobs(project_id)
            jobs = [
                job.model_copy(deep=True) for key, job in self._jobs.items()
                if key[0] == project_id and preview == (key in self._previews)
            ]
        if not preview and resolve_artifacts:
            for job in jobs:
                if job.result is not None:
                    job.result = _canonicalize_execute_result(self.store, project_id, job.result)
        return sorted(jobs, key=lambda job: job.created_at, reverse=True)

    def cancel(self, project_id: str, attempt_id: str, *, preview: bool = False) -> ExecutionJobRead | None:
        key = (project_id, attempt_id)
        with self._lock:
            if preview:
                job = self._refresh_preview(key)
            else:
                self._refresh_formal_jobs(project_id)
                job = self._jobs.get(key)
            if job is None or preview != (key in self._previews):
                return None
            if job.status in _TERMINAL_STATES:
                return job.model_copy(deep=True)
            with ExitStack() as stack:
                if not preview:
                    publication = self._try_lock_publication(key)
                    if publication is None:
                        return job.model_copy(deep=True)
                    stack.enter_context(publication)
                    self._refresh_formal_jobs(project_id)
                    job = self._jobs[key]
                    if job.status in _TERMINAL_STATES:
                        return job.model_copy(deep=True)
                marker = self._cancel_marker(*key)
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                self._cancel_events[key].set()
            job.cancel_requested = True
            job.status = "cancelling"
            future = self._futures.get(key)
            if not preview:
                if future is None or future.done():
                    self._submit(key)
            elif future is not None and future.cancel():
                self._mark_cancelled(job)
                self._clear_cancel_marker(key)
                self._release_preview(key)
            return job.model_copy(deep=True)

    @staticmethod
    def _preview_next_request(job: ExecutionJobRead) -> dict | None:
        if job.status != "completed" or not job.confirmation_id or not job.result or job.result.successful != 1:
            return None
        return {
            "action": "start_formal",
            "method": "POST", "path": f"/api/projects/{job.project_id}/guided-task/runs",
            "body": {"preview_id": job.attempt_id, "confirmation_id": job.confirmation_id},
            "required_fields": ["idempotency_key"],
        }

    @staticmethod
    def formal_export_request(job: ExecutionJobRead) -> dict | None:
        result = job.result
        if (
            job.status != "completed" or not has_guided_formal_scope(job.confirmation_id, job.submission_scope)
            or not job.snapshot_id
            or result is None or not result.total_runs or result.successful != result.total_runs
            or result.failed or result.failure_ids
        ):
            return None
        return run_export_request(job.project_id, job.attempt_id)

    def _next_request(self, job: ExecutionJobRead, *, preview: bool) -> dict | None:
        if (
            job.status in {"queued", "running", "cancelling"} and job.status_url
            and (preview or has_guided_formal_scope(job.confirmation_id, job.submission_scope))
        ):
            return status_read_request(job, preview=preview)
        return self._preview_next_request(job) if preview else self.formal_export_request(job)

    @staticmethod
    def _details_request(job: ExecutionJobRead, *, preview: bool) -> dict | None:
        if (
            job.status in _TERMINAL_STATES
            and (preview or has_guided_formal_scope(job.confirmation_id, job.submission_scope))
            and job.status_url == _status_url(job, preview=preview)
        ):
            return status_read_request(job, preview=preview, view="full")
        return None

    def describe_detail(self, job: ExecutionJobRead) -> ExecutionJobDetail:
        preview = (job.project_id, job.attempt_id) in self._previews
        return ExecutionJobDetail(
            **job.model_dump(exclude={"result"}), result=job.result,
            next_request=self._next_request(job, preview=preview),
            details_request=self._details_request(job, preview=preview),
        )

    def describe_receipt(self, job: ExecutionJobRead) -> ExecutionJobReceipt:
        result = summarize_execution_result(job.result) if job.result is not None else None
        scope = self._previews.get((job.project_id, job.attempt_id))
        preview = scope is not None
        receipt = ExecutionJobReceipt(
            **job.model_dump(exclude={"result"}), view="receipt", result=result,
            preview=ExecutionPreviewReceipt.model_validate(scope, from_attributes=True) if scope is not None else None,
            next_request=self._next_request(job, preview=preview),
            details_request=self._details_request(job, preview=preview),
        )
        return _bound_status_receipt(receipt)

    def describe_preview(self, job: ExecutionJobRead) -> TaskPreviewRead:
        scope = self._previews[(job.project_id, job.attempt_id)]
        prefix = f"/api/projects/{job.project_id}/guided-task/previews/{job.attempt_id}/artifact"
        urls = {
            artifact.relative_path: f"{prefix}?{urlencode({'path': artifact.relative_path})}"
            for run in job.result.runs for artifact in run.artifacts if artifact.relative_path
        } if job.result else {}
        return TaskPreviewRead(
            **job.model_dump(exclude={"result"}), result=job.result, record_id=scope.record_id,
            positive=scope.positive, negative=scope.negative, short_channel=scope.short_channel,
            artifact_urls=urls,
            next_request=self._next_request(job, preview=True),
            details_request=self._details_request(job, preview=True),
        )

    def shutdown(self, *, wait: bool = True) -> None:
        with self._lock:
            for key, pending_job in list(self._futures.items()):
                if not pending_job.done():
                    self._cancel_events[key].set()
        self._executor.shutdown(wait=wait, cancel_futures=False)
        with self._lock:
            for key in list(self._preview_leases):
                future = self._futures.get(key)
                if future is None or future.done():
                    self._release_preview(key)
