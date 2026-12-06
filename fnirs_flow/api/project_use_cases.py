"""Compatibility import for the project use-case bindings."""

from fnirs_flow.application.data_use_cases import discover_project_data
from fnirs_flow.application.execution_use_cases import dry_run_project, execute_project_runs
from fnirs_flow.application.flow_use_cases import compile_project_flow, validate_project_flow
from fnirs_flow.application.project_service import ProjectUseCases as APIProjectUseCases

__all__ = [
    "APIProjectUseCases",
    "compile_project_flow",
    "discover_project_data",
    "dry_run_project",
    "execute_project_runs",
    "validate_project_flow",
]
