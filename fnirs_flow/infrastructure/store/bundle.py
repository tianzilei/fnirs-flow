"""Bundle lifecycle: loading, workspace materialization, status, and revision restore."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fnirs_flow.domain.errors import ProjectBundleError
from fnirs_flow.domain.project_flow import assert_project_editable
from fnirs_flow.domain.project_models import ProjectRead
from fnirs_flow.infrastructure.store.access import StoreAccess
from fnirs_flow.infrastructure.transaction import ProjectTransaction, recover_staging_directories

logger = logging.getLogger(__name__)


class ProjectBundleMixin(StoreAccess):
    """Bundle lifecycle: loading, workspace materialization, status, and revision restore."""

    def _load_all(self, *, lazy: bool = True) -> None:
        """Verify bundles and materialize their disposable working copies.

        If lazy=True, only read bundle headers without full extraction.
        If lazy=False, extract and verify all bundles.
        """
        self._projects = self._bundles.load_all(lazy=lazy)
        self._materialized_revisions = {} if lazy else {
            project_id: self._bundles.read_current_revision(project_id) for project_id in self._projects
        }

    def _recover_staging(self) -> None:
        """Clean up leftover staging directories from crashed transactions."""
        staging_root = self._base_dir / ".staging"
        count = recover_staging_directories(staging_root)
        if count:
            logger.info("Recovered %d stale staging directory(ies)", count)

    def ensure_project_loaded(self, project_id: str, *, current_revision: int | None = None) -> bool:
        """Refresh the local workspace under the project lease when it falls behind."""
        if self._find_project(project_id) is None:
            return False
        if current_revision is not None:
            # The caller holds the project lease and read this revision under it.
            return self._materialize_revision(project_id, current_revision)
        active = self.get_active_transaction(project_id)
        if active is not None and active.owns_current_thread():
            return True
        revision = self.read_current_revision(project_id)
        if self._has_materialized_revision(project_id, revision):
            return True
        with self.lock_project(project_id, "materialize_project"):
            return self._materialize_revision(project_id, self.read_current_revision(project_id))

    def _has_materialized_revision(self, project_id: str, revision: int) -> bool:
        return (revision > 0 and self._materialized_revisions.get(project_id) == revision
                and (self._bundles.workspace_path(project_id) / "project.json").is_file())

    def _materialize_revision(self, project_id: str, revision: int) -> bool:
        with self._lock:
            if self._has_materialized_revision(project_id, revision):
                return True
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    workspace = self._bundles.extract_verified(project_id)
                    metadata_path = workspace / "project.json"
                    if not metadata_path.exists():
                        return False
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    if metadata.get("id") != project_id:
                        return False
                    metadata["integrity_status"] = "verified"
                    metadata["last_verified_at"] = datetime.now(timezone.utc).isoformat()
                    metadata["verification_scope"] = "full"
                    metadata["revision"] = revision
                    self._projects[project_id] = metadata
                    self._materialized_revisions[project_id] = revision
                    return True
                except (ProjectBundleError, json.JSONDecodeError, OSError) as exc:
                    last_error = exc
                    if attempt == 0:
                        continue
            logger.warning("Failed to load project '%s': %s", project_id, last_error)
            return False

    def record_committed_metadata(self, project_id: str, metadata: dict[str, Any], revision: int) -> None:
        with self._lock:
            metadata["revision"] = revision
            self._projects[project_id] = metadata
            self._materialized_revisions[project_id] = revision

    def get_package_path(self, project_id: str) -> Path:
        return self._bundles.bundle_path(project_id)

    def extract_committed_project(self, project_id: str, target: Path) -> dict[str, Any]:
        """Extract verified evidence from the canonical bundle."""
        return self._bundles.extract_committed_to(project_id, target)

    def extract_retained_project(self, project_id: str, revision: int, target: Path) -> None:
        """Extract verified evidence from a retained revision."""
        self._bundles.extract_retained_to(project_id, revision, target)

    def get_bundle_status(self, project_id: str) -> dict[str, Any] | None:
        if project_id not in self._projects:
            return None
        bundle = self._bundles.bundle_path(project_id)
        versions = self._bundles.list_versions(project_id)

        busy_op: str | None = None
        lock_owner: str | None = None
        tx = self._active_transactions.get(project_id)
        if tx is not None:
            busy_op = tx._reason
            lock_owner = tx.tx_id

        # Perform actual integrity verification
        integrity_status = "unknown"
        last_verified_at = None
        verification_scope = None
        integrity_error = None
        manifest: dict[str, Any] = {}

        try:
            # Verify bundle integrity
            manifest = self._bundles.verify(bundle, expected_project_id=project_id)
            integrity_status = "verified"
            last_verified_at = datetime.now(timezone.utc).isoformat()
            verification_scope = "full"
        except Exception as e:
            integrity_status = "failed"
            integrity_error = str(e)

        return {
            "project_id": project_id,
            "package_path": str(bundle.resolve()),
            "storage_format": "fnirsflow_bundle",
            "revision": int(manifest.get("revision", 0)),
            "saved_at": manifest.get("saved_at", ""),
            "save_reason": manifest.get("reason", ""),
            "size_bytes": bundle.stat().st_size,
            "integrity_status": integrity_status,
            "last_verified_at": last_verified_at,
            "verification_scope": verification_scope,
            "integrity_error": integrity_error,
            "versions": versions,
            "busy_operation": busy_op,
            "lock_owner": lock_owner,
        }

    def restore_bundle_revision(self, project_id: str, revision: int, *, base_revision: int) -> ProjectRead | None:
        if self._find_project(project_id) is None:
            return None

        with ProjectTransaction(
            self, project_id, reason=f"restored_revision_{revision}", restore_unreadable=True,
            base_revision=base_revision,
        ) as tx:
            assert_project_editable(self, project_id)
            # Extract retained version to staging instead of workspace
            self.extract_retained_project(project_id, revision, tx.staging_dir)
            # Reload in-memory metadata from the extracted version
            meta_path = tx.staging_dir / "project.json"
            if not meta_path.is_file():
                raise ProjectBundleError("Retained revision is missing project.json")
            self._projects[project_id] = json.loads(meta_path.read_text(encoding="utf-8"))
            self._projects[project_id]["flow_version"] = uuid.uuid4().hex
            tx.commit()

        return self.get(project_id)

    def migrate_legacy_bundle(self, project_id: str) -> dict[str, Any]:
        """Upgrade an editable legacy bundle and refresh its project metadata."""
        result = self._bundles.migrate_legacy_bundle(project_id)
        self.ensure_project_loaded(project_id)
        return result

    def get_version_history(self, project_id: str) -> list[dict[str, Any]]:
        """Get version history for a project."""
        if not self.project_exists(project_id):
            return []
        return self._bundles.list_versions(project_id)

    def set_bundle_revision_label(self, project_id: str, revision: int, label: str | None) -> dict[str, Any] | None:
        if not self.project_exists(project_id):
            return None
        with self.lock_project(project_id, "label_bundle_revision"):
            return self._bundles.set_revision_label(project_id, revision, label)
