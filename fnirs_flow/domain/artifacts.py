"""Artifact and provenance contracts shared by adapters and execution.

Adapters emit these records; the execution layer aggregates and writes them.
Keeping the contracts here lets both sides depend on the domain package instead
of adapters importing execution internals.
"""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class ArtifactRecord(BaseModel):
    artifact_id: str
    subject: str = ""
    session: str = ""
    task: str = ""
    run: str = ""
    step_id: str = ""
    artifact_type: str = ""
    uri: str = ""
    path: str = ""
    sha256: str = ""
    created_at: str = ""


class ArtifactManifest(BaseModel):
    schema_version: str = "0.1.0"
    run_id: str = ""
    artifacts: list[ArtifactRecord] = Field(default_factory=list)


class ArtifactStore:
    def __init__(self) -> None:
        self._artifacts: list[ArtifactRecord] = []

    def register(self, artifact: ArtifactRecord) -> None:
        self._artifacts.append(artifact)

    def all(self) -> list[ArtifactRecord]:
        return list(self._artifacts)

    def to_manifest(self, run_id: str = "") -> ArtifactManifest:
        return ArtifactManifest(
            run_id=run_id,
            artifacts=self._artifacts,
        )


def _sanitize_for_json(obj: Any, project_root: Path | None = None) -> Any:
    """Convert non-serializable objects to strings for JSON output."""
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v, project_root) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v, project_root) for v in obj]
    if isinstance(obj, str) and project_root is not None:
        candidate = Path(obj)
        if candidate.is_absolute():
            try:
                relative = candidate.resolve().relative_to(project_root.resolve())
            except (OSError, ValueError):
                return candidate.name
            # Equivalent to create_project_uri() for a normalized relative path,
            # kept inline so the domain layer stays free of infrastructure imports.
            return f"project://outputs/{relative.as_posix()}"
    try:
        json.dumps(obj)
        return obj
    except (TypeError, ValueError):
        return str(obj)


class ProvenanceRecord:
    def __init__(self) -> None:
        self._records: list[dict[str, Any]] = []
        self._commit_id: str = ""
        self._snapshot_id: str = ""
        self._recommendation_decision_id: str = ""
        self._recommendation_rules_version: str = ""

    def set_design_anchor(self, *, commit_id: str = "", snapshot_id: str = "") -> None:
        """Set the design history anchor for all subsequent records."""
        self._commit_id = commit_id
        self._snapshot_id = snapshot_id

    def set_recommendation_anchor(self, *, decision_id: str = "", rules_version: str = "") -> None:
        """Attach the selected recommendation decision to subsequent records."""
        self._recommendation_decision_id = decision_id
        self._recommendation_rules_version = rules_version

    def log(
        self,
        step_id: str,
        parameters: dict[str, Any],
        **legacy_fields: Any,
    ) -> None:
        record: dict[str, Any] = {
            "step_id": step_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "parameters": deepcopy(parameters),
            "python_version": sys.version,
        }
        if self._commit_id:
            record["commit_id"] = self._commit_id
        if self._snapshot_id:
            record["snapshot_id"] = self._snapshot_id
        if self._recommendation_decision_id:
            record["recommendation_decision_id"] = self._recommendation_decision_id
            record["recommendation_rules_version"] = self._recommendation_rules_version
        self._records.append(record)

    def all(self) -> list[dict[str, Any]]:
        return list(self._records)

    def extend(self, records: list[dict[str, Any]]) -> None:
        self._records.extend(records)

    def write(self, outdir: Path, *, project_root: Path | None = None) -> Path:
        outdir.mkdir(parents=True, exist_ok=True)
        path = outdir / "provenance_log.json"
        safe_records = _sanitize_for_json(self._records, project_root)
        path.write_text(json.dumps(safe_records, indent=2), encoding="utf-8")
        return path


__all__ = ["ArtifactManifest", "ArtifactRecord", "ArtifactStore", "ProvenanceRecord"]
