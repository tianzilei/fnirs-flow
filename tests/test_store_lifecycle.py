"""Golden tests that pin ProjectStore lifecycle behavior before/after refactors."""

from __future__ import annotations

from pathlib import Path

import pytest

from fnirs_flow.infrastructure.project_store import ProjectStore

# Public methods the store facade must keep exposing. New methods may be added;
# removing or renaming one breaks callers in the API, CLI, and application
# layers, so the split into responsibility modules must preserve this set.
PUBLIC_STORE_METHODS = {
    "base_dir",
    "bind_dataset",
    "cancel_debounce",
    "commit_design",
    "commit_project",
    "confirm_draft",
    "create",
    "create_design_branch",
    "create_snapshot",
    "delete_design_branch",
    "discard_draft",
    "edit_project",
    "ensure_project_loaded",
    "extract_committed_project",
    "extract_retained_project",
    "get",
    "get_active_transaction",
    "get_bundle_status",
    "get_committed_output_dir",
    "get_created_project",
    "get_dataset_binding",
    "get_design_diff",
    "get_design_head",
    "get_draft",
    "get_flow",
    "get_flow_state",
    "get_lock_info",
    "get_output_dir",
    "get_package_path",
    "get_project_data_root",
    "get_project_snapshots",
    "get_project_state",
    "get_recommendation_decision",
    "get_run_archive_dir",
    "get_run_package_dir",
    "get_version_history",
    "initialize_design_history",
    "is_design_dirty",
    "list_all",
    "list_dataset_bindings",
    "list_design_branches",
    "list_design_commits",
    "lock_dir",
    "lock_project",
    "lock_run_package",
    "locked",
    "migrate_legacy_bundle",
    "migrate_snapshots_to_history",
    "project_exists",
    "read_committed_execution_jobs",
    "read_committed_output_json",
    "read_committed_outputs",
    "read_current_revision",
    "read_output_json",
    "record_committed_metadata",
    "register_transaction",
    "restore_bundle_revision",
    "runtime_dir",
    "save_draft",
    "save_flow_versioned",
    "save_recommendation_decision",
    "set_project_data_root",
    "switch_design_branch",
    "unbind_dataset",
    "unregister_transaction",
    "update_flow",
    "update_state",
    "workspace_path",
    "write_transaction",
}


def test_public_store_surface_is_preserved() -> None:
    missing = sorted(name for name in PUBLIC_STORE_METHODS if not hasattr(ProjectStore, name))
    assert not missing, f"ProjectStore lost public members: {missing}"


def test_edit_project_rollback_restores_state_and_revision(tmp_path: Path) -> None:
    store = ProjectStore(tmp_path)
    project = store.create("Rollback Project")
    store.update_state(project.id, flow_saved=True)
    before_state = store.get_project_state(project.id)
    before_read = store.get(project.id)
    assert before_read is not None

    with pytest.raises(RuntimeError, match="intentional abort"):
        with store.edit_project(project.id, "test_rollback"):
            store.update_state(project.id, flow_saved=False)
            assert store.get_project_state(project.id)["flow_saved"] is False
            raise RuntimeError("intentional abort")

    assert store.get_project_state(project.id) == before_state
    after_read = store.get(project.id)
    assert after_read is not None
    assert after_read.revision == before_read.revision
    assert store.get_active_transaction(project.id) is None

    # The failed transaction must release its locks and leave the store writable.
    store.update_state(project.id, flow_saved=True)
    assert store.get_project_state(project.id)["flow_saved"] is True


def test_store_startup_recovers_stale_staging_directories(tmp_path: Path) -> None:
    staging = tmp_path / ".staging"
    stale = staging / "stale-project-abc123"
    stale.mkdir(parents=True)
    (stale / "partial.txt").write_text("partial write", encoding="utf-8")

    ProjectStore(tmp_path)

    assert not stale.exists()
