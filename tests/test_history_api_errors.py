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


def test_rename_branch_preserves_head_and_accepts_slash_names(tmp_path, monkeypatch):
    client, project_id = _client(tmp_path, monkeypatch)
    history = f"/api/projects/{project_id}/history"
    commit_id = client.post(f"{history}/initialize").json()["commit_id"]
    branches = f"{history}/branches"
    assert client.post(branches, json={"name": "control"}).status_code == 200
    assert client.patch(branches, json={"name": "main", "new_name": "control"}).status_code == 409

    response = client.patch(branches, json={"name": "main", "new_name": "feature/preprocessing"})
    assert response.status_code == 200
    assert response.json() == {"name": "feature/preprocessing", "commit_id": commit_id, "is_current": True}

    monkeypatch.setattr(api_module, "_store", ProjectStore(tmp_path))
    assert client.get(history).json()["head"]["commit_id"] == commit_id
    log = client.get(f"{history}/commits", params={"branch": "feature/preprocessing"})
    assert [commit["commit_id"] for commit in log.json()] == [commit_id]
    assert client.post(f"{history}/checkout", json={"target": "control"}).status_code == 200
    assert client.delete(f"{branches}/feature%2Fpreprocessing").status_code == 200


def test_read_only_import_rejects_history_mutations(tmp_path, monkeypatch):
    client, project_id = _client(tmp_path, monkeypatch)
    with api_module._store.edit_project(project_id, "import") as transaction:
        assert transaction is not None
        (transaction.output_dir / "import_metadata.json").write_text('{"read_only": true}', encoding="utf-8")
        transaction.commit()
    history = f"/api/projects/{project_id}/history"

    assert client.get(history).status_code == 200
    responses = [
        client.post(f"{history}/initialize"),
        client.post(f"{history}/migrate"),
        client.post(f"{history}/commits", json={"message": "edit"}),
        client.patch(f"{history}/branches", json={"name": "main", "new_name": "draft"}),
        client.delete(f"{history}/branches/main"),
    ]
    assert all(response.status_code == 409 for response in responses)
    assert all(response.json()["detail"]["code"] == "PROJECT_READ_ONLY" for response in responses)
