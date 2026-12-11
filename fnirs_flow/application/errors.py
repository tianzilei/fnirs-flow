"""Compatibility re-exports for application errors.

Canonical definitions live in :mod:`fnirs_flow.domain.errors` so persistence
code can raise and catch the same classes without importing this package.
"""

from __future__ import annotations

from fnirs_flow.domain.errors import (
    FlowVersionConflictError,
    ProjectBusyError,
    ProjectCreationConflictError,
    ProjectDataNotReadyError,
    ProjectDescriptionNotPortableError,
    ProjectLockTimeoutError,
    ProjectQuarantineError,
    ProjectReadOnlyError,
    ProjectRevisionConflictError,
    ProjectTransactionError,
    StagingDirectoryError,
    StaleCompiledPlanError,
)

__all__ = [
    "FlowVersionConflictError",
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
