"""Project-level write transaction with staging directory and rollback."""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from copy import deepcopy
from pathlib import Path
from threading import get_ident
from typing import Any, Protocol, cast

from fnirs_flow.domain.errors import (
    ProjectBundleError,
    ProjectLockTimeoutError,
    ProjectRevisionConflictError,
    ProjectTransactionError,
)
from fnirs_flow.infrastructure.concurrency import CrossProcessLock, LockHolder, get_lock_registry
from fnirs_flow.infrastructure.filesystem import macos_metadata_ignore


class ProjectStoreProtocol(Protocol):
    _bundles: Any
    _projects: dict[str, Any]

    def ensure_project_loaded(self, project_id: str, *, current_revision: int | None = None) -> bool: ...

    def record_committed_metadata(self, project_id: str, metadata: dict[str, Any], revision: int) -> None: ...

    def register_transaction(self, project_id: str, transaction: ProjectTransaction) -> None: ...

    def unregister_transaction(self, project_id: str) -> None: ...

logger = logging.getLogger(__name__)


def recover_staging_directories(staging_root: Path) -> int:
    """Remove abandoned staging only while holding the owning project's lock."""
    count = 0
    if not staging_root.exists():
        return 0
    registry = get_lock_registry(staging_root.parent / ".locks")
    for entry in sorted(staging_root.iterdir()):
        project_id, separator, suffix = entry.name.rpartition("-")
        if not (project_id and separator and suffix and entry.is_dir()):
            continue
        try:
            holder, lock = registry.acquire_write(project_id, "recover_staging", timeout=0)
        except ProjectLockTimeoutError:
            continue
        except OSError as exc:
            logger.warning("Could not lock staging dir %s: %s", entry, exc)
            continue
        try:
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                count += 1
        finally:
            registry.release_write(project_id, holder, lock)
    return count


class ProjectTransaction:
    """Context manager that wraps a project modification in a staging workflow.

    Usage::

        with ProjectTransaction(store, project_id, reason="compile") as tx:
            compile_flow(flow, tx.output_dir)
            tx.commit()

    Inside the ``with`` block, ``tx.output_dir`` points to a *staging copy* of
    the project workspace.  All file writes go there.  On ``commit()``, the
    staging is validated, bundled, and atomically swapped into the real
    workspace.  If the block exits without calling ``commit()`` (e.g. due to an
    exception), the staging directory is discarded and the original project is
    untouched.
    """

    def __init__(
        self,
        store: ProjectStoreProtocol,
        project_id: str,
        reason: str,
        *,
        base_revision: int | None = None,
        expected_head_commit_id: str | None = None,
        lock_timeout: float = 30.0,
        restore_unreadable: bool = False,
    ) -> None:
        self._store = store
        self._project_id = project_id
        self._reason = reason
        self._base_revision = base_revision
        self._expected_head_commit_id = expected_head_commit_id
        self._lock_timeout = lock_timeout
        self._restore_unreadable = restore_unreadable

        self._staging_dir: Path | None = None
        self._tx_id = uuid.uuid4().hex[:10]
        self._holder: LockHolder | None = None
        self._cross_lock: CrossProcessLock | None = None
        self._committed = False
        self._original_metadata: dict[str, Any] | None = None

    @property
    def output_dir(self) -> Path:
        """Return the staging ``outputs/`` directory."""
        if self._staging_dir is None:
            raise ProjectTransactionError("Transaction not started")
        return self._staging_dir / "outputs"

    @property
    def staging_dir(self) -> Path:
        """Return the root staging directory."""
        if self._staging_dir is None:
            raise ProjectTransactionError("Transaction not started")
        return self._staging_dir

    @property
    def tx_id(self) -> str:
        return self._tx_id

    def owns_current_thread(self) -> bool:
        return not self._committed and self._holder is not None and self._holder.thread_id == get_ident()

    # ------------------------------------------------------------------
    # Context manager protocol
    # ------------------------------------------------------------------

    def __enter__(self) -> ProjectTransaction:
        bundles = self._store._bundles
        staging_root = self._base_dir / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        self._staging_dir = staging_root / f"{self._project_id}-{self._tx_id}"

        # 1. Acquire write lock (in-process + cross-process)
        lock_dir = self._base_dir / ".locks"
        registry = get_lock_registry(lock_dir=lock_dir)
        self._holder, self._cross_lock = registry.acquire_write(
            self._project_id,
            operation=self._reason,
            timeout=self._lock_timeout,
        )

        try:
            # 2. Check base_revision
            current = bundles.read_current_revision(self._project_id)
            if self._base_revision is not None:
                if current != self._base_revision:
                    raise ProjectRevisionConflictError(
                        current_revision=current,
                        requested_revision=self._base_revision,
                    )

            # 3. Ensure the disposable workspace has been materialized, then
            # copy workspace → staging. Materialization replaces the workspace,
            # so it must happen before copytree starts.
            loaded = self._store.ensure_project_loaded(self._project_id, current_revision=current)
            if not loaded and not self._restore_unreadable:
                raise ProjectBundleError("The current project bundle could not be loaded")
            if self._expected_head_commit_id is not None:
                self._check_expected_head()
            self._original_metadata = deepcopy(self._store._projects.get(self._project_id))
            self._copy_workspace()

            # 4. Register transaction so that store.get_output_dir() proxies
            self._store.register_transaction(self._project_id, self)

        except Exception:
            # Rollback: release locks and clean up staging
            self._cleanup_staging()
            self._release_locks()
            raise

        return self

    def discard_changes(self) -> None:
        """Reset staged changes while retaining ownership of the project lock."""
        if not self.owns_current_thread():
            raise ProjectTransactionError("Only the active transaction owner can discard staged changes")
        staging = self.staging_dir
        self._cleanup_staging()
        if staging.exists():
            raise ProjectTransactionError("Unable to clear the failed execution's staged files")
        if self._original_metadata is not None:
            self._store._projects[self._project_id] = deepcopy(self._original_metadata)
        self._copy_workspace()

    def _copy_workspace(self) -> None:
        staging = self.staging_dir
        workspace = self._store._bundles.workspace_path(self._project_id)
        if workspace.exists():
            shutil.copytree(workspace, staging, dirs_exist_ok=True, ignore=macos_metadata_ignore)
        (staging / "outputs").mkdir(parents=True, exist_ok=True)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        try:
            if not self._committed:
                if self._original_metadata is not None:
                    self._store._projects[self._project_id] = self._original_metadata
                self._cleanup_staging()
        finally:
            self._store.unregister_transaction(self._project_id)
            self._release_locks()

    # ------------------------------------------------------------------
    # Commit
    # ------------------------------------------------------------------

    def commit(self) -> dict[str, Any]:
        """Validate, bundle, and atomically swap staging into the workspace.

        Returns the new bundle manifest.
        """
        if self._staging_dir is None or not self._staging_dir.exists():
            raise ProjectTransactionError("No staging directory to commit")
        if not self.owns_current_thread():
            raise ProjectTransactionError("Only the active transaction owner can commit staged changes")

        bundles = self._store._bundles

        # 1. Defense-in-depth revision check
        if self._base_revision is not None:
            current = bundles.read_current_revision(self._project_id)
            if current != self._base_revision:
                raise ProjectRevisionConflictError(
                    current_revision=current,
                    requested_revision=self._base_revision,
                )

        # 1b. Defense-in-depth expected HEAD check
        if self._expected_head_commit_id is not None:
            self._check_expected_head()

        # 2. Flush in-memory metadata to staging
        proj_meta = self._store._projects.get(self._project_id)
        if proj_meta is not None:
            meta_file = self._staging_dir / "project.json"
            meta_file.write_text(
                json.dumps(proj_meta, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

        # 3. Save bundle from staging (atomic zip + replace)
        restore_options = {"restore_unreadable": True} if self._restore_unreadable else {}
        manifest = bundles.save_from_staging(
            self._project_id, self._staging_dir, reason=self._reason, **restore_options,
        )
        self._committed = True

        # Use the metadata just serialized to staging. The authoritative revision is
        # already on disk; a failed cache refresh must not invite a duplicate commit.
        if proj_meta is not None:
            try:
                self._store.record_committed_metadata(self._project_id, proj_meta, int(manifest["revision"]))
            except (OSError, ValueError, KeyError):
                logger.warning("Committed project metadata refresh failed for %s", self._project_id, exc_info=True)

        return cast(dict[str, Any], manifest)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @property
    def _base_dir(self) -> Path:
        return cast(Path, self._store._bundles.base_dir)

    def _check_expected_head(self) -> None:
        """Verify the design history HEAD matches the expected commit."""
        from fnirs_flow.history.errors import BranchHeadConflict
        from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore

        if self._expected_head_commit_id is None:
            raise ProjectTransactionError(
                "Cannot check HEAD: no expected commit ID set"
            )
        workspace = self._store._bundles.workspace_path(self._project_id)
        store = ZipJsonHistoryStore(workspace)
        actual_head = store.get_state().head.commit_id if store.is_initialized() else ""
        if actual_head != self._expected_head_commit_id:
            raise BranchHeadConflict(
                f"Design HEAD changed concurrently: expected "
                f"{self._expected_head_commit_id[:16]}, got {actual_head[:16]}"
            )

    def _cleanup_staging(self) -> None:
        if self._staging_dir is not None and self._staging_dir.exists():
            try:
                shutil.rmtree(self._staging_dir, ignore_errors=True)
            except OSError as exc:
                logger.warning(
                    "Could not clean up staging dir %s: %s",
                    self._staging_dir,
                    exc,
                )

    def _release_locks(self) -> None:
        try:
            lock_dir = self._base_dir / ".locks"
            registry = get_lock_registry(lock_dir=lock_dir)
            registry.release_write(
                self._project_id,
                self._holder,  # type: ignore[arg-type]
                self._cross_lock,  # type: ignore[arg-type]
            )
        except Exception as exc:
            logger.warning("Error releasing lock for %s: %s", self._project_id, exc)
