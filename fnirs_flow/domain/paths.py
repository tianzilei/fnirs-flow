"""Portable path policy shared by persistence and application layers."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")


def is_absolute_local_path(value: str) -> bool:
    """Return whether *value* is a machine-local absolute path."""
    stripped = value.strip()
    return bool(
        stripped.startswith(("/", "~/", "file://", "\\\\"))
        or _WINDOWS_ABSOLUTE.match(stripped)
    )


def normalize_project_relative_path(value: str, *, label: str = "Project data path", allow_empty: bool = False) -> str:
    """Normalize a project-data-root relative path, rejecting absolute or escaping paths."""
    raw = str(value or "").strip()
    if not raw:
        if allow_empty:
            return ""
        raise ValueError(f"{label} must be a non-empty project-relative path")
    normalized = raw.replace("\\", "/").strip("/")
    if is_absolute_local_path(raw) or raw.startswith("~") or "://" in raw:
        raise ValueError(f"{label} must be project-relative; absolute paths are not allowed")
    if not normalized:
        if allow_empty:
            return ""
        raise ValueError(f"{label} must be a non-empty project-relative path")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{label} contains an unsafe path segment")
    if any(":" in part for part in parts):
        raise ValueError(f"{label} cannot contain ':'")
    return PurePosixPath(*parts).as_posix()
