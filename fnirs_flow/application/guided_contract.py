"""Guided Task GLM HTTP contract shared by the CLI and API interfaces.

The constants and route-binding helpers live here so the CLI does not have to
import the FastAPI package just to speak the guided protocol.
"""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any

GUIDED_READ_VERSION_HEADER = "X-FNIRS-Guided-Read-Version"

GUIDED_WRITE_CONTRACT_HEADER = "X-FNIRS-Guided-Write-Contract"

_PROJECT = "/api/projects/{project_id}"

_TASK = f"{_PROJECT}/guided-task"

_GUIDED_WRITE_V1 = {
    "start_guided_task": ("start", "", ("mode", "revision"), (), ()),
    "bind_task_data": ("bind", "/bind", ("revision",), (), ()),
    "prepare_task": (
        "prepare", "/prepare", ("record_id", "positive", "negative", "short_channel", "revision"),
        ("omission_reason",), ("view",),
    ),
    "confirm_task": (
        "confirmation", "/confirmation", ("plan_id", "approved_by", "preview_record_id", "formal_record_ids"),
        (), ("view",),
    ),
    "start_preview": ("preview", "/previews", ("record_id", "confirmation_id", "idempotency_key"), (), ("view",)),
    "start_formal": ("formal", "/runs", ("preview_id", "confirmation_id", "idempotency_key"), (), ("view",)),
}

_VIEW_HELP = {
    "prepare_task": "Full has hashes.",
    "confirm_task": "Full plan.",
}


def guided_write_v1(action: str) -> tuple[str, dict[str, Any]] | None:
    definition = _GUIDED_WRITE_V1.get(action)
    if definition is None:
        return None
    suffix, public_path, required, optional, query = definition
    properties: dict[str, Any] = {field: {} for field in (*required, *optional)}
    if "view" in query:
        properties["view"] = {"enum": ["full", "receipt"]}
    return suffix, {
        "tool": {"function": {"name": action, "parameters": {"required": required, "properties": properties}}},
        "http": {"method": "POST", "path": _TASK + public_path,
                 "arguments": {"path": [], "query": query, "body": (*required, *optional)}},
    }


def guided_write_contract(entry: dict[str, Any]) -> str:
    """Identify the field and route binding. The route still validates field values."""
    parameters = entry["tool"]["function"]["parameters"]
    http = entry["http"]
    contract = {
        "method": http["method"], "path": http["path"],
        "arguments": {location: sorted(fields) for location, fields in http["arguments"].items()},
        "required": sorted(parameters["required"]),
        "properties": sorted(parameters["properties"]),
        "views": sorted(parameters["properties"].get("view", {}).get("enum", [])),
    }
    return sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()

__all__ = [
    "GUIDED_READ_VERSION_HEADER",
    "GUIDED_WRITE_CONTRACT_HEADER",
    "guided_write_contract",
    "guided_write_v1",
]
