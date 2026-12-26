"""Receipt recovery must prefer a verified commit over an old disposable workspace."""

import asyncio
import json
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock

import pytest

from fnirs_flow.api import error_responses as responses
from fnirs_flow.api import jobs, middleware
from fnirs_flow.domain.errors import (
    ProjectBundleError,
    ProjectBusyError,
    ProjectLockTimeoutError,
    ProjectTransactionError,
)
from tests.test_api_job_publication import make, manager, scope  # noqa: F401


@pytest.mark.parametrize(
    "call,exc,status,code",
    [
        (responses.project_busy_handler, ProjectBusyError("writing", "owner"), 409, "PROJECT_BUSY"),
        (responses.lock_timeout_handler, ProjectLockTimeoutError("p", 1), 408, "PROJECT_LOCK_TIMEOUT"),
        (responses.transaction_error_handler, ProjectTransactionError("busy"), 500, "PROJECT_TRANSACTION_FAILED"),
    ],
)
def test_project_write_errors_have_non_success_responses(call, exc, status, code):
    reply = asyncio.run(call(None, exc))
    assert reply.status_code == status and json.loads(reply.body)["code"] == code


def test_invalid_host_does_not_reach_project_reads():
    assert not middleware.validate_cors_origin("http://[")
    downstream, send = AsyncMock(), AsyncMock()
    local = middleware.LocalOnlyWithoutAPIKeyMiddleware(downstream, api_key="")
    request = dict(
        type="http",
        method="GET",
        headers=[(b"host", b"[")],
        path="/api/projects",
        client=("127.0.0.1", 80),
        query_string=b"",
    )
    asyncio.run(local(request, AsyncMock(), send))
    downstream.assert_not_called()
    assert send.await_args_list[0].args[0]["status"] == 403


def test_startup_with_existing_registry(monkeypatch, manager):  # noqa: F811
    import fnirs_flow.api.app as app
    from fnirs_flow.api import concurrency
    from fnirs_flow.registry import methodatom_library

    instance, _ = manager
    monkeypatch.setattr(app, "get_store", lambda: instance.store)
    monkeypatch.setattr(methodatom_library, "write_runtime_state", Mock())
    lookup = Mock(side_effect=ValueError("already initialized"))
    monkeypatch.setattr(concurrency, "get_lock_registry", lookup)

    async def run():
        async with app.lifespan(app.app):
            lookup.assert_called_once_with(lock_dir=instance.store.lock_dir)

    asyncio.run(run())


def test_untrusted_workspace_never_substitutes_for_a_corrupt_formal_receipt(manager, monkeypatch):  # noqa: F811
    instance, pid = manager
    output = instance.store.get_committed_output_dir(pid) / "attempts"
    for directory in [output, instance._preview_root(pid)]:
        path = directory / "broken" / "job.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{")
    local = output / "job" / "job.json"
    local.parent.mkdir(exist_ok=True)
    local.write_text(make(pid).model_dump_json())
    monkeypatch.setattr(
        instance.store,
        "read_committed_execution_jobs",
        Mock(side_effect=[ProjectBundleError("damaged"), {"job": b"{"}]),
    )
    assert not instance._read_project_jobs(pid)
    assert not instance._read_project_jobs(pid)


def test_previews_release_lease_on_failure(manager, monkeypatch):  # noqa: F811
    instance, pid = manager
    lease = Mock()
    monkeypatch.setattr(instance, "_try_own_preview", lambda *_: lease)
    monkeypatch.setattr(instance, "_write_job", Mock(side_effect=OSError("full")))
    with pytest.raises(OSError, match="full"):
        instance.create(pid, preview_scope=scope())
    lease.close.assert_called_once()
    assert not instance._jobs
    bad = {"relative_path": "../invalid"}
    assert jobs._canonicalize_artifact_paths(Path("."), "attempts", bad, archived=False) == bad


def test_formal_worker_failure_has_no_result(manager, monkeypatch, caplog):  # noqa: F811
    instance, pid = manager
    key = (pid, "job")
    instance._remember(make(pid))
    monkeypatch.setattr(instance, "_run_formal", Mock(side_effect=OSError("full")))
    instance._run(key)
    item = instance._jobs[key]
    assert item.status == "failed" and item.result is None
    monkeypatch.setattr(Path, "unlink", Mock(side_effect=OSError("busy")))
    instance._clear_cancel_marker(key)
    assert "Could not clean up cancellation" in caplog.text


def test_transient_project_lock_does_not_lose_cancellation(manager, monkeypatch):  # noqa: F811
    instance, pid = manager
    item = make(pid)
    key = (pid, "job")
    instance._remember(item)
    instance._persist(item)
    stop = Event()
    stop.set()
    transaction = jobs.ProjectTransaction(instance.store, pid, "execute_job")
    monkeypatch.setattr(jobs, "ProjectTransaction", Mock(side_effect=[ProjectLockTimeoutError(pid, 1), transaction]))
    result = instance._run_formal(key, item, stop, Mock(), recovering=True)
    assert result.status == "cancelled" and result.result is None


@pytest.mark.parametrize("preview", [True, False])
@pytest.mark.parametrize("counts", [None, (2, 1, 1), (2, 1, 0), (0, 0, 0)])
def test_persisted_success_requires_all_recordings(preview, counts):
    item = make("p", "completed")
    if counts:
        total, ok, fail = counts
        item.result = jobs.ExecuteResult(attempt_id="job", total_runs=total, successful=ok, failed=fail)
    payload = item.model_dump(mode="json")
    if preview:
        payload["preview_scope"] = scope().model_dump(mode="json")
    with pytest.raises(ValueError, match="Completed job|Execution totals"):
        jobs.ExecutionJobManager._parse_job("p", "job", json.dumps(payload).encode(), preview=preview)


def test_deep_learning_without_torch_requires_installation(monkeypatch):
    from fnirs_flow.api.routers import registry

    exists = registry.module_exists
    monkeypatch.setattr(registry, "module_exists", lambda name: False if name == "torch" else exists(name))
    rows = asyncio.run(registry.list_atom_templates())
    contracts = [row["operation_contract"] or {} for row in rows]
    learned = [c["environment_status"] for c in contracts if c.get("execution_route") == "deep_learning"]
    assert learned and set(learned) == {"needs_dependencies"}
