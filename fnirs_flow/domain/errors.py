"""Project-level errors shared by application and infrastructure layers.

The classes live here so persistence code never has to import the application
package. ``fnirs_flow.application.errors`` re-exports every public name for
backward-compatible imports.
"""

from __future__ import annotations


class ProjectBundleError(ValueError):
    """Raised when an editable project bundle is corrupt or unsafe."""


class ProjectTransactionError(Exception):
    """Raised when a project transaction operation fails."""


class FlowVersionConflictError(ProjectTransactionError):
    """A saved Flow changed after the editor read it."""

    def __init__(self, current_version: str, requested_version: str) -> None:
        self.current_version = current_version
        self.requested_version = requested_version
        super().__init__("The Flow changed in another editor. Your draft has not been saved.")


class ProjectRevisionConflictError(ProjectTransactionError):
    """Raised when base_revision does not match the current revision.

    Attributes:
        current_revision: The latest revision in the bundle.
        requested_revision: The revision the caller thought was current.
    """

    def __init__(self, current_revision: int, requested_revision: int) -> None:
        self.current_revision = current_revision
        self.requested_revision = requested_revision
        super().__init__(
            f"Revision conflict: current={current_revision}, requested={requested_revision}"
        )


class ProjectLockTimeoutError(ProjectTransactionError):
    """Raised when a write lock cannot be acquired within the timeout."""

    def __init__(self, project_id: str, timeout: float) -> None:
        self.project_id = project_id
        self.timeout = timeout
        super().__init__(
            f"Could not acquire write lock for project '{project_id}' within {timeout}s"
        )


class ProjectBusyError(ProjectTransactionError):
    """Raised when a project is currently executing another write operation.

    Attributes:
        operation: The operation that is holding the lock.
        holder_id: Identifier of the lock holder.
    """

    def __init__(self, operation: str, holder_id: str) -> None:
        self.operation = operation
        self.holder_id = holder_id
        super().__init__(
            f"Project is busy: operation '{operation}' is in progress (holder: {holder_id})"
        )


class StagingDirectoryError(ProjectTransactionError):
    """Raised when staging directory operations fail."""


class StaleCompiledPlanError(ValueError):
    """Raised when persisted compiled artifacts do not match the current Flow."""


class ProjectReadOnlyError(ValueError):
    """Raised when an imported read-only project's Flow is mutated."""


class ProjectDescriptionNotPortableError(ValueError):
    """The description contains a machine-local path."""


class ProjectCreationConflictError(ValueError):
    """The creation key is reserved for different project inputs."""


class ProjectQuarantineError(ValueError):
    """Raised when execution is attempted with quarantined imported atoms."""


class ProjectDataNotReadyError(ValueError):
    """A recording or a configured project input is missing."""

    def __init__(self, message: str, *, project_input: bool = False) -> None:
        super().__init__(message)
        self.project_input = project_input


__all__ = [
    "FlowVersionConflictError",
    "ProjectBundleError",
    "ProjectBusyError",
    "ProjectCreationConflictError",
    "ProjectDataNotReadyError",
    "ProjectDescriptionNotPortableError",
    "ProjectLockTimeoutError",
    "ProjectQuarantineError",
    "ProjectReadOnlyError",
    "ProjectRevisionConflictError",
    "ProjectTransactionError",
    "StagingDirectoryError",
    "StaleCompiledPlanError",
]
