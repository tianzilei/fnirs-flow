"""Execute each run within the resolved worker and native thread budgets."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path
from typing import Any

from fnirs_flow.execution.concurrency import EffectiveConcurrency, native_thread_limit
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.run_executor import RunExecutor
from fnirs_flow.execution.run_worker import RunWorkerRequest, RunWorkerResponse, execute_run_worker
from fnirs_flow.settings import Settings


def execute_runs(
    runs: list[RunContext],
    plan_data: dict[str, Any],
    dag: dict[str, Any],
    outdir: Path,
    concurrency: EffectiveConcurrency,
    run_executor: RunExecutor,
    *,
    attempt_id: str,
    project_dir: str,
    continue_on_failure: bool,
    check_cancelled: Callable[[], None],
    emit_progress: Callable[..., None],
    runtime_settings: Settings | None = None,
    preprocessing_cache_project: Path | None = None,
) -> list[RunExecutionResult]:
    """Run recordings in manifest order, including after process fan-out."""
    run_results: list[RunExecutionResult] = []
    if concurrency.backend == "process":
        check_cancelled()
        settings = runtime_settings or Settings.from_env()
        worker_requests = [
            RunWorkerRequest(
                run_context=run_ctx.model_dump(mode="json"),
                plan=plan_data,
                dag=dag,
                outdir=str(outdir),
                continue_on_failure=continue_on_failure,
                blas_threads=concurrency.blas_threads,
                attempt_id=attempt_id,
                project_dir=project_dir,
                preprocessing_cache_project=preprocessing_cache_project,
                preprocessing_cache=settings.preprocessing_cache,
                backend_python_cedalion=settings.backend_python_cedalion,
                backend_python_mne_nirs=settings.backend_python_mne_nirs,
                backend_worker_timeout=settings.backend_worker_timeout,
            ).model_dump(mode="json")
            for run_ctx in runs
        ]
        for run_ctx in runs:
            emit_progress("run_started", run_id=run_ctx.run_id)
        pool = ProcessPoolExecutor(max_workers=concurrency.run_workers)
        futures = []
        try:
            futures = [pool.submit(execute_run_worker, payload) for payload in worker_requests]
            pending = set(futures)
            while pending:
                check_cancelled()
                _done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
            # Index order, rather than completion order, defines aggregation.
            worker_payloads = [future.result() for future in futures]
            pool.shutdown(wait=True)
        except ExecutionCancelledError:
            for future in futures:
                future.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        except Exception as exc:
            pool.shutdown(wait=True, cancel_futures=True)
            # No serial retry is attempted after workers may have written outputs.
            raise RuntimeError("Run process pool failed; the attempt must be rolled back") from exc
        for payload in worker_payloads:
            response = RunWorkerResponse.model_validate(payload)
            run_results.append(response.result)
            emit_progress(
                "run_completed", run_id=response.run_id, status=response.result.status
            )
    else:
        with native_thread_limit(concurrency.blas_threads):
            for run_ctx in runs:
                check_cancelled()
                emit_progress("run_started", run_id=run_ctx.run_id)
                run_result = run_executor.execute(
                    run_ctx,
                    plan_data,
                    dag,
                    outdir,
                    continue_on_failure=continue_on_failure,
                )
                run_results.append(run_result)
                emit_progress(
                    "run_completed",
                    run_id=run_ctx.run_id,
                    status=run_result.status,
                )
    return run_results
