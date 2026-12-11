"""Bundle-backed project storage facade composed from responsibility mixins."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.project_bundle import ProjectBundleManager
from fnirs_flow.infrastructure.project_data_roots import ProjectDataRootStore
from fnirs_flow.infrastructure.store.bundle import ProjectBundleMixin
from fnirs_flow.infrastructure.store.history import ProjectHistoryMixin
from fnirs_flow.infrastructure.store.read import ProjectReadMixin
from fnirs_flow.infrastructure.store.write import ProjectWriteMixin
from fnirs_flow.infrastructure.transaction import ProjectTransaction
from fnirs_flow.infrastructure.uri import URIBindingStore


class ProjectStore(ProjectReadMixin, ProjectWriteMixin, ProjectBundleMixin, ProjectHistoryMixin):
    """Persistent project store backed by canonical single-file bundles.

    Public methods are composed from the read, write, bundle, and history
    responsibility modules; the facade keeps the historical method surface.
    """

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

    @property
    def base_dir(self) -> Path:
        """Root directory holding project bundles and runtime state."""
        return self._base_dir

    @property
    def lock_dir(self) -> Path:
        """Directory holding cross-process project lock files."""
        return self._base_dir / ".locks"

    def runtime_dir(self, *parts: str) -> Path:
        """Return a path under the store's internal runtime-state namespace."""
        return self._base_dir.joinpath(*parts)

    def workspace_path(self, project_id: str) -> Path:
        """Return the disposable working copy for one project bundle."""
        return self._bundles.workspace_path(project_id)

    def read_committed_execution_jobs(self, project_id: str) -> dict[str, bytes]:
        """Read execution-job records committed to the project bundle."""
        return self._bundles.read_committed_execution_jobs(project_id)

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Hold the store-wide in-process lock for a compound read/write."""
        with self._lock:
            yield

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
