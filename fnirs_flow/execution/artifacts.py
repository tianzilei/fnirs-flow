"""Artifact manifest helpers.

The record and store contracts live in :mod:`fnirs_flow.domain.artifacts` so
adapters can emit them without importing the execution package.
"""

from __future__ import annotations

import json
from pathlib import Path

from fnirs_flow.domain.artifacts import ArtifactManifest as ArtifactManifest
from fnirs_flow.domain.artifacts import ArtifactRecord as ArtifactRecord
from fnirs_flow.domain.artifacts import ArtifactStore as ArtifactStore


def write_artifact_manifest(manifest: ArtifactManifest, outdir: Path) -> Path:
    """Write a portable artifact manifest without machine-local resolved paths."""
    path = outdir / "artifact_manifest.json"
    path.write_text(json.dumps(manifest.model_dump(), indent=2), encoding="utf-8")
    return path


__all__ = ["ArtifactManifest", "ArtifactRecord", "ArtifactStore", "write_artifact_manifest"]
