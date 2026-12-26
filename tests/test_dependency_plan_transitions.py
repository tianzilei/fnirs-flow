"""Drive dependency endpoints with real temporary project transactions and no installations."""

import asyncio
import json

import pytest
from fastapi import HTTPException

from fnirs_flow.api.routers import dependencies as route
from fnirs_flow.dependencies import installer, policies
from fnirs_flow.dependencies.environment_manager import EnvironmentManager
from fnirs_flow.dependencies.models import InstallationTask
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.transaction import ProjectTransaction


def reject(status, request):
    with pytest.raises(HTTPException) as caught:
        asyncio.run(request)
    assert caught.value.status_code == status


def test_project_resolution_and_decisions(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setattr(route, "_store", lambda: store)
    policies_state = policies.InstallPolicyManager()
    monkeypatch.setattr(policies, "get_policy_manager", lambda: policies_state)
    reject(404, route.resolve_dependencies_endpoint("unknown"))
    reject(404, route.get_dependency_plan("missing"))
    reject(404, route.reject_dependency_plan("missing"))
    pid = store.create("first").id
    store.create("no plan")
    reject(404, route.resolve_dependencies_endpoint(pid))

    def put(dag):
        with ProjectTransaction(store, pid, reason="compile") as tx:
            directory = tx.output_dir / "compiled"
            directory.mkdir(exist_ok=True)
            (directory / "plan.json").write_text("{}")
            if dag is not None:
                (directory / "execution_dag.json").write_text(json.dumps(dag))
            tx.commit()

    put(None)
    reject(404, route.resolve_dependencies_endpoint(pid))
    put(dict(atoms=[]))
    resolved = asyncio.run(route.resolve_dependencies_endpoint(pid))
    plan_id = resolved["plan_id"]
    plan = asyncio.run(route.get_dependency_plan(plan_id))
    assert plan["status"] == "satisfied" and plan["flow_id"] == pid
    reject(404, route.get_dependency_plan("not-saved"))
    assert asyncio.run(route.reject_dependency_plan(plan_id))["status"] == "rejected"
    assert not policies_state.is_approved(f"{plan_id}:1")
    assert not asyncio.run(route.record_dependency_plan_approval(plan_id))["installation_started"]
    assert policies_state.is_approved(f"{plan_id}:1")
    assert asyncio.run(route.approve_dependency_plan(plan_id))["status"] == "approval_recorded"
    put(dict(atoms=[dict(atom_id="unknown", dependency_profile_id="unregistered")]))
    updated = asyncio.run(route.resolve_dependencies_endpoint(pid))
    assert updated["revision"] > plan["revision"]
    assert not policies_state.is_approved(f"{plan_id}:1")
    assert not (store.get_output_dir(pid) / "compiled" / "approval_record.json").exists()
    reject(409, route.approve_dependency_plan(plan_id))
    monkeypatch.setattr(route, "_find_plan", lambda k: (plan, pid))
    reject(409, route.reject_dependency_plan(plan_id))


def test_installation_status_and_deletion(tmp_path, monkeypatch):
    manager = EnvironmentManager(tmp_path / "cache")
    service = installer.DependencyInstaller(manager)
    instance = installer.InstallationOrchestrator(manager, service)
    monkeypatch.setattr(installer, "get_installation_orchestrator", lambda: instance)
    reject(404, route.get_installation_status("absent"))
    for key in ["a", "b"]:
        service._tasks[key] = InstallationTask(task_id=key, profile_id="backend", plan_id="p")
    assert asyncio.run(route.get_installation_status("b"))["profile_id"] == "backend"
    assert asyncio.run(route.cancel_installation("a"))["task_id"] == "a"
    reject(404, route.cancel_installation("absent"))
    reject(400, route.delete_dependency_environment("no-revision"))
    reject(404, route.delete_dependency_environment("backend/none"))
    manager.create_environment("backend", "v1")
    assert manager.publish_environment("backend", "v1")
    assert asyncio.run(route.list_dependency_environments())[0]["status"] == "ready"
    assert asyncio.run(route.delete_dependency_environment("backend/v1"))["status"] == "removed"
    assert not asyncio.run(route.list_dependency_environments())
