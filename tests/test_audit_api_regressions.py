"""HTTP regressions for remaining audit findings."""

from __future__ import annotations

from fastapi.testclient import TestClient

import fnirs_flow.api.app as api_module
from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore


def _client(tmp_path, monkeypatch) -> TestClient:
    store = ProjectStore(tmp_path)
    monkeypatch.setattr(api_module, "_store", store)
    return TestClient(app)


def test_fork_unknown_and_uncompiled_sources_do_not_leak_projects(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    assert client.post("/api/projects/missing/fork").status_code == 404

    project = client.post("/api/projects", json={"name": "Source"}).json()
    before = len(client.get("/api/projects").json())
    response = client.post(f"/api/projects/{project['id']}/fork")

    assert response.status_code == 409
    assert len(client.get("/api/projects").json()) == before


def test_history_unknown_project_and_uninitialized_actions_return_4xx(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)

    assert client.get("/api/projects/missing/history/commits").status_code == 404
    assert client.post("/api/projects/missing/history/initialize").status_code == 404

    project = client.post("/api/projects", json={"name": "History"}).json()
    project_id = project["id"]
    assert client.get(f"/api/projects/{project_id}/history/commits/deadbeef").status_code == 409
    checkout = client.post(f"/api/projects/{project_id}/history/checkout", json={"target": "main"})
    assert checkout.status_code == 409


def test_discovery_maps_missing_folder_and_invalid_path(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    data_root = tmp_path / "raw"
    data_root.mkdir()
    project = client.post(
        "/api/projects",
        json={"name": "Discovery", "data_root": str(data_root)},
    ).json()
    project_id = project["id"]

    invalid = client.post(
        f"/api/projects/{project_id}/discover-data",
        params={"dataset_id": "project-local-data", "data_path": "../escape"},
    )
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["code"] == "INVALID_DATA_PATH"

    missing = client.post(
        f"/api/projects/{project_id}/discover-data",
        params={"dataset_id": "project-local-data", "data_path": "missing"},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "DATA_FOLDER_NOT_FOUND"


def test_admission_rejects_unhashable_flag_values(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)

    response = client.post(
        "/api/evidence/e1/admission",
        headers={"Idempotency-Key": "admission-1", "X-Actor-ID": "reviewer"},
        json={"object_id": "e1", "payload": {"admitted": []}},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["reason_code"] == "invalid_admission_flag"
