"""HTTP status regressions for design-history endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

import fnirs_flow.api.app as api_module
from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore


def _client(tmp_path, monkeypatch) -> tuple[TestClient, str]:
    store = ProjectStore(tmp_path)
    monkeypatch.setattr(api_module, "_store", store)
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "History API"})
    assert created.status_code in {200, 201}, created.text
    return client, created.json()["id"]


def test_uninitialized_history_returns_409(tmp_path, monkeypatch):
    client, project_id = _client(tmp_path, monkeypatch)

    commits = client.get(f"/api/projects/{project_id}/history/commits")
    commit = client.post(f"/api/projects/{project_id}/history/commits", json={"message": "x"})

    assert commits.status_code == 409
    assert commit.status_code == 409


def test_deleting_the_checked_out_branch_returns_409(tmp_path, monkeypatch):
    client, project_id = _client(tmp_path, monkeypatch)
    assert client.post(f"/api/projects/{project_id}/history/initialize").status_code == 200

    response = client.delete(f"/api/projects/{project_id}/history/branches/main")

    assert response.status_code == 409
