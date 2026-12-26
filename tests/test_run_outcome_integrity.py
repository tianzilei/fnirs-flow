"""Preserve run identity, errors, warnings and per-atom status through dispatch."""

import io
import json
import runpy
import sys
import warnings
import zipfile
from concurrent.futures import Future
from types import SimpleNamespace as NS

import pytest

from fnirs_flow.adapters import backend_registry
from fnirs_flow.adapters.mne_nirs_analysis import GLMInputDataError
from fnirs_flow.domain.artifacts import ArtifactRecord
from fnirs_flow.execution import project_data_export, run_dag, run_scheduler
from fnirs_flow.execution.backend_worker_router import write_envelope
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.operations import OperationRegistry, OperationSpec
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.execution.run_executor import RunExecutor
from fnirs_flow.settings import Settings
from tests.package_inputs import write_package_inputs


@pytest.mark.parametrize(
    "exc,code",
    [
        (TimeoutError("deadline"), "EXECUTION_TIMEOUT"),
        (OSError("file"), "EXECUTION_IO_ERROR"),
        (ValueError("coords"), "EXECUTION_VALIDATION_ERROR"),
        (ImportError("module"), "ATOM_MANIFEST_MISSING"),
        (RuntimeError("internal"), "EXECUTION_FAILED"),
        (ExecutionCancelledError("cancelled"), "cancel"),
    ],
)
def test_terminal_errors_are_not_success(tmp_path, exc, code):
    def fail(*args, **kwargs):
        raise exc

    executor = RunExecutor(NS(_check_cancelled=lambda: None, _execute_dag=fail))
    ctx = RunContext(run_id="one", source_file_role="project_inputs")
    if code == "cancel":
        with pytest.raises(ExecutionCancelledError):
            executor.execute(ctx, {}, {}, tmp_path)
    else:
        run = executor.execute(ctx, {}, {}, tmp_path)
        assert run.status == "failed" and run.atom_results[-1].error_code == code


@pytest.fixture
def execute(tmp_path, monkeypatch):
    adapter = NS(backend_id="test", read_run=lambda _: 42)
    pool = NS(get=lambda *a, **kw: adapter, items=lambda: [("test", adapter)])
    monkeypatch.setattr(backend_registry, "LazyAdapterPool", lambda registry: pool)

    def dispatch(callback=None, *, keep=True, worker=None):
        if worker:
            monkeypatch.setattr(
                run_dag, "BackendWorkerRouter", lambda *a: NS(profiles={"test": True}, get=lambda _: worker)
            )
        registry = OperationRegistry()
        registry.register(
            OperationSpec("measure", handler_factory=(lambda spec: NS(execute=callback)) if callback else None)
        )
        host = ExecutionService(registry=registry, runtime_settings=Settings(preprocessing_cache=False))
        atom = dict(atom_id="x", operation="measure", backend_id="test", parameters={})
        dag = dict(atoms=[atom], execution_layers=[["x"]])
        run = RunExecutionResult(run_id="one", status="running")
        host._execute_dag(RunContext(run_id="one"), dag, tmp_path, run, continue_on_failure=keep)
        return run

    return dispatch


@pytest.mark.parametrize(
    "exc,code",
    [
        (OSError("bad read"), "EXECUTION_IO_ERROR"),
        (GLMInputDataError("bad beta", {"n_bad": 1}), "GLM_INPUT_NONFINITE"),
        (ValueError("EVENT_CONDITION_MISMATCH: A"), "EVENT_CONDITION_MISMATCH"),
        (TimeoutError("expired"), "EXECUTION_TIMEOUT"),
        (ArithmeticError("bad fit"), "EXECUTION_FAILED"),
    ],
)
@pytest.mark.parametrize("keep", [True, False])
def test_atom_failure_classification(execute, exc, code, keep):
    def failure(_):
        raise exc

    run = execute(failure, keep=keep)
    assert run.status == "failed"
    atom = run.atom_results[0]
    assert (atom.error, atom.error_code) == (str(exc), code)
    if code == "GLM_INPUT_NONFINITE":
        assert atom.provenance["data_quality"] == {"n_bad": 1}


def test_no_handler_is_not_a_completed_operation(execute):
    run = execute()
    assert run.status == "failed" and "no registered handler" in run.atom_results[0].error


@pytest.mark.parametrize(
    "values,expected", [(None, []), ("unstable", ["unstable"]), (17, ["17"]), (["", "warn", "warn"], ["warn"])]
)
def test_warning_shapes_and_deduplication(execute, values, expected):
    def callback(ctx):
        warnings.warn("same", RuntimeWarning, stacklevel=1)
        warnings.warn("same", RuntimeWarning, stacklevel=1)
        return {"value": ctx.raw * 2, "warnings": values}

    run = execute(callback)
    assert run.status == "completed"
    assert run.atom_results[0].warnings == expected + ["RuntimeWarning: same"]


def test_worker_read_without_explicit_reader_preserves_artifact(execute):
    worker = NS(backend_id="test", versions={"lib": "1.0"}, method_settings={}, warnings=[], records=[])

    def call(name, data, *args):
        if name == "read_run":
            worker.records.append(ArtifactRecord(artifact_id="input"))
            return 42
        assert name == "measure" and data == 42
        return {"value": 84}

    worker.execute = call
    run = execute(worker=worker)
    assert run.status == "completed"
    assert [a["artifact_id"] for a in run.artifacts] == ["input"]
    assert run.atom_results[0].provenance["backend_worker"] == "test"


def schedule(tmp_path, backend, executor):
    return run_scheduler.execute_runs(
        [RunContext(run_id=i) for i in ("one", "two", "three")],
        {},
        {},
        tmp_path,
        NS(backend=backend, run_workers=2, blas_threads=1),
        executor,
        attempt_id="attempt",
        project_dir=str(tmp_path),
        continue_on_failure=False,
        check_cancelled=lambda: None,
        emit_progress=lambda *a, **k: None,
    )


def test_serial_fail_fast_marks_unstarted_runs(tmp_path):
    calls = []

    def first(ctx, *a, **kw):
        calls.append(ctx.run_id)
        return RunExecutionResult(run_id=ctx.run_id, status="failed")

    out = schedule(tmp_path, "serial", NS(execute=first))
    assert calls == ["one"] and [r.status for r in out] == ["failed", "skipped", "skipped"]


@pytest.mark.parametrize("defect", ["fail", "exception", "wrong_envelope", "wrong_result", "unfinished"])
def test_concurrent_results_cannot_be_misattributed(tmp_path, monkeypatch, defect):
    pending = []

    class Pool:
        def __init__(self, **k):
            pass

        def submit(self, worker, payload):
            future = Future()
            pending.append(future)
            if defect != "fail" and len(pending) == 2:
                return future
            if defect == "exception":
                future.set_exception(RuntimeError("broken"))
                return future
            name = payload["run_context"]["run_id"]
            future.set_result(
                dict(
                    run_id="wrong" if defect == "wrong_envelope" else name,
                    result=dict(
                        run_id="wrong" if defect == "wrong_result" else name,
                        status="running" if defect == "unfinished" else "failed" if name == "one" else "completed",
                    ),
                )
            )
            return future

        def shutdown(self, **k):
            pass

    monkeypatch.setattr(run_scheduler, "ProcessPoolExecutor", Pool)
    # Force a bounded failure instead of hanging if a malformed result is accepted.
    original = run_scheduler.wait

    def ready(pending, **kw):
        if not any(f.done() for f in pending):
            pytest.fail("Accepted an invalid worker response")
        return original(pending, **kw)

    monkeypatch.setattr(run_scheduler, "wait", ready)
    if defect == "fail":
        out = schedule(tmp_path, "process", None)
        assert [(r.run_id, r.status) for r in out] == [("one", "failed"), ("two", "completed"), ("three", "skipped")]
    else:
        with pytest.raises(RuntimeError, match="rolled back"):
            schedule(tmp_path, "process", None)
        assert pending[1].cancelled()


@pytest.mark.parametrize("name", ["backend_worker", "atom_trial"])
def test_worker_entry_protocol(tmp_path, monkeypatch, name):
    module = "fnirs_flow.execution." + name
    monkeypatch.chdir(tmp_path)
    monkeypatch.delitem(sys.modules, module, raising=False)
    monkeypatch.setattr(sys, "argv", [module, str(tmp_path)])
    if name == "backend_worker":
        write_envelope(tmp_path / "init.json", dict(backend="core", adapter_args={"mapping": []}))
        monkeypatch.setattr(sys, "stdin", io.StringIO("unknown\n"))
        with pytest.raises(ValueError, match="command"):
            runpy.run_module(module, run_name="__main__")
        assert not (tmp_path / "result.json").exists()
    else:
        monkeypatch.setattr(sys, "stdin", NS(buffer=io.BytesIO(b"invalid")))
        runpy.run_module(module, run_name="__main__")
        assert "JSONDecodeError" in json.loads((tmp_path / "result.json").read_text())["error"]


def test_package_without_reports_or_derivatives(tmp_path):
    compiled = tmp_path / "compiled"
    write_package_inputs(compiled)
    dag = {"atoms": [dict(atom_id="package", operation="package_export", execution_scope="project")]}
    out = tmp_path / "out"
    (result,) = project_data_export.execute_project_report_atoms(dag, compiled, out, "attempt", [], lambda: None)
    assert result.status == "completed", result.error
    with zipfile.ZipFile(next((out / "export").glob("*.zip"))) as archive:
        assert any(name.endswith("plan.json") for name in archive.namelist())
        assert not any(name.endswith("methods.txt") for name in archive.namelist())
