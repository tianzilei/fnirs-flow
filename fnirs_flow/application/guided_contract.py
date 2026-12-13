"""Guided Task GLM HTTP contract shared by the CLI and API interfaces.

The constants and route-binding helpers live here so the CLI does not have to
import the FastAPI package just to speak the guided protocol.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
from typing import Any, cast

GUIDED_READ_VERSION_HEADER = "X-FNIRS-Guided-Read-Version"

GUIDED_WRITE_CONTRACT_HEADER = "X-FNIRS-Guided-Write-Contract"

GUIDED_OPERATOR_HEADER = "X-FNIRS-Operator-Token"
GUIDED_HOST_ACTIONS = frozenset({"create_project"})
GUIDED_ATTEMPT_ID_PATTERN = r"^[A-Za-z0-9_-]{1,200}$"

_PROJECT = "/api/projects/{project_id}"

_TASK = f"{_PROJECT}/guided-task"


def has_operator_signoff(approval: dict[str, Any]) -> bool:
    """Accept typed signatures and previously verified confirmations, never an unsigned legacy record."""
    return (
        (approval.get("approval_method") == "operator_signature" or approval.get("operator_verified") is True)
        and all(isinstance(approval.get(key), str) and approval[key].strip() for key in ("approved_by", "approved_at"))
    )


def has_guided_formal_scope(confirmation_id: object, submission_scope: object) -> bool:
    return (
        isinstance(confirmation_id, str) and bool(confirmation_id.strip())
        and isinstance(submission_scope, str) and submission_scope.startswith("formal:")
        and bool(re.fullmatch(GUIDED_ATTEMPT_ID_PATTERN, submission_scope.removeprefix("formal:")))
    )


def guided_formal_path(project_id: str, attempt_id: str) -> str:
    return f"/api/projects/{project_id}/guided-task/attempts/{attempt_id}"


def guided_export_path(project_id: str) -> str:
    return f"/api/projects/{project_id}/guided-task/export-package"


_GUIDED_WRITE_V1 = {
    "start_guided_task": "start",
    "bind_task_data": "bind",
    "prepare_task": "prepare",
    "confirm_task": "confirmation",
    "start_preview": "preview",
    "start_formal": "formal",
}

_VIEW_HELP = {
    "prepare_task": "Full has hashes.",
    "confirm_task": "Full plan.",
}


@lru_cache(maxsize=1)
def _write_schemas() -> dict[str, dict[str, Any]]:
    resource = files("fnirs_flow.resources").joinpath("schemas", "guided_write_v1.json")
    return cast(dict[str, dict[str, Any]], json.loads(resource.read_text(encoding="utf-8")))


def guided_write_v1(action: str) -> tuple[str, dict[str, Any]] | None:
    suffix = _GUIDED_WRITE_V1.get(action)
    return (suffix, deepcopy(_write_schemas()[action])) if suffix else None


def guided_write_contract(entry: dict[str, Any]) -> str:
    """Bind the request schema, transport and route used by a checked write."""
    parameters = entry["tool"]["function"]["parameters"]
    http = entry["http"]
    contract = {
        "method": http["method"], "path": http["path"],
        "arguments": {location: sorted(fields) for location, fields in http["arguments"].items()},
        "schema": parameters,
        "headers": http.get("headers", {}),
    }
    return sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()

__all__ = [
    "GUIDED_ATTEMPT_ID_PATTERN",
    "GUIDED_HOST_ACTIONS",
    "GUIDED_OPERATOR_HEADER",
    "GUIDED_READ_VERSION_HEADER",
    "GUIDED_WRITE_CONTRACT_HEADER",
    "guided_write_contract",
    "guided_write_v1",
    "guided_export_path",
    "guided_formal_path",
    "has_guided_formal_scope",
    "has_operator_signoff",
]
