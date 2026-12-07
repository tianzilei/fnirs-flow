"""Bundle-backed project storage and transaction coordination."""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any, cast
from zipfile import BadZipFile, ZipFile

from fnirs_flow.application.errors import (
    FlowVersionConflictError,
    ProjectCreationConflictError,
    ProjectDescriptionNotPortableError,
    ProjectRevisionConflictError,
    ProjectTransactionError,
)
from fnirs_flow.application.models import ProjectRead, ProjectSnapshot
from fnirs_flow.history.service import HistoryService
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore
from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path
from fnirs_flow.infrastructure.portability import contains_absolute_local_path, normalize_project_relative_path
from fnirs_flow.infrastructure.project_bundle import ProjectBundleError, ProjectBundleManager
from fnirs_flow.infrastructure.project_data_roots import ProjectDataRootStore
from fnirs_flow.infrastructure.transaction import ProjectTransaction, recover_staging_directories
from fnirs_flow.infrastructure.uri import URIBindingStore

logger = logging.getLogger(__name__)


class ProjectStore:
    """Persistent project store backed by canonical single-file bundles."""

    def __init__(self, base_dir: Path, *, bundle_retention: int = 10):
        self._base_dir = Path(base_dir)
        self._bundles = ProjectBundleManager(
            self._base_dir,
            retained_versions=bundle_retention,
        )
        self._projects: dict[str, dict[str, Any]] = {}
        self._materialized_revisions: dict[str, int] = {}
        self._lock = threading.RLock()
        self._active_transactions: dict[str, ProjectTransaction] = {}
        self._uri_bindings = URIBindingStore(self._base_dir)
        self._project_data_roots = ProjectDataRootStore(self._base_dir)
        self._debounce_timers: dict[str, threading.Timer] = {}
        self._debounce_delay: float = 1.0  # 1 second debounce
        self._load_all()
        self._recover_staging()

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

    def _find_project(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            project = self._projects.get(project_id)
            if project is None:
                project = self._bundles.read_project_summary(project_id)
                if project is not None:
                    self._projects[project_id] = project
            return project

    def project_exists(self, project_id: str) -> bool:
        """Check for a project without materializing its workspace."""
        return self._find_project(project_id) is not None

    def read_current_revision(self, project_id: str) -> int:
        """Return the revision of the canonical bundle."""
        return self._bundles.read_current_revision(project_id)

    def lock_project(self, project_id: str, operation: str) -> AbstractContextManager[None]:
        """Keep the workspace stable, reusing a lease held by this thread."""
        registry = get_lock_registry(self._base_dir / ".locks")
        if registry.owns_write_lock(project_id):
            return nullcontext()
        return registry.write_lock(project_id, operation)

    def lock_run_package(self, project_id: str) -> AbstractContextManager[None]:
        """Serialize formal package publication independently of the workspace."""
        registry = get_lock_registry(self._base_dir / ".locks" / "run-exports")
        return registry.write_lock(project_id, "publish_run_package")

    def _persist(self, project_id: str, *, reason: str = "metadata_updated") -> None:
        """Atomically write metadata and replace the canonical project bundle."""
        # Skip if a transaction is active — the transaction will persist on commit
        if project_id in self._active_transactions:
            return
        proj_dir = self._bundles.workspace_path(project_id)
        meta_file = proj_dir / "project.json"
        if not meta_file.is_file() and self._bundles.bundle_path(project_id).is_file():
            self._bundles.extract_verified(project_id)
        proj_dir.mkdir(parents=True, exist_ok=True)
        temporary = proj_dir / ".project.json.tmp"
        temporary.write_text(json.dumps(self._projects[project_id], indent=2), encoding="utf-8")
        temporary.replace(meta_file)
        manifest = self._bundles.save(project_id, reason=reason)
        project = self._projects[project_id]
        project["revision"] = int(manifest.get("revision", 0))
        project["integrity_status"] = "verified"
        project["last_verified_at"] = manifest.get("saved_at")
        project["verification_scope"] = "full"
        project.pop("integrity_error", None)
        self._materialized_revisions[project_id] = project["revision"]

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

    def register_transaction(self, project_id: str, tx: ProjectTransaction) -> None:
        """Register an active transaction for a project."""
        self._active_transactions[project_id] = tx

    def unregister_transaction(self, project_id: str) -> None:
        """Unregister an active transaction."""
        self._active_transactions.pop(project_id, None)

    def get_active_transaction(self, project_id: str) -> ProjectTransaction | None:
        """Return the active transaction for a project, if any."""
        return self._active_transactions.get(project_id)

    def write_transaction(
        self, project_id: str, reason: str, *, base_revision: int | None = None,
    ) -> ProjectTransaction:
        """Open a staging transaction with an optional committed revision check."""
        return ProjectTransaction(self, project_id, reason, base_revision=base_revision)

    @contextmanager
    def edit_project(self, project_id: str, reason: str) -> Iterator[ProjectTransaction | None]:
        """Open a write transaction, or leave publication to the owning caller."""
        active = self.get_active_transaction(project_id)
        if active is not None and active.owns_current_thread():
            yield None
            return
        with self.write_transaction(project_id, reason) as transaction:
            yield transaction

    def _project_bindings(self, project_id: str) -> URIBindingStore:
        if project_id not in self._projects or not re.fullmatch(r"[A-Za-z0-9_-]+", project_id):
            raise KeyError(project_id)
        return URIBindingStore(self._base_dir / ".dataset_bindings" / project_id)

    def bind_dataset(self, dataset_id: str, local_path: Path, *, project_id: str | None = None) -> None:
        """Bind a dataset for this project, or update the legacy global store."""
        with self._lock:
            bindings = self._project_bindings(project_id) if project_id else self._uri_bindings
            bindings.bind(dataset_id, local_path)

    def unbind_dataset(self, dataset_id: str) -> None:
        """Remove a legacy global dataset binding."""
        self._uri_bindings.unbind(dataset_id)

    def get_dataset_binding(
        self, dataset_id: str, *, project_id: str | None = None, legacy_fallback: bool = True
    ) -> Path | None:
        """Resolve the project binding before considering pre-existing global records."""
        if project_id:
            bindings = self._project_bindings(project_id)
            if bindings.has_binding(dataset_id) or not legacy_fallback:
                return bindings.get_binding(dataset_id)
        return self._uri_bindings.get_binding(dataset_id)

    def list_dataset_bindings(self, *, project_id: str | None = None) -> dict[str, Path]:
        bindings = self._uri_bindings.list_bindings()
        if project_id in self._projects:
            assert project_id is not None
            bindings.update(self._project_bindings(project_id).list_bindings())
        return bindings

    def set_project_data_root(self, project_id: str, data_root: str) -> None:
        """Set a machine-local default data root for a project."""
        self._project_data_roots.set(project_id, data_root)

    def get_project_data_root(self, project_id: str) -> str:
        """Get the machine-local default data root for a project."""
        return self._project_data_roots.get(project_id)

    def _schedule_flow_save(self, project_id: str) -> None:
        """Publish a delayed Flow save only while its base revision is current."""
        with self._lock:
            self.cancel_debounce(project_id)
            base_revision = self._materialized_revisions[project_id]

            def do_persist() -> None:
                try:
                    with ProjectTransaction(self, project_id, "flow_saved", base_revision=base_revision) as tx:
                        with self._lock:
                            if self._debounce_timers.get(project_id) is timer:
                                tx.commit()
                except ProjectRevisionConflictError:
                    with self._lock:
                        if self._debounce_timers.get(project_id) is timer:
                            self._materialized_revisions.pop(project_id, None)
                    logger.info("Skipped a delayed save after project %s changed", project_id)
                except (OSError, ProjectBundleError, ProjectTransactionError):
                    logger.exception("Delayed Flow save failed for project %s", project_id)
                finally:
                    with self._lock:
                        if self._debounce_timers.get(project_id) is timer:
                            self._debounce_timers.pop(project_id)

            timer = threading.Timer(self._debounce_delay, do_persist)
            self._debounce_timers[project_id] = timer
            timer.start()

    def cancel_debounce(self, project_id: str) -> None:
        """Cancel any pending debounced persist for a project."""
        with self._lock:
            if project_id in self._debounce_timers:
                self._debounce_timers[project_id].cancel()
                del self._debounce_timers[project_id]

    def create(self, name: str, description: str = "", *, data_root: str = "", creation_key: str = "") -> ProjectRead:
        if not name or not name.strip():
            raise ValueError("Project name cannot be empty")
        if len(name) > 256:
            raise ValueError("Project name too long (max 256 characters)")
        if contains_absolute_local_path(description):
            raise ProjectDescriptionNotPortableError("The project description contains a local absolute path.")
        if not creation_key:
            return self._create_project(uuid.uuid4().hex[:12], name, description, data_root)
        key_digest = sha256(creation_key.encode()).hexdigest()
        intent = sha256(json.dumps([name, description, data_root.strip()]).encode()).hexdigest()
        registry = get_lock_registry(self._base_dir / ".locks")
        receipt = self._creation_receipt_path(key_digest)
        with registry.write_lock(f"create-{key_digest}", "create_project"):
            if receipt.is_file():
                reservation = json.loads(receipt.read_text(encoding="utf-8"))
                if reservation["request_sha256"] != intent:
                    raise ProjectCreationConflictError("This key belongs to a different project creation request.")
                project_id = reservation["project_id"]
                if self._bundles.bundle_path(project_id).is_file():
                    return self._verified_created_project(project_id, intent)
            else:
                project_id = uuid.uuid4().hex[:12]
                receipt.parent.mkdir(parents=True, exist_ok=True)
                temporary = receipt.with_suffix(".tmp")
                temporary.write_text(json.dumps({"project_id": project_id, "request_sha256": intent}), encoding="utf-8")
                temporary.replace(receipt)
            return self._create_project(project_id, name, description, data_root)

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

    def _creation_receipt_path(self, key_digest: str) -> Path:
        return self._base_dir / ".project-creations" / f"{key_digest}.json"

    def _verified_created_project(self, project_id: str, intent: str) -> ProjectRead:
        project = self.get(project_id)
        if project is None or project.integrity_status != "verified":
            raise ProjectCreationConflictError("The project associated with this key could not be verified.")
        actual = sha256(json.dumps([project.name, project.description, project.data_root]).encode()).hexdigest()
        if actual != intent:
            raise ProjectCreationConflictError("The project's saved inputs no longer match the creation request.")
        return project

    def _create_project(self, project_id: str, name: str, description: str, data_root: str) -> ProjectRead:
        project_dir = self._bundles.workspace_path(project_id)
        project_dir.mkdir(parents=True, exist_ok=True)

        with self._lock:
            self._projects[project_id] = {
                "id": project_id,
                "name": name,
                "description": description,
                "flow": {},
                "snapshots": [],
                "attempts": [],
                "recommendation_decisions": [],
                "current_recommendation_decision_id": None,
                "state": {},
                "pending_draft": None,
            }
            try:
                self.set_project_data_root(project_id, data_root)
                self._persist(project_id, reason="project_created")
            except (OSError, ProjectBundleError):
                self._projects.pop(project_id, None)
                raise

        created = self.get(project_id)
        if created is None:  # pragma: no cover - guarded by the insertion above
            raise RuntimeError("Newly created project could not be loaded")
        return created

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
        from fnirs_flow.application.project_flow import normalize_stored_flow

        if not self.ensure_project_loaded(project_id):
            return None
        proj = self._projects.get(project_id)
        if proj is None:
            return None
        result: dict[str, Any] = proj.get("flow", {})
        return normalize_stored_flow(result)

    def update_flow(
        self, project_id: str, flow: dict[str, Any], *, debounce: bool = False, allow_read_only: bool = False,
    ) -> bool:
        from fnirs_flow.application.project_flow import assert_project_editable, prepare_project_flow

        if self._find_project(project_id) is None:
            return False
        normalized_flow = prepare_project_flow(flow)
        if debounce and self.get_active_transaction(project_id) is None:
            if not allow_read_only:
                assert_project_editable(self, project_id)
            if not self.ensure_project_loaded(project_id):
                return False
            with self._lock:
                self._replace_flow(project_id, normalized_flow)
                self._schedule_flow_save(project_id)
            return True
        with self.edit_project(project_id, "flow_saved") as transaction:
            if not allow_read_only:
                assert_project_editable(self, project_id)
            self._replace_flow(project_id, normalized_flow)
            if transaction is not None:
                transaction.commit()
        return True

    def _replace_flow(self, project_id: str, flow: dict[str, Any]) -> None:
        self._projects[project_id].update(flow=flow, flow_version=uuid.uuid4().hex, state={})

    def _read_committed_metadata(self, project_id: str) -> dict[str, Any] | None:
        try:
            return self._bundles.read_project_metadata(project_id)
        except ProjectBundleError as exc:
            logger.warning("Failed to read the committed project '%s': %s", project_id, exc)
            return None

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
        self, project_id: str, directory: str, filenames: tuple[str, ...],
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]], list[str]] | None:
        """Read metadata, output JSON, and a directory listing from one bundle revision."""
        output_dir = PurePosixPath("outputs", directory)
        try:
            with ZipFile(self.get_package_path(project_id)) as bundle:
                metadata = json.loads(bundle.read("project.json"))
                outputs = {name: json.loads(bundle.read((output_dir / name).as_posix())) for name in filenames}
                output_files = sorted(
                    path.name for entry in bundle.infolist()
                    if not entry.is_dir() and (path := PurePosixPath(entry.filename)).parent == output_dir
                    and not is_macos_metadata_path(path.name)
                )
        except (BadZipFile, KeyError, ValueError, OSError):
            return None
        return metadata, outputs, output_files

    def get_flow_state(self, project_id: str) -> tuple[dict[str, Any], str] | None:
        """Read a Flow and its editor token from the same committed metadata."""
        from fnirs_flow.application.project_flow import normalize_stored_flow

        metadata = self._read_committed_metadata(project_id)
        if metadata is None:
            return None
        flow = metadata.get("flow", {})
        return (normalize_stored_flow(flow) if flow else {}), str(metadata.get("flow_version", "legacy"))

    def save_flow_versioned(self, project_id: str, flow: dict[str, Any], expected_version: str) -> str | None:
        """Compare and persist under the project cross-process write lock."""
        from fnirs_flow.application.project_flow import assert_project_editable

        if self._find_project(project_id) is None:
            return None
        self.cancel_debounce(project_id)
        with ProjectTransaction(self, project_id, reason="flow_saved") as tx:
            with self._lock:
                assert_project_editable(self, project_id)
                metadata = json.loads((tx.staging_dir / "project.json").read_text(encoding="utf-8"))
                current_version = str(metadata.get("flow_version", "legacy"))
                if expected_version != current_version:
                    raise FlowVersionConflictError(current_version, expected_version)
                previous = self._projects[project_id]
                self._projects[project_id] = metadata
                try:
                    self.update_flow(project_id, flow)
                    manifest = tx.commit()
                    self._projects[project_id]["revision"] = int(manifest["revision"])
                except Exception:
                    self._projects[project_id] = previous
                    raise
                return str(self._projects[project_id]["flow_version"])

    def update_state(self, project_id: str, **values: Any) -> None:
        """Persist workflow state while keeping disk artifacts authoritative."""
        if self._find_project(project_id) is None:
            return
        with self.edit_project(project_id, "project_state_updated") as transaction:
            with self._lock:
                self._projects[project_id].setdefault("state", {}).update(values)
            if transaction is not None:
                transaction.commit()

    def get_project_state(self, project_id: str) -> dict[str, Any]:
        """Return a copy of the loaded project workflow state."""
        with self._lock:
            return dict(self._projects.get(project_id, {}).get("state", {}))

    def save_draft(self, project_id: str, draft_flow: dict[str, Any]) -> bool:
        """Save a draft flow without overwriting the current project flow.

        The draft is stored as pending_draft until confirmed or discarded.
        """
        if self._find_project(project_id) is None:
            return False
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "draft_saved") as transaction:
            assert_project_editable(self, project_id)
            self._projects[project_id]["pending_draft"] = draft_flow
            if transaction is not None:
                transaction.commit()
        return True

    def get_draft(self, project_id: str) -> dict[str, Any] | None:
        """Return the pending draft flow, or None if no draft exists."""
        proj = self._read_committed_metadata(project_id)
        if proj is None:
            return None
        return proj.get("pending_draft")

    def confirm_draft(
        self, project_id: str, *, review: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any] | None:
        """Accept the pending draft as the current project flow.

        Returns the confirmed flow, or None if no draft exists.
        """
        if self._find_project(project_id) is None:
            return None
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "draft_confirmed") as transaction:
            assert_project_editable(self, project_id)
            draft: dict[str, Any] | None = self._projects[project_id].get("pending_draft")
            if draft is None:
                return None
            if review is not None:
                review(draft)
            self._replace_flow(project_id, draft)
            self._projects[project_id]["pending_draft"] = None
            if transaction is not None:
                transaction.commit()
            return draft

    def discard_draft(self, project_id: str) -> bool:
        """Discard the pending draft without applying it."""
        if self._find_project(project_id) is None:
            return False
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "draft_discarded") as transaction:
            assert_project_editable(self, project_id)
            if self._projects[project_id].get("pending_draft") is None:
                return False
            self._projects[project_id]["pending_draft"] = None
            if transaction is not None:
                transaction.commit()
            return True

    def commit_project(self, project_id: str, *, reason: str) -> None:
        """Save direct output-file mutations into the canonical bundle."""
        # Skip if a transaction is active — the transaction will persist on commit
        if project_id in self._active_transactions:
            return
        with self._lock:
            if project_id not in self._projects:
                return
            self._bundles.save(project_id, reason=reason)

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

    def restore_bundle_revision(self, project_id: str, revision: int) -> ProjectRead | None:
        if self._find_project(project_id) is None:
            return None

        with ProjectTransaction(
            self, project_id, reason=f"restored_revision_{revision}", restore_unreadable=True,
        ) as tx:
            from fnirs_flow.application.project_flow import assert_project_editable

            assert_project_editable(self, project_id)
            # Extract retained version to staging instead of workspace
            self.extract_retained_project(project_id, revision, tx.staging_dir)
            # Reload in-memory metadata from the extracted version
            meta_path = tx.staging_dir / "project.json"
            if meta_path.exists():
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
        if project_id not in self._projects:
            return []
        return self._bundles.list_versions(project_id)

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

    def create_snapshot(self, project_id: str) -> ProjectSnapshot | None:
        """Create an immutable snapshot of the current flow."""
        from fnirs_flow.application.project_flow import build_project_snapshot

        if self._find_project(project_id) is None:
            return None
        with self.edit_project(project_id, "flow_snapshot_created") as transaction:
            flow = self.get_flow(project_id)
            if not flow:
                return None

            project = self._projects[project_id]
            snapshots = project.setdefault("snapshots", [])
            snapshot = build_project_snapshot(project, flow, snapshot_number=len(snapshots) + 1)
            snapshots.append(snapshot.model_dump())
            if transaction is not None:
                transaction.commit()

        return ProjectSnapshot(
            snapshot_id=snapshot.snapshot_id,
            revision=snapshot.revision,
            created_at=snapshot.created_at,
            recommendation_decision_id=snapshot.recommendation_decision_id,
            recommendation_rules_version=snapshot.recommendation_rules_version,
        )

    def save_recommendation_decision(self, project_id: str, decision: Any) -> Any:
        """Persist an immutable recommendation decision in the project bundle."""
        from fnirs_flow.application.project_recommendations import parse_recommendation_decision

        if self._find_project(project_id) is None:
            raise KeyError(project_id)
        validated = parse_recommendation_decision(decision)
        with self.edit_project(project_id, "recommendation_decision_saved") as transaction:
            records = self._projects[project_id].setdefault("recommendation_decisions", [])
            if any(item.get("decision_id") == validated.decision_id for item in records):
                raise ValueError(f"Recommendation decision already exists: {validated.decision_id}")
            records.append(validated.model_dump(mode="json"))
            self._projects[project_id]["current_recommendation_decision_id"] = validated.decision_id
            self._projects[project_id]["current_recommendation_rules_version"] = validated.rules_version
            # Materialize the selected decision for package/report consumers.
            output_dir = self.get_output_dir(project_id)
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "recommendation_decision.json").write_text(
                json.dumps(validated.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            if transaction is not None:
                transaction.commit()
        return validated

    def get_recommendation_decision(self, project_id: str, decision_id: str | None = None) -> Any | None:
        from fnirs_flow.application.project_recommendations import parse_recommendation_decision

        self.ensure_project_loaded(project_id)
        project = self._projects.get(project_id)
        if project is None:
            return None
        target = decision_id or project.get("current_recommendation_decision_id")
        for raw in project.get("recommendation_decisions", []):
            if raw.get("decision_id") == target:
                return parse_recommendation_decision(raw)
        return None

    # -- Design History (FlowVCS) --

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
        from fnirs_flow.application.project_flow import assert_project_editable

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
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "design_commit") as transaction:
            assert_project_editable(self, project_id)
            flow = self._projects[project_id].get("flow", {})
            commit_id = self._history_service(project_id).commit(flow, message, reason=reason)
            if transaction is not None:
                transaction.commit()
            return commit_id

    def create_design_branch(self, project_id: str, name: str, from_commit_id: str | None = None) -> dict[str, Any]:
        """Create a new design branch."""
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "design_branch_created") as transaction:
            assert_project_editable(self, project_id)
            branch = self._history_service(project_id).create_branch(name, from_commit_id)
            if transaction is not None:
                transaction.commit()
            return branch.model_dump()

    def delete_design_branch(self, project_id: str, name: str) -> None:
        """Delete a design branch."""
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "design_branch_deleted") as transaction:
            assert_project_editable(self, project_id)
            self._history_service(project_id).delete_branch(name)
            if transaction is not None:
                transaction.commit()

    def list_design_branches(self, project_id: str) -> list[dict[str, Any]]:
        """List all design branches."""
        svc = self._history_service(project_id)
        return [b.model_dump() for b in svc.list_branches()]

    def switch_design_branch(self, project_id: str, target: str) -> dict[str, Any]:
        """Switch to a branch or commit. Returns the target flow."""
        from fnirs_flow.application.project_flow import assert_project_editable

        with self.edit_project(project_id, "design_checkout") as transaction:
            assert_project_editable(self, project_id)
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
        from fnirs_flow.application.project_flow import assert_project_editable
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

    def get_lock_info(self, project_id: str) -> dict[str, Any]:
        """Return the current lock status for a project."""
        lock_dir = self._base_dir / ".locks"
        registry = get_lock_registry(lock_dir=lock_dir)
        return registry.get_lock_info(project_id)
