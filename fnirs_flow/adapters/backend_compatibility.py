"""Compatibility constraints shared by planning and execution."""

import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

from fnirs_flow.adapters.backend_worker_profiles import BackendWorkerProfile, is_interpreter

_CONFLICTING = frozenset({"cedalion", "mne_nirs"})


def backend_conflict(
    backend_ids: Iterable[str],
    workers: Mapping[str, BackendWorkerProfile] | None = None,
) -> str | None:
    """Require separate Python environments for the conflicting backend pair."""
    if not _CONFLICTING.issubset(backend_ids):
        return None
    workers = workers or {}
    if workers and all(is_interpreter(profile.python) for profile in workers.values()):
        host = Path(sys.executable).parent.resolve()
        environments = {
            workers[backend].environment if backend in workers else host for backend in _CONFLICTING
        }
        if len(environments) == len(_CONFLICTING):
            return None
    return (
        "CEDALION_MNE_VERSION_CONFLICT: Cedalion 26.5.1 requires MNE 1.9.x, "
        "while the MNE-NIRS backend requires MNE >=1.12.1. "
        "Configure separate Python environments with FNIRS_BACKEND_PYTHON_CEDALION "
        "or FNIRS_BACKEND_PYTHON_MNE_NIRS."
    )
