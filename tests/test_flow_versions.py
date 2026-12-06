"""Conditional editor saves preserve drafts and serialize concurrent writers."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.application.errors import FlowVersionConflictError
from fnirs_flow.application.project_use_cases import ProjectStore


def test_flow_http_requires_read_version_and_rejects_stale_save(monkeypatch, tmp_path):
    import fnirs_flow.api.app as api_module

    store = ProjectStore(tmp_path)
    monkeypatch.setattr(api_module, "_store", store)
    project = store.create("editors")
    url = f"/api/projects/{project.id}/flow"
    client = TestClient(app)
    read = client.get(url)
    token = read.headers["etag"]
    assert client.put(url, json={"flow": {"name": "missing version"}}).status_code == 428
    first = client.put(url, headers={"If-Match": token}, json={"flow": {"name": "first edit"}})
    assert first.status_code == 200
    assert first.headers["etag"] != token
    stale = client.put(url, headers={"If-Match": token}, json={"flow": {"description": "stale edit"}})
    assert stale.status_code == 409
    assert stale.json()["code"] == "FLOW_VERSION_CONFLICT"
    assert client.get(url).json()["name"] == "first edit"
    store.update_state(project.id, unrelated_progress=True)
    assert client.get(url).headers["etag"] == first.headers["etag"]


def test_concurrent_store_instances_accept_only_one_editor(tmp_path):
    first = ProjectStore(tmp_path)
    project = first.create("concurrent")
    second = ProjectStore(tmp_path)
    token = first.get_flow_state(project.id)[1]

    def save(store, name):
        try:
            return store.save_flow_versioned(project.id, {"name": name}, token)
        except FlowVersionConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda pair: save(*pair), [(first, "one"), (second, "two")]))
    assert sum(result is not None for result in results) == 1
    restarted = ProjectStore(tmp_path)
    flow, saved_version = restarted.get_flow_state(project.id)
    assert flow["name"] in {"one", "two"}
    assert saved_version in results


def test_conditional_save_failure_keeps_saved_flow_and_token(monkeypatch, tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("rollback")
    before = store.get_flow_state(project.id)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store._bundles, "save_from_staging", fail)
    with pytest.raises(OSError, match="disk full"):
        store.save_flow_versioned(project.id, {"name": "uncommitted"}, before[1])
    assert store.get_flow_state(project.id) == before
    assert store.get_flow(project.id) == before[0]


def test_internal_flow_changes_invalidate_editor_token(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("internal write")
    token = store.get_flow_state(project.id)[1]
    store.update_flow(project.id, {"name": "internal"})
    with pytest.raises(FlowVersionConflictError):
        store.save_flow_versioned(project.id, {"name": "stale"}, token)


def test_flow_editor_migrates_legacy_project_on_read_and_preserves_quarantine(monkeypatch, tmp_path):
    import fnirs_flow.api.app as api_module

    store = ProjectStore(tmp_path)
    project = store.create("historical")
    legacy = {
        "schema_version": "0.2.0",
        "flow_id": "historical",
        "nodes": [
            {
                "id": "glm",
                "type": "first_level_glm",
                "category": "analysis",
                "position": {"x": 0, "y": 0},
                "config": {"noise_model": "ar1"},
                "status": "quarantined",
                "security_status": "trusted",
                "readiness_status": "ready",
            },
        ],
        "edges": [],
    }
    with store.edit_project(project.id, "historical_fixture") as tx:
        store._replace_flow(project.id, legacy)
        tx.commit()

    restarted = ProjectStore(tmp_path)
    monkeypatch.setattr(api_module, "_store", restarted)
    client = TestClient(app)
    url = f"/api/projects/{project.id}/flow"
    read = client.get(url)
    assert read.status_code == 200
    canonical = read.json()
    assert "nodes" not in canonical
    atom = canonical["flow_atoms"][0]
    assert atom["readiness_status"] == "ready"
    assert atom["security_status"] == "quarantined"
    assert atom["config"]["noise_model"] == "ols"
    assert restarted._read_committed_metadata(project.id)["flow"] == legacy

    canonical["schema_version"] = "0.4.0"
    saved = client.put(url, headers={"If-Match": read.headers["etag"]}, json={"flow": canonical})
    assert saved.status_code == 200
    assert restarted._read_committed_metadata(project.id)["flow"] == canonical
