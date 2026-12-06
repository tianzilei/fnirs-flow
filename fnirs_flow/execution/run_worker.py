"""Spawn-safe request, response, and entry point for isolated run execution."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from fnirs_flow.execution.concurrency import native_thread_limit
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import RunExecutionResult

# Shared event installed by the process-pool initializer.  A worker checks it at
# every run/atom boundary so a parent cancellation stops scientific work before
# the parent releases the project lock or removes staging directories.
_WORKER_CANCEL_EVENT: Any = None


def initialize_worker_cancellation(cancel_event: Any) -> None:
    """Install the parent-owned cancellation event in a pool worker process."""
    global _WORKER_CANCEL_EVENT
    _WORKER_CANCEL_EVENT = cancel_event


def worker_cancel_requested() -> bool:
    """Return whether the parent has requested cancellation of this worker."""
    cancel_event = _WORKER_CANCEL_EVENT
    return bool(cancel_event is not None and cancel_event.is_set())


class RunWorkerRequest(BaseModel):
    run_context: dict[str, Any]
    plan: dict[str, Any]
    dag: dict[str, Any]
    outdir: str
    continue_on_failure: bool = True
    blas_threads: int = Field(default=1, ge=1)
    attempt_id: str = ""


class RunWorkerResponse(BaseModel):
    run_id: str
    result: RunExecutionResult
    events: list[dict[str, Any]] = Field(default_factory=list)


def execute_run_worker(request_payload: dict[str, Any]) -> dict[str, Any]:
    """Execute one run without receiving locks, callbacks, adapters, or MNE objects.

    Cancellation is cooperative: the worker observes the shared parent event at
    each run/atom checkpoint.  An in-flight backend computation is not
    interrupted, so the parent waits for workers to exit before returning.
    """
    request = RunWorkerRequest.model_validate(request_payload)
    run_context = RunContext.model_validate(request.run_context)
    service_type = getattr(importlib.import_module("fnirs_flow.execution.service"), "ExecutionService")
    service = service_type(progress_callback=None, cancel_check=worker_cancel_requested)
    service._active_attempt_id = request.attempt_id
    with native_thread_limit(request.blas_threads):
        result = service.run_executor.execute(
            run_context,
            request.plan,
            request.dag,
            Path(request.outdir),
            continue_on_failure=request.continue_on_failure,
        )
    response = RunWorkerResponse(
        run_id=run_context.run_id,
        result=result,
        events=[{"type": "run_completed", "run_id": run_context.run_id, "status": result.status}],
    )
    return response.model_dump(mode="json")
