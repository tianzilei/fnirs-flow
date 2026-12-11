"""Compatibility re-exports for the project Flow persistence policy.

Canonical definitions live in :mod:`fnirs_flow.domain.project_flow` so the
bundle-backed project store can apply the same rules without importing the
application package.
"""

from __future__ import annotations

from fnirs_flow.domain.project_flow import (
    ProjectOutputReader,
    assert_project_editable,
    build_project_snapshot,
    get_import_metadata,
    normalize_stored_flow,
    prepare_project_flow,
)

__all__ = [
    "ProjectOutputReader",
    "assert_project_editable",
    "build_project_snapshot",
    "get_import_metadata",
    "normalize_stored_flow",
    "prepare_project_flow",
]
