"""Application services coordinating domain use cases and infrastructure."""

from typing import TYPE_CHECKING

from fnirs_flow.application.ports import BundleRepository, ExecutionGateway, HistoryRepository, ProjectRepository

if TYPE_CHECKING:
    from fnirs_flow.application.project_service import ProjectApplicationService as ProjectApplicationService

__all__ = [
    "BundleRepository",
    "ExecutionGateway",
    "HistoryRepository",
    "ProjectApplicationService",
    "ProjectRepository",
]


def __getattr__(name: str) -> object:
    if name == "ProjectApplicationService":
        # Storage adapters import the application contracts during initialization.
        from fnirs_flow.application.project_service import ProjectApplicationService

        return ProjectApplicationService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
