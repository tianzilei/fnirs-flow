"""Project-facing read models shared by application and persistence layers."""

from __future__ import annotations

from pydantic import BaseModel


class ProjectRead(BaseModel):
    id: str
    name: str
    description: str
    data_root: str = ""
    flow_id: str = ""
    package_path: str = ""
    storage_format: str = "fnirsflow_bundle"
    revision: int = 0
    integrity_status: str = "unknown"
    last_verified_at: str | None = None
    verification_scope: str | None = None
    integrity_error: str | None = None
    busy_operation: str | None = None


class ProjectSnapshot(BaseModel):
    snapshot_id: str
    revision: int
    created_at: str
    recommendation_decision_id: str | None = None
    recommendation_rules_version: str | None = None


__all__ = ["ProjectRead", "ProjectSnapshot"]
