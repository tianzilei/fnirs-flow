"""Compatibility constraints shared by planning and in-process execution."""

from collections.abc import Iterable


def backend_conflict(backend_ids: Iterable[str]) -> str | None:
    """Return the incompatibility of the currently pinned scientific backends."""
    if {"cedalion", "mne_nirs"}.issubset(backend_ids):
        return (
            "CEDALION_MNE_VERSION_CONFLICT: Cedalion 26.5.1 requires MNE 1.9.x, "
            "while the MNE-NIRS backend requires MNE >=1.12.1. "
            "Run these backends in separate compatible environments; "
            "this runtime cannot switch Python environments within a Flow."
        )
    return None
