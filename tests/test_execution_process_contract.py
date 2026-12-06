"""Contract tests for run scheduling in the process-pool backend."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import CancelledError

import pytest

from fnirs_flow.execution import orchestrator_impl, run_worker
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.execution.run_worker import RunWorkerRequest


class _FakeFuture:
    def __init__(self, payload=None, *, done=True):
        self._payload = payload
        self._done = done
        self._cancelled = False

    @property
    def done(self):
        return self._done or self._cancelled

    def cancel(self):
        if self._done:
            return False
        self._cancelled = True
        return True

    def cancelled(self):
        return self._cancelled

    def result(self):
        if self._cancelled:
            raise CancelledError()
        return self._payload

    def set_result(self, payload):
        self._payload = payload
        self._done = True


class _FakePool:
    instances: list[_FakePool] = []
    complete_on_submit = True

    def __init__(self, max_workers, mp_context=None, initializer=None, initargs=()):
        self.max_workers = max_workers
        self.initializer = initializer
        self.initargs = initargs
        self.submitted = []
        self.shutdown_calls = []
        _FakePool.instances.append(self)

    def submit(self, callback, payload):
        future = _FakeFuture(done=False)
        future.payload_callback = lambda: callback(payload)
        if self.complete_on_submit:
            future.set_result(future.payload_callback())
        self.submitted.append((callback, payload, future))
        return future

    def shutdown(self, wait=True, cancel_futures=False):
        self.shutdown_calls.append((wait, cancel_futures))

    def run_pending(self):
        for _callback, _payload, future in self.submitted:
            if not future.done:
                future.set_result(future.payload_callback())


def _worker_request_payload(run_id: str) -> dict:
    return RunWorkerRequest(
        run_context=RunContext(run_id=run_id).model_dump(mode="json"),
        plan={},
        dag={},
        outdir="out",
    ).model_dump(mode="json")


def _run_context(run_id: str) -> RunContext:
    return RunContext(run_id=run_id)


def _fake_worker(payload, statuses):
    run_context = payload["run_context"]
    return {
        "run_id": run_context["run_id"],
        "result": RunExecutionResult(
            run_id=run_context["run_id"],
            status=statuses[run_context["run_id"]],
        ).model_dump(mode="json"),
        "events": [],
    }


@pytest.fixture(autouse=True)
def _clean_fake_pool_instances():
    _FakePool.instances.clear()
    _FakePool.complete_on_submit = True
    yield
    _FakePool.instances.clear()
    _FakePool.complete_on_submit = True


def test_process_pool_stops_submitting_after_failure(monkeypatch):
    monkeypatch.setattr(orchestrator_impl, "ProcessPoolExecutor", _FakePool)

    def fake_wait(futures, timeout=None, return_when=None):
        futures = set(futures)
        done = {future for future in futures if future.done}
        return done, futures - done

    monkeypatch.setattr(orchestrator_impl, "wait", fake_wait)
    statuses = {"run-1": "failed", "run-2": "completed", "run-3": "completed"}
    monkeypatch.setattr(
        orchestrator_impl,
        "execute_run_worker",
        lambda payload: _fake_worker(payload, statuses),
    )

    runs = [_run_context(run_id) for run_id in ("run-1", "run-2", "run-3")]
    requests = [_worker_request_payload(run_id) for run_id in ("run-1", "run-2", "run-3")]
    results = ExecutionService()._execute_runs_in_process_pool(
        runs,
        requests,
        run_workers=1,
        continue_on_failure=False,
    )

    pool = _FakePool.instances[-1]
    assert [payload["run_context"]["run_id"] for _callback, payload, _future in pool.submitted] == ["run-1"]
    assert [result.status for result in results] == ["failed", "skipped", "skipped"]
    assert results[1].failed_error_code == "NOT_EXECUTED_AFTER_FAILURE"
    assert pool.shutdown_calls == [(True, True)]


def test_process_pool_continues_after_failure_when_requested(monkeypatch):
    monkeypatch.setattr(orchestrator_impl, "ProcessPoolExecutor", _FakePool)

    def fake_wait(futures, timeout=None, return_when=None):
        futures = set(futures)
        done = {future for future in futures if future.done}
        return done, futures - done

    monkeypatch.setattr(orchestrator_impl, "wait", fake_wait)
    statuses = {"run-1": "failed", "run-2": "completed", "run-3": "completed"}
    monkeypatch.setattr(
        orchestrator_impl,
        "execute_run_worker",
        lambda payload: _fake_worker(payload, statuses),
    )

    runs = [_run_context(run_id) for run_id in ("run-1", "run-2", "run-3")]
    requests = [_worker_request_payload(run_id) for run_id in ("run-1", "run-2", "run-3")]
    results = ExecutionService()._execute_runs_in_process_pool(
        runs,
        requests,
        run_workers=1,
        continue_on_failure=True,
    )

    pool = _FakePool.instances[-1]
    assert [payload["run_context"]["run_id"] for _callback, payload, _future in pool.submitted] == [
        "run-1",
        "run-2",
        "run-3",
    ]
    assert [result.status for result in results] == ["failed", "completed", "completed"]


def test_process_pool_cancellation_waits_for_workers_and_cancels_queued_futures(monkeypatch):
    monkeypatch.setattr(orchestrator_impl, "ProcessPoolExecutor", _FakePool)

    def fake_wait(futures, timeout=None, return_when=None):
        futures = set(futures)
        return set(), futures

    monkeypatch.setattr(orchestrator_impl, "wait", fake_wait)
    monkeypatch.setattr(
        orchestrator_impl,
        "execute_run_worker",
        lambda payload: _fake_worker(payload, {"run-1": "completed", "run-2": "completed"}),
    )

    _FakePool.complete_on_submit = False
    service = ExecutionService()

    runs = [_run_context(run_id) for run_id in ("run-1", "run-2")]
    requests = [_worker_request_payload(run_id) for run_id in ("run-1", "run-2")]
    monkeypatch.setattr(service, "cancel_check", lambda: len(_FakePool.instances[-1].submitted) >= 2)

    with pytest.raises(ExecutionCancelledError):
        service._execute_runs_in_process_pool(
            runs,
            requests,
            run_workers=2,
            continue_on_failure=True,
        )

    pool = _FakePool.instances[-1]
    cancel_event = pool.initargs[0]
    assert cancel_event.is_set()
    assert [future.cancelled() for _callback, _payload, future in pool.submitted] == [True, True]
    assert pool.shutdown_calls == [(True, True)]


def test_worker_observes_parent_cancellation_event(monkeypatch, tmp_path):
    captured: dict[str, object] = {}

    class _FakeRunExecutor:
        def execute(self, run_ctx, plan, dag, outdir, continue_on_failure=True):
            return RunExecutionResult(run_id=run_ctx.run_id, status="completed")

    class _FakeService:
        def __init__(self, progress_callback=None, cancel_check=None):
            self.cancel_check = cancel_check
            self.run_executor = _FakeRunExecutor()
            captured["service"] = self

    monkeypatch.setattr("fnirs_flow.execution.service.ExecutionService", _FakeService)
    event = multiprocessing.get_context().Event()
    run_worker.initialize_worker_cancellation(event)
    try:
        payload = RunWorkerRequest(
            run_context=RunContext(run_id="run-1", data_path=str(tmp_path / "run.snirf")).model_dump(mode="json"),
            plan={},
            dag={},
            outdir=str(tmp_path),
        ).model_dump(mode="json")

        response = run_worker.execute_run_worker(payload)
        cancel_check = captured["service"].cancel_check
        assert cancel_check() is False

        event.set()
        assert cancel_check() is True
        assert response["run_id"] == "run-1"
    finally:
        run_worker.initialize_worker_cancellation(None)
