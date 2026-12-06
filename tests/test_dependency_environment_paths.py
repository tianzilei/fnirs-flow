"""Path-safety regressions for dependency environment management."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from fnirs_flow.api.routers import dependencies as dependencies_router
from fnirs_flow.dependencies.environment_manager import EnvironmentManager


def test_environment_paths_stay_within_cache_root(tmp_path):
    manager = EnvironmentManager(cache_root=tmp_path)

    assert manager.get_environment_path("mne-nirs-1.0", "1.0.0") == tmp_path / "mne-nirs-1.0" / "1.0.0"
    assert manager.get_quarantine_path("mne-nirs-1.0", "1.0.0") == (
        tmp_path / ".quarantine" / "mne-nirs-1.0" / "1.0.0"
    )


@pytest.mark.parametrize(
    ("profile_id", "revision"),
    [
        ("..", "victim"),
        ("profile", "../victim"),
        ("profile/other", "revision"),
        ("profile", r"..\victim"),
        ("profile", "/absolute"),
        ("", "revision"),
    ],
)
def test_environment_paths_reject_traversal(tmp_path, profile_id, revision):
    manager = EnvironmentManager(cache_root=tmp_path / "envs")

    with pytest.raises(ValueError):
        manager.get_environment_path(profile_id, revision)
    with pytest.raises(ValueError):
        manager.get_quarantine_path(profile_id, revision)


def test_remove_environment_rejects_traversal_without_deleting(tmp_path):
    manager = EnvironmentManager(cache_root=tmp_path / "envs")
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("keep", encoding="utf-8")

    with pytest.raises(ValueError):
        manager.remove_environment("..", "victim")

    assert marker.read_text(encoding="utf-8") == "keep"


def test_delete_endpoint_maps_invalid_environment_id_to_400(tmp_path):
    manager = EnvironmentManager(cache_root=tmp_path / "envs")

    class _Orchestrator:
        def remove_environment(self, profile_id: str, revision: str) -> bool:
            return manager.remove_environment(profile_id, revision)

    with patch(
        "fnirs_flow.dependencies.installer.get_installation_orchestrator",
        return_value=_Orchestrator(),
    ):
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(dependencies_router.delete_dependency_environment("../../victim"))

    assert exc_info.value.status_code == 400
