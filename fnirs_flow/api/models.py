"""Deprecated API DTO imports; canonical contracts live in application."""

from fnirs_flow.application.models import *  # noqa: F403

# Keep this deprecated facade limited to DTO/model classes.  A bare star
# re-export otherwise leaks ``Any``, ``Field`` and other implementation names
# into the public API namespace.
__all__ = [
    name
    for name, value in globals().items()
    if isinstance(value, type)
    and value.__module__ in {
        "fnirs_flow.application.models",
        "fnirs_flow.domain.ai_models",
        "fnirs_flow.domain.project_models",
    }
]
