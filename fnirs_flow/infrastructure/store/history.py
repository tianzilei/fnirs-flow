"""FlowVCS design-history operations delegated to the project history service."""

from __future__ import annotations

from typing import Any

from fnirs_flow.domain.project_flow import assert_project_editable
from fnirs_flow.history.errors import WorktreeDirty
from fnirs_flow.history.service import HistoryService
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore
from fnirs_flow.infrastructure.store.access import StoreAccess


class ProjectHistoryMixin(StoreAccess):
    """FlowVCS design-history operations delegated to the project history service."""

    def _history_service(self, project_id: str) -> HistoryService:
        """Use staged history for the owning writer and committed history for readers."""
        self.ensure_project_loaded(project_id)
        active = self.get_active_transaction(project_id)
        workspace = (
            active.staging_dir if active is not None and active.owns_current_thread()
            else self._bundles.workspace_path(project_id)
        )
        return HistoryService(ZipJsonHistoryStore(workspace))

    def initialize_design_history(self, project_id: str) -> str:
        """Initialize design history for a project. Returns root commit_id."""
        with self.edit_project(project_id, "design_history_initialized") as transaction:
            assert_project_editable(self, project_id)
            flow = self._projects[project_id].get("flow", {})
            commit_id = self._history_service(project_id).initialize(flow)
            if transaction is not None:
                transaction.commit()
            return commit_id

    def commit_design(
        self,
        project_id: str,
        message: str = "",
        *,
        reason: str = "manual_design_commit",
    ) -> str:
        """Create a new design commit from the current flow."""
        with self.edit_project(project_id, "design_commit") as transaction:
            assert_project_editable(self, project_id)
            flow = self._projects[project_id].get("flow", {})
            commit_id = self._history_service(project_id).commit(flow, message, reason=reason)
            if transaction is not None:
                transaction.commit()
            return commit_id

    def create_design_branch(self, project_id: str, name: str, from_commit_id: str | None = None) -> dict[str, Any]:
        """Create a new design branch."""
        with self.edit_project(project_id, "design_branch_created") as transaction:
            assert_project_editable(self, project_id)
            branch = self._history_service(project_id).create_branch(name, from_commit_id)
            if transaction is not None:
                transaction.commit()
            return branch.model_dump()

    def delete_design_branch(self, project_id: str, name: str) -> None:
        """Delete a design branch."""
        with self.edit_project(project_id, "design_branch_deleted") as transaction:
            assert_project_editable(self, project_id)
            self._history_service(project_id).delete_branch(name)
            if transaction is not None:
                transaction.commit()

    def rename_design_branch(self, project_id: str, name: str, new_name: str) -> dict[str, Any]:
        """Rename a branch while retaining its tip and active checkout."""
        with self.edit_project(project_id, "design_branch_renamed") as transaction:
            assert_project_editable(self, project_id)
            branch = self._history_service(project_id).rename_branch(name, new_name)
            if transaction is not None:
                transaction.commit()
            return branch.model_dump()

    def list_design_branches(self, project_id: str) -> list[dict[str, Any]]:
        """List all design branches."""
        svc = self._history_service(project_id)
        return [b.model_dump() for b in svc.list_branches()]

    def switch_design_branch(self, project_id: str, target: str) -> dict[str, Any]:
        """Switch to a branch or commit. Returns the target flow."""
        with self.edit_project(project_id, "design_checkout") as transaction:
            assert_project_editable(self, project_id)
            if self.is_design_dirty(project_id):
                raise WorktreeDirty("Commit your current design changes before switching branches.")
            flow = self._history_service(project_id).checkout(target)
            self._replace_flow(project_id, flow)
            if transaction is not None:
                transaction.commit()
            return flow

    def list_design_commits(
        self,
        project_id: str,
        branch: str | None = None,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """List design commits."""
        svc = self._history_service(project_id)
        return [c.model_dump() for c in svc.list_commits(branch, limit=limit, offset=offset)]

    def get_design_diff(self, project_id: str, from_commit: str, to_commit: str) -> dict[str, Any]:
        """Get structured diff between two design commits."""
        svc = self._history_service(project_id)
        return svc.diff(from_commit, to_commit).model_dump()

    def is_design_dirty(self, project_id: str) -> bool:
        """Check if the current flow differs from design HEAD."""
        self.ensure_project_loaded(project_id)
        flow = self._projects[project_id].get("flow", {})
        svc = self._history_service(project_id)
        if not svc.store.is_initialized():
            return False
        return svc.check_dirty(flow)

    def get_design_head(self, project_id: str) -> dict[str, Any] | None:
        """Get the HEAD design commit info."""
        svc = self._history_service(project_id)
        if not svc.store.is_initialized():
            return None
        return svc.get_head_commit().model_dump()

    def migrate_snapshots_to_history(self, project_id: str) -> dict[str, Any]:
        """Import legacy snapshots into design history. Returns migration report."""
        from fnirs_flow.history.migration import migrate_snapshots_to_history

        with self.edit_project(project_id, "history_migration") as transaction:
            assert_project_editable(self, project_id)
            proj = self._projects[project_id]
            snapshots = proj.get("snapshots", [])
            current_flow = proj.get("flow", {})
            svc = self._history_service(project_id)
            if not svc.store.is_initialized():
                svc.initialize(current_flow)
            report = migrate_snapshots_to_history(svc, snapshots, current_flow=current_flow)
            if transaction is not None and report.success:
                transaction.commit()
            return report.model_dump()
