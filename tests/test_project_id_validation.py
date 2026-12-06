"""Project ID path-safety regressions."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import fnirs_flow.api.app as api_module
from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore
from fnirs_flow.infrastructure.project_bundle import ProjectBundleManager, validate_project_id


def test_validate_project_id_accepts_uuid_style_ids():
    assert validate_project_id("abc123def456") == "abc123def456"


@pytest.mark.parametrize("project_id", ["../outside", "..", ".", "a/b", r"a\b", "", "-leading", "a" * 65])
def test_validate_project_id_rejects_unsafe_components(project_id):
    with pytest.raises(ValueError):
        validate_project_id(project_id)


def test_bundle_manager_rejects_traversal_project_ids(tmp_path):
    manager = ProjectBundleManager(tmp_path)

    with pytest.raises(ValueError):
        manager.workspace_path("../../outside")
    with pytest.raises(ValueError):
        manager.bundle_path("../outside")


@pytest.fixture
def stored_client(tmp_path):
    store = ProjectStore(tmp_path)
    with patch.object(api_module, "_store", store):
        yield TestClient(app), tmp_path


def test_dependency_resolution_rejects_traversal_without_touching_disk(stored_client):
    client, base = stored_client

    response = client.post("/api/dependencies/resolve", params={"project_id": "../../outside"})

    assert response.status_code == 422
    assert not list(base.parent.glob("outside*"))


def test_dependency_resolution_returns_404_for_unknown_project(stored_client):
    client, _ = stored_client

    response = client.post("/api/dependencies/resolve", params={"project_id": "missing00000"})

    assert response.status_code == 404
