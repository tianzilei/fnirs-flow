"""Locate separately installed NIRS-SPM data in releases or GitHub mirrors."""

from pathlib import Path


def resolve_nirsspm_reference_dir(reference_dir: str | Path) -> Path:
    """Accept a release directory or the root of nirs-toolbox-extra's clone."""
    path = Path(reference_dir)
    repo_root = Path(__file__).resolve().parents[2]
    for candidate in (path, repo_root / path):
        if candidate.exists():
            nested = candidate / "NIRS_SPM_v4_r1"
            if not (candidate / "nfri_functions").is_dir() and (nested / "nfri_functions").is_dir():
                return nested
            return candidate
    return path
