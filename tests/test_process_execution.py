from __future__ import annotations

import json
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from fnirs_flow.execution import run_scheduler
from fnirs_flow.execution.dag_scheduler import schedule_run_atoms
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.settings import Settings


def test_run_schedule_repairs_legacy_layers_and_retains_cross_scope_dependencies():
    run_atoms = [{"atom_id": atom_id} for atom_id in ("transform", "read", "output")]
    group_atom = {"atom_id": "cohort", "execution_scope": "group"}
    dag = {
        "execution_layers": [["transform", "read", "cohort"]],
        "edges": [
            {"source": "read", "target": "transform"},
            {"source": "transform", "target": "output"},
            {"source": "cohort", "target": "output"},
        ],
    }
    layers, atoms, predecessors = schedule_run_atoms(dag, [*run_atoms, group_atom], run_atoms)

    assert layers == [["read"], ["transform"], ["output"]]
    assert atoms["cohort"] is group_atom
    assert predecessors["output"] == {"cohort", "transform"}


def test_run_schedule_rejects_legacy_cycles_without_dropping_atoms():
    atoms = [{"atom_id": "a"}, {"atom_id": "b"}]
    dag = {
        "execution_layers": [["a", "b"]],
        "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
    }
    with pytest.raises(ValueError, match="Cycle"):
        schedule_run_atoms(dag, atoms, atoms)


@pytest.mark.parametrize("cancelled", [True, False])
def test_process_scheduler_never_runs_a_serial_retry(monkeypatch, tmp_path, cancelled):
    future = Future()
    if not cancelled:
        future.set_exception(RuntimeError("worker failure"))
    submitted = []
    shutdown = []
    progress = []
    checks = 0

    class Pool:
        def __init__(self, *, max_workers):
            assert max_workers == 2

        def submit(self, worker, payload):
            assert worker is run_scheduler.execute_run_worker
            submitted.append(payload)
            return future

        def shutdown(self, **kwargs):
            shutdown.append(kwargs)

    def check_cancelled():
        nonlocal checks
        checks += 1
        if cancelled and checks == 2:
            raise ExecutionCancelledError("Stop attempt")

    def unexpected_serial_run(*args, **kwargs):
        pytest.fail("Process attempts must not replay runs serially")

    monkeypatch.setattr(run_scheduler, "ProcessPoolExecutor", Pool)
    error = ExecutionCancelledError if cancelled else RuntimeError
    message = "Stop attempt" if cancelled else "must be rolled back"
    with pytest.raises(error, match=message):
        run_scheduler.execute_runs(
            [RunContext(run_id="sub-01")], {}, {}, tmp_path,
            SimpleNamespace(backend="process", run_workers=2, blas_threads=1),
            SimpleNamespace(execute=unexpected_serial_run),
            attempt_id="attempt-1",
            project_dir=str(tmp_path),
            continue_on_failure=True,
            check_cancelled=check_cancelled,
            emit_progress=lambda event_type, **fields: progress.append((event_type, fields)),
        )

    assert len(submitted) == 1
    assert submitted[0]["attempt_id"] == "attempt-1"
    assert submitted[0]["project_dir"] == str(tmp_path)
    assert progress == [("run_started", {"run_id": "sub-01"})]
    assert shutdown == [{"wait": not cancelled, "cancel_futures": True}]
    assert future.cancelled() == cancelled


def test_spawn_process_backend_preserves_manifest_order_and_records_effective_config(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "plan.json").write_text("{}", encoding="utf-8")
    (compiled / "execution_dag.json").write_text(
        json.dumps({"atoms": [], "execution_layers": [], "edges": []}), encoding="utf-8"
    )
    (compiled / "data_manifest.json").write_text(
        json.dumps(
            {
                "subject_session_runs": [
                    {"subject": "02", "run": "01", "path": "missing-02.snirf"},
                    {"subject": "01", "run": "02", "path": "missing-01.snirf"},
                ]
            }
        ),
        encoding="utf-8",
    )
    service = ExecutionService(
        runtime_settings=Settings(
            job_workers=1,
            run_workers=2,
            blas_threads=1,
            parallel_backend="process",
        )
    )
    result = service.execute(ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path)))

    assert result.concurrency["backend"] == "process"
    assert result.concurrency["run_workers"] == 2
    assert [run.run_id for run in result.run_results] == ["sub-02_run-01", "sub-01_run-02"]
    assert [run.status for run in result.run_results] == ["skipped", "skipped"]
    summary = json.loads((tmp_path / "logs" / "execution_summary.json").read_text(encoding="utf-8"))
    assert summary["concurrency"] == result.concurrency
    provenance = json.loads((tmp_path / "logs" / "provenance_log.json").read_text(encoding="utf-8"))
    assert provenance[0]["parameters"]["concurrency"]["backend"] == "process"


def test_spawn_process_backend_can_start_inside_api_style_thread(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "plan.json").write_text("{}", encoding="utf-8")
    (compiled / "execution_dag.json").write_text(
        json.dumps({"atoms": [], "execution_layers": [], "edges": []}), encoding="utf-8"
    )
    (compiled / "data_manifest.json").write_text(
        json.dumps(
            {
                "subject_session_runs": [
                    {"subject": "01", "run": "01", "path": "missing-01.snirf"},
                    {"subject": "02", "run": "01", "path": "missing-02.snirf"},
                ]
            }
        ),
        encoding="utf-8",
    )

    def execute():
        return ExecutionService(
            runtime_settings=Settings(
                job_workers=1, run_workers=2, blas_threads=1, parallel_backend="process"
            )
        ).execute(ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path)))

    with ThreadPoolExecutor(max_workers=1) as api_pool:
        result = api_pool.submit(execute).result(timeout=30)
    assert result.concurrency["backend"] == "process"
    assert [run.run_id for run in result.run_results] == ["sub-01_run-01", "sub-02_run-01"]
