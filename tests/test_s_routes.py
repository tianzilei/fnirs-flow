"""Interface errors preserve commit identity and never imply successful compilation or execution."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from fastapi import HTTPException, Response

from fnirs_flow.api.routers import dependencies, execution, history, progress, projects, registry, results
from fnirs_flow.domain.errors import ProjectCreationConflictError, ProjectQuarantineError, ProjectReadOnlyError
from fnirs_flow.history import errors as he
from fnirs_flow.infrastructure.project_store import ProjectStore


def reject(action, status, code=None):
    with pytest.raises(HTTPException) as caught:
        asyncio.run(action)
    assert caught.value.status_code == status
    if code:
        assert caught.value.detail["code"] == code


def test_history_identity_and_conflict_status(tmp_path, monkeypatch):
    repo = ProjectStore(tmp_path)
    pid = repo.create("trial").id
    monkeypatch.setattr(history, "_store", lambda: repo)
    commit = asyncio.run(history.initialize_design_history_endpoint(pid))["commit_id"]
    assert asyncio.run(history.get_design_commit_endpoint(pid, commit))["commit_id"] == commit
    reject(history.get_design_commit_endpoint(pid, "a" * 64), 404)
    reject(history.create_design_commit_endpoint(pid, {"message": "unchanged"}), 409, "NO_CHANGES")
    reject(history.create_design_branch_endpoint(pid, {"name": "bad name!"}), 422, "BRANCH_NAME_INVALID")
    assert asyncio.run(history.create_design_branch_endpoint(pid, {"name": "study"}))
    reject(history.create_design_branch_endpoint(pid, {"name": "study"}), 409, "BRANCH_ALREADY_EXISTS")
    reject(history.rename_design_branch_endpoint(pid, NS(name="study", new_name="bad name!")), 422)
    reject(history.rename_design_branch_endpoint(pid, NS(name="missing", new_name="new")), 404)
    reject(history.delete_design_branch_endpoint(pid, "missing"), 404)
    reject(history.checkout_design_branch_endpoint(pid, {"target": "missing"}), 404)
    assert repo._history_service(pid).store.get_state().head.commit_id == commit


def test_history_failure_context(monkeypatch):
    store = Mock()
    monkeypatch.setattr(history, "_store", lambda: store)
    store.initialize_design_history.side_effect = ValueError("missing")
    reject(history.initialize_design_history_endpoint("gone"), 404)
    store.list_design_commits.side_effect = [he.BranchNotFound(), ValueError("range")]
    for status in (404, 400):
        reject(history.list_design_commits_endpoint("p"), status)
    store.switch_design_branch.side_effect = he.WorktreeDirty()
    reject(history.checkout_design_branch_endpoint("p", {"target": "other"}), 409)
    store.migrate_snapshots_to_history.side_effect = OSError("busy")
    reject(history.migrate_design_history_endpoint("p"), 500, "MIGRATION_FAILED")


@pytest.mark.parametrize(
    "exc,status,code",
    [
        (ProjectQuarantineError(), 409, "QUARANTINED_ATOMS"),
        (ImportError(), 503, "BACKEND_UNAVAILABLE"),
        (RuntimeError(), 500, "EXECUTION_FAILED"),
    ],
)
def test_failed_execution_validation_cannot_launch_worker(monkeypatch, exc, status, code):
    store = Mock()
    store.get_flow.return_value = {}
    monkeypatch.setattr(execution, "_store", lambda: store)
    worker = Mock()
    monkeypatch.setattr(execution, "_jobs", worker)
    monkeypatch.setattr(execution, "_validate_execution", Mock(side_effect=exc))
    reject(execution.execute_endpoint("p"), status, code)
    worker.assert_not_called()


def test_invalid_project_and_filesystem_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(dependencies, "current_store", Mock())
    reject(dependencies.resolve_dependencies_endpoint("bad id!"), 422)
    with pytest.raises(HTTPException) as error, registry._local_atom_errors():
        raise OSError("full")
    assert error.value.status_code == 500
    assert projects._folder_entry(tmp_path / "absent")["has_children"] is False
    req = NS(app=NS(state=NS(settings=NS(allowed_path_roots=(tmp_path,)))))
    for failure, status in [(PermissionError(), 403), (FileNotFoundError(), 422), (OSError("full"), 422)]:
        monkeypatch.setattr(projects, "resolve_authorized_data_root", Mock(side_effect=failure))
        reject(projects.list_local_folders(req, str(tmp_path), False), status)


def test_project_changing_to_read_only_between_check_and_save(monkeypatch):
    store = Mock()
    store.get_created_project.side_effect = ProjectCreationConflictError("version")
    store.save_flow_versioned.side_effect = ProjectReadOnlyError("locked")
    monkeypatch.setattr(projects, "_store", lambda: store)
    monkeypatch.setattr(projects, "assert_project_editable", Mock())
    reject(projects.read_project_creation_receipt("stable"), 409, "PROJECT_CREATION_CONFLICT")
    reject(projects.update_flow("p", NS(flow={}, update_validation=False), Response(), '"1"'), 409, "PROJECT_READ_ONLY")
    monkeypatch.setattr(projects, "_service", lambda: store)
    store.compile.side_effect = [ProjectReadOnlyError("locked"), OSError("full")]
    reject(projects.compile_flow_endpoint("p", 1), 409, "PROJECT_READ_ONLY")
    reject(projects.compile_flow_endpoint("p", 1), 500, "COMPILE_FAILED")


def test_unreadable_results_do_not_describe_a_verified_run(tmp_path, monkeypatch):
    figures = tmp_path / "derivatives" / "group"
    figures.mkdir(parents=True)
    (figures / "plot.svg").write_bytes(b"\xff")
    summary = results._load_project_results(tmp_path, "group", row_limit=5, file_limit=5)
    assert not summary["figures"] and summary["truncated"]
    store = Mock()
    store.get_output_dir.return_value = tmp_path
    (tmp_path / "compiled" / "derivatives").mkdir(parents=True)
    monkeypatch.setattr(results, "_store", lambda: store)
    monkeypatch.setattr(results, "get_import_metadata", lambda *_: dict(read_only=True))
    monkeypatch.setattr(results, "_load_project_results", Mock(side_effect=ValueError("missing")))
    reject(results.project_results_endpoint("p", "methods", 5, 5, None), 409)
    monkeypatch.setattr(results, "_load_formal_results", Mock(side_effect=OSError("broken")))
    reject(results.project_results_endpoint("p", "group", 5, 5, "formal"), 409, "RUN_EVIDENCE_UNREADABLE")


def test_cancelled_progress_is_not_a_completion_event():
    buffer = Mock()
    buffer.read_after.side_effect = asyncio.CancelledError()

    async def read():
        stream = await progress.progress_stream("p", NS(app=NS(state=NS(progress_buffer=buffer))))
        return [message async for message in stream.body_iterator]

    assert asyncio.run(read()) == []
