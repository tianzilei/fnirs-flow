"""Canonical JSON serialization and content-addressed hashing for FlowVCS."""

from __future__ import annotations

from typing import Any

from fnirs_flow.infrastructure.canonical_json import canonical_json_bytes as canonical_json_bytes
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256


def compute_object_id(design_object: dict[str, Any]) -> str:
    """Compute the content-addressed ID for a DesignObject.

    This hashes the entire stored history object.
    """
    return canonical_json_sha256(design_object)


def compute_semantic_flow_id(flow: dict[str, Any]) -> str:
    """Hash the canonical design while ignoring editor metadata."""
    from fnirs_flow.flow.serialization import normalize_flow_payload

    try:
        normalized = normalize_flow_payload(flow)
    except (TypeError, ValueError):
        normalized = flow
    filtered = {
        key: value
        for key, value in normalized.items()
        if key not in {"metadata", "created_at", "updated_at", "author", "tags", "notes"}
    }
    return canonical_json_sha256(filtered)


def compute_commit_id(commit_payload: dict[str, Any]) -> str:
    """Compute the content-addressed ID for a DesignCommit.

    The commit_id field itself must NOT be present in the payload.
    """
    return canonical_json_sha256(commit_payload)
