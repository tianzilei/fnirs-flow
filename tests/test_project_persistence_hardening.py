"""Persistence and staging-recovery regressions for project bundles."""

from __future__ import annotations

import os
import time

import pytest

from fnirs_flow.application.project_use_cases import ProjectStore
from fnirs_flow.infrastructure.transaction import recover_staging_directories


def test_staging_recovery_skips_a_live_lock(tmp_path):
    staging_root = tmp_path / ".staging"
    lock_dir = tmp_path / ".locks"
    staging_root.mkdir()
    lock_dir.mkdir()
    staging = staging_root / "proj0001-0123456789"
    staging.mkdir()
    lock = lock_dir / "proj0001.lock"
    lock.write_text("{}", encoding="utf-8")

    assert recover_staging_directories(staging_root) == 0
    assert staging.exists()

    old = time.time() - 3600
    os.utime(lock, (old, old))
    assert recover_staging_directories(staging_root) == 1
    assert not staging.exists()


def test_staging_recovery_removes_unlocked_leftovers(tmp_path):
    staging_root = tmp_path / ".staging"
    staging_root.mkdir()
    leftover = staging_root / "proj0002-abcdef0123"
    leftover.mkdir()

    assert recover_staging_directories(staging_root) == 1
    assert not leftover.exists()


def test_design_branches_survive_a_restart(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Branches")
    assert store.update_flow(project.id, {"flow_id": "f1", "nodes": [], "edges": []})
    store.initialize_design_history(project.id)
    store.create_design_branch(project.id, "feature-x")

    reopened = ProjectStore(tmp_path)

    assert "feature-x" in {branch["name"] for branch in reopened.list_design_branches(project.id)}


def test_failed_restore_does_not_poison_in_memory_state(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    project = store.create("Restore")
    assert store.update_flow(project.id, {"flow_id": "f1", "nodes": [], "edges": []})
    store.update_flow(project.id, {"flow_id": "f2", "nodes": [], "edges": []})
    saved_flow = store.get_flow(project.id)

    def _fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store._bundles, "save_from_staging", _fail)
    with pytest.raises(OSError):
        store.restore_bundle_revision(project.id, 1)

    assert store.get_flow(project.id) == saved_flow
