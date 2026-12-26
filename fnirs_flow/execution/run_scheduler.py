"""Execute each run within the resolved worker and native thread budgets."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from pathlib import Path
from tempfile import TemporaryDirectory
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
        with TemporaryDirectory(prefix="fnirs-worker-cancellation-") as directory:
            cancellation_marker = Path(directory) / "cancel"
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
                    cancellation_marker=cancellation_marker,
                ).model_dump(mode="json")
                for run_ctx in runs
            ]
            pool = ProcessPoolExecutor(max_workers=concurrency.run_workers)
            try:
                pending: dict[Future[dict[str, Any]], int] = {}
                results: dict[int, RunExecutionResult] = {}
                next_index = 0
                stop = False
                try:
                    while pending or (next_index < len(runs) and not stop):
                        while not stop and next_index < len(runs) and len(pending) < concurrency.run_workers:
                            payload = worker_requests[next_index]
                            emit_progress("run_started", run_id=runs[next_index].run_id)
                            pending[pool.submit(execute_run_worker, payload)] = next_index
                            next_index += 1
                        check_cancelled()
                        done, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                        for future in sorted(done, key=pending.__getitem__):
                            index = pending.pop(future)
                            response = RunWorkerResponse.model_validate(future.result())
                            expected = runs[index].run_id
                            if (response.run_id != expected or response.result.run_id != expected
                                    or response.result.status not in {"completed", "failed", "skipped"}):
                                raise ValueError(f"Invalid worker identity or terminal status for {expected}")
                            results[index] = response.result
                            emit_progress("run_completed", run_id=response.run_id, status=response.result.status)
                            if response.result.status == "failed" and not continue_on_failure:
                                stop = True
                except ExecutionCancelledError:
                    cancellation_marker.touch()
                    for pending_future in pending:
                        pending_future.cancel()
                    raise
                except Exception as exc:
                    cancellation_marker.touch()
                    for pending_future in pending:
                        pending_future.cancel()
                    raise RuntimeError("Run process pool failed; the attempt must be rolled back") from exc
            finally:
                pool.shutdown(wait=True, cancel_futures=cancellation_marker.is_file())
            run_results = [
                results.get(index) or RunExecutionResult(run_id=run.run_id, status="skipped")
                for index, run in enumerate(runs)
            ]
    else:
        with native_thread_limit(concurrency.blas_threads):
            stop = False
            for run_ctx in runs:
                check_cancelled()
                if stop:
                    run_results.append(RunExecutionResult(run_id=run_ctx.run_id, status="skipped"))
                    continue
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
                stop = run_result.status == "failed" and not continue_on_failure
    return run_results
