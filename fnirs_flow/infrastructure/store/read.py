"""Read-side project access: summaries, Flows, outputs, bindings, and cached state."""

from __future__ import annotations

import json
import logging
import re
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any, cast
from zipfile import BadZipFile

from fnirs_flow.domain.errors import ProjectBundleError
from fnirs_flow.domain.project_flow import DATA_WORKSPACE_FILE
from fnirs_flow.domain.project_models import ProjectRead
from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path
from fnirs_flow.infrastructure.portability import normalize_project_relative_path
from fnirs_flow.infrastructure.store.access import StoreAccess
from fnirs_flow.infrastructure.uri import URIBindingStore

logger = logging.getLogger(__name__)

class ProjectReadMixin(StoreAccess):
    """Read-side project access: summaries, Flows, outputs, bindings, and cached state."""

    def _project_bindings(self, project_id: str) -> URIBindingStore:
        if project_id not in self._projects or not re.fullmatch(r"[A-Za-z0-9_-]+", project_id):
            raise KeyError(project_id)
        return URIBindingStore(self._base_dir / ".dataset_bindings" / project_id)

    def _active_workspace_settings(self, project_id: str) -> dict[str, Any]:
        path = self.get_output_dir(project_id) / "compiled" / DATA_WORKSPACE_FILE
        try:
            settings = json.loads(path.read_text(encoding="utf-8"))
            return settings if isinstance(settings, dict) else {}
        except (OSError, ValueError):
            return {}

    def get_dataset_binding(
        self, dataset_id: str, *, project_id: str | None = None, legacy_fallback: bool = True,
        workspace_settings: dict[str, Any] | None = None,
    ) -> Path | None:
        """Resolve the saved revision's dataset folder, then legacy bindings."""
        if project_id:
            bindings = self._project_bindings(project_id)
            if workspace_settings is None:
                workspace_settings = self._active_workspace_settings(project_id)
            if isinstance(workspace_settings, dict) and workspace_settings.get("dataset_id") == dataset_id:
                key = str(workspace_settings.get("binding_key") or "")
                if re.fullmatch(r"workspace-[0-9a-f]{64}", key) and bindings.has_binding(key):
                    return bindings.get_binding(key)
                root = self.get_project_data_root(project_id)
                path = workspace_settings.get("dataset_path")
                if root and isinstance(path, str):
                    try:
                        relative = normalize_project_relative_path(path, allow_empty=True)
                        base = Path(root).resolve()
                        candidate = (base / relative).resolve()
                    except (OSError, ValueError):
                        return None
                    return candidate if candidate.is_relative_to(base) and candidate.is_dir() else None
                if key:
                    # Another revision or project can reuse this dataset name.
                    return None
            if bindings.has_binding(dataset_id) or not legacy_fallback:
                return bindings.get_binding(dataset_id)
        return self._uri_bindings.get_binding(dataset_id)

    def list_dataset_bindings(self, *, project_id: str | None = None) -> dict[str, Path]:
        bindings = self._uri_bindings.list_bindings()
        if project_id in self._projects:
            assert project_id is not None
            bindings.update({
                key: path for key, path in self._project_bindings(project_id).list_bindings().items()
                if not re.fullmatch(r"workspace-[0-9a-f]{64}", key)
            })
            settings = self._active_workspace_settings(project_id)
            dataset_id = settings.get("dataset_id")
            if isinstance(dataset_id, str) and dataset_id:
                selected = self.get_dataset_binding(dataset_id, project_id=project_id, workspace_settings=settings)
                if selected is not None:
                    bindings[dataset_id] = selected
                else:
                    bindings.pop(dataset_id, None)
        return bindings

    def get_project_data_root(self, project_id: str) -> str:
        """Get the machine-local default data root for a project."""
        return self._project_data_roots.get(project_id)

    def _project_read(self, project_id: str, *, verify_bundle: bool) -> ProjectRead | None:
        proj = self._find_project(project_id)
        if proj is None:
            return None
        bundle_path = self._bundles.bundle_path(project_id)
        manifest: dict[str, Any] = {
            "revision": proj.get("revision", 0),
            "saved_at": proj.get("last_verified_at"),
        }

        busy_op: str | None = None
        tx = self._active_transactions.get(project_id)
        if tx is not None:
            busy_op = tx._reason

        integrity_status = str(proj.get("integrity_status", "unknown"))
        last_verified_at = proj.get("last_verified_at")
        verification_scope = proj.get("verification_scope", "header")
        integrity_error = proj.get("integrity_error")

        if verify_bundle and bundle_path.exists():
            try:
                manifest = self._bundles.verify(bundle_path, expected_project_id=project_id)
                integrity_status = "verified"
                last_verified_at = datetime.now(timezone.utc).isoformat()
                verification_scope = "full"
                integrity_error = None
            except (ProjectBundleError, OSError) as exc:
                integrity_status = "failed"
                last_verified_at = datetime.now(timezone.utc).isoformat()
                verification_scope = "full"
                integrity_error = str(exc)

            proj["revision"] = int(manifest.get("revision", proj.get("revision", 0)))
            proj["integrity_status"] = integrity_status
            proj["last_verified_at"] = last_verified_at
            proj["verification_scope"] = verification_scope
            if integrity_error is None:
                proj.pop("integrity_error", None)
            else:
                proj["integrity_error"] = integrity_error

        return ProjectRead(
            id=proj["id"],
            name=proj["name"],
            description=proj["description"],
            data_root=self.get_project_data_root(project_id),
            flow_id=proj.get("flow", {}).get("flow_id", ""),
            package_path=str(bundle_path.resolve()),
            revision=int(manifest.get("revision", 0)),
            integrity_status=integrity_status,
            last_verified_at=last_verified_at,
            verification_scope=verification_scope,
            integrity_error=integrity_error,
            busy_operation=busy_op,
        )

    def get(self, project_id: str) -> ProjectRead | None:
        """Return a project after fully verifying its canonical bundle."""
        return self._project_read(project_id, verify_bundle=True)

    def list_all(self) -> list[ProjectRead]:
        """List projects from bounded cached headers without extracting or hashing payloads."""
        with self._lock:
            for project_id in self._bundles.list_project_ids():
                self._find_project(project_id)
            project_ids = tuple(self._projects)
        return [
            project
            for project_id in project_ids
            if (project := self._project_read(project_id, verify_bundle=False)) is not None
        ]

    def get_flow(self, project_id: str) -> dict[str, Any] | None:
        from fnirs_flow.domain.project_flow import normalize_stored_flow

        if not self.ensure_project_loaded(project_id):
            return None
        proj = self._projects.get(project_id)
        if proj is None:
            return None
        result: dict[str, Any] = proj.get("flow", {})
        return normalize_stored_flow(result)

    def read_output_json(self, project_id: str, name: Path) -> dict[str, Any] | None:
        """Read an output from the caller's staged version or from committed evidence."""
        transaction = self.get_active_transaction(project_id)
        if transaction is not None and transaction.owns_current_thread():
            relative = normalize_project_relative_path(name.as_posix(), label="Output filename")
            path = transaction.output_dir / relative
            if not path.is_file():
                return None
            return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
        return self.read_committed_output_json(project_id, name)

    def read_committed_output_json(self, project_id: str, name: Path) -> dict[str, Any] | None:
        """Read a verified output from the canonical bundle even during an edit."""
        relative = normalize_project_relative_path(name.as_posix(), label="Output filename")
        return self._bundles.read_committed_json(project_id, f"outputs/{relative}")

    def read_committed_outputs(
        self, project_id: str, directory: str, filenames: tuple[str, ...], *, allow_missing: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str]] | None:
        """Read metadata, output JSON, and a directory listing from one bundle revision."""
        output_dir = PurePosixPath("outputs", directory)
        try:
            package = self.get_package_path(project_id)
            with self._bundles.open_verified(package, expected_project_id=project_id) as (bundle, _):
                metadata = json.loads(bundle.read("project.json"))
                output_files = sorted(
                    path.name for entry in bundle.infolist()
                    if not entry.is_dir() and (path := PurePosixPath(entry.filename)).parent == output_dir
                    and not is_macos_metadata_path(path.name)
                )
                outputs = {
                    name: json.loads(bundle.read((output_dir / name).as_posix()))
                    for name in filenames if not allow_missing or name in output_files
                }
        except (ProjectBundleError, BadZipFile, KeyError, ValueError, OSError):
            return None
        return metadata, outputs, output_files

    def get_flow_state(self, project_id: str) -> tuple[dict[str, Any], str] | None:
        """Read a Flow and its editor token from the same committed metadata."""
        from fnirs_flow.domain.project_flow import normalize_stored_flow

        metadata = self._read_committed_metadata(project_id)
        if metadata is None:
            return None
        flow = metadata.get("flow", {})
        return (normalize_stored_flow(flow) if flow else {}), str(metadata.get("flow_version", "legacy"))

    def get_saved_flow_validation(self, project_id: str) -> tuple[str, dict[str, Any] | None] | None:
        """Read the report and its Flow version from the same committed metadata."""
        metadata = self._read_committed_metadata(project_id)
        if metadata is None:
            return None
        return str(metadata.get("flow_version", "legacy")), (metadata.get("state") or {}).get("validation_result")

    def _read_committed_metadata(self, project_id: str) -> dict[str, Any] | None:
        try:
            return self._bundles.read_project_metadata(project_id)
        except ProjectBundleError as exc:
            logger.warning("Failed to read the committed project '%s': %s", project_id, exc)
            return None

    def get_draft_source(self, project_id: str) -> tuple[dict[str, Any], str, int, str] | None:
        """Read the saved Flow and dataset hint for a guarded draft write."""
        from fnirs_flow.domain.project_flow import normalize_stored_flow

        # Read the revision first. Any publication between the two reads
        # invalidates this draft's later compare-and-save.
        revision = self.read_current_revision(project_id)
        metadata = self._read_committed_metadata(project_id)
        if metadata is None:
            return None
        return (
            normalize_stored_flow(metadata.get("flow", {})),
            str(metadata.get("flow_version", "legacy")),
            revision,
            str(metadata.get("state", {}).get("dataset_id", "")),
        )

    def get_project_state(self, project_id: str) -> dict[str, Any]:
        """Return a copy of the loaded project workflow state."""
        with self._lock:
            return dict(self._projects.get(project_id, {}).get("state", {}))

    def get_draft(self, project_id: str) -> dict[str, Any] | None:
        """Return the pending draft flow, or None if no draft exists."""
        proj = self._read_committed_metadata(project_id)
        if proj is None:
            return None
        return proj.get("pending_draft")

    def get_created_project(self, creation_key: str) -> ProjectRead | None:
        """Resolve a creation key only after the canonical project was published."""
        receipt = self._creation_receipt_path(sha256(creation_key.encode()).hexdigest())
        if not receipt.is_file():
            return None
        reservation = json.loads(receipt.read_text(encoding="utf-8"))
        project_id = reservation["project_id"]
        if not self._bundles.bundle_path(project_id).is_file():
            return None
        return self._verified_created_project(project_id, reservation["request_sha256"])

    def get_project_snapshots(self, project_id: str) -> list[dict[str, Any]]:
        """Return detached snapshot records in creation order."""
        if not self.ensure_project_loaded(project_id):
            return []
        with self._lock:
            return cast(
                list[dict[str, Any]],
                json.loads(json.dumps(self._projects[project_id].get("snapshots", []))),
            )

    def get_output_dir(self, project_id: str) -> Path:
        tx = self._active_transactions.get(project_id)
        if tx is not None and tx.owns_current_thread():
            return tx.output_dir
        return self.get_committed_output_dir(project_id)

    def get_committed_output_dir(self, project_id: str) -> Path:
        return self._bundles.workspace_path(project_id) / "outputs"

    def get_run_package_dir(self, project_id: str) -> Path:
        """Store formal packages outside the replaceable project workspace."""
        return self._base_dir / ".run_exports" / project_id

    def get_run_archive_dir(self) -> Path:
        """Locate immutable run archives independently of a project's workspace."""
        return self._base_dir / ".run_archives"

    def get_recommendation_decision(self, project_id: str, decision_id: str | None = None) -> dict[str, Any] | None:
        """Return the stored decision record as JSON; callers validate it."""
        if not self.ensure_project_loaded(project_id):
            return None
        project = self._projects[project_id]
        target = decision_id or project.get("current_recommendation_decision_id")
        for raw in project.get("recommendation_decisions", []):
            if raw.get("decision_id") == target:
                return deepcopy(dict(raw))
        return None

    def get_lock_info(self, project_id: str) -> dict[str, Any]:
        """Return the current lock status for a project."""
        return get_lock_registry(self._base_dir / ".locks").get_lock_info(project_id)
