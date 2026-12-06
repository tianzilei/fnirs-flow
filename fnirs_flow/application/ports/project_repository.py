"""Persistence port for project use cases."""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProjectRepository(Protocol):
    def get(self, project_id: str) -> object | None: ...
    def get_flow(self, project_id: str) -> dict[str, Any] | None: ...
    def update_state(self, project_id: str, **values: Any) -> None: ...
    def get_output_dir(self, project_id: str) -> Any: ...


class ProjectEdit(Protocol):
    def commit(self) -> dict[str, Any]: ...


@runtime_checkable
class TransactionalProjectRepository(ProjectRepository, Protocol):
    """A repository that can publish state changes with the Flow they describe."""

    def project_exists(self, project_id: str) -> bool: ...
    def edit_project(self, project_id: str, reason: str) -> AbstractContextManager[ProjectEdit | None]: ...
