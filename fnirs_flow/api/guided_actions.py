"""Publish typed model tools backed by the guided Task GLM HTTP contract."""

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

# The host binds project_id from the project it opened or created. The model
# supplies only the specific action arguments exposed by the HTTP API.
_ACTIONS = (
    ("create_project", "POST", "/api/projects", "Use approved data_root."),
    ("start_guided_task", "POST", _TASK, "Current revision."),
    ("bind_task_data", "POST", f"{_TASK}/bind", "Bind root."),
    ("read_task_state", "GET", _TASK, "State or preflight."),
    ("prepare_task", "POST", f"{_TASK}/prepare", "Set event labels."),
    ("read_task_plan", "GET", f"{_TASK}/plan", "Plan."),
    ("confirm_task", "POST", f"{_TASK}/confirmation", "Confirm exact scope."),
    ("read_confirmation", "GET", f"{_TASK}/confirmation", "Approval."),
    ("start_preview", "POST", f"{_TASK}/previews", "Preview with fresh key."),
    ("read_preview", "GET", f"{_TASK}/previews/{{attempt_id}}", "Preview status."),
    ("start_formal", "POST", f"{_TASK}/runs", "Run after preview succeeds."),
    ("read_formal", "GET", f"{_PROJECT}/attempts/{{attempt_id}}", "Batch status."),
    ("export_formal", "POST", f"{_PROJECT}/export-package", "Export with verified receipt."),
    ("read_export", "GET", f"{_PROJECT}/export-package", "Recover saved export."),
    ("archive_formal", "POST", f"{_PROJECT}/attempts/{{attempt_id}}/archive",
     "Detach on request."),
    ("recover_submission", "GET", f"{_TASK}/submission", "Lookup by submission key."),
    ("read_task_history", "GET", f"{_TASK}/history", "Run history and frozen plans."),
)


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


def _resolve_schema(openapi: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref is None:
        ref = next((option["$ref"] for option in schema.get("anyOf", []) if "$ref" in option), None)
    return openapi["components"]["schemas"][ref.rsplit("/", 1)[-1]] if ref else schema


def guided_action_catalog(openapi: dict[str, Any], *, only: str | None = None) -> list[dict[str, Any]]:
    """Use the live route schemas so the tool bindings and request types agree."""
    actions = []
    for name, method, path, description in _ACTIONS:
        if only is not None and name != only:
            continue
        operation = openapi["paths"][path][method.lower()]
        request = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
        body = _resolve_schema(openapi, request.get("schema", {}))
        properties = dict(body.get("properties", {}))
        required = set(body.get("required", []))
        if name == "create_project":
            required.add("data_root")
        elif name == "bind_task_data":
            properties.pop("data_path", None)
        elif name == "export_formal":
            properties = {"run_id": {"type": "string", "minLength": 1}}
            required = {"run_id"}
        elif name == "start_preview":
            required.update({"confirmation_id", "idempotency_key"})
            for field in ("confirmation_id", "idempotency_key"):
                prop = {**properties[field], "minLength": 1}
                prop.pop("default", None)
                properties[field] = prop

        arguments = {"body": list(properties), "path": [], "query": []}
        for parameter in operation.get("parameters", []):
            field = parameter["name"]
            location = parameter["in"]
            if field == "project_id" or location not in {"path", "query"}:
                continue
            if name == "read_export" and field == "include_history":
                continue
            if only is None and field == "wait_seconds":
                continue  # Publish the optional wait in the selected action, within the full catalog's output budget.
            properties[field] = parameter["schema"]
            if field == "view" and name in _VIEW_HELP:
                properties[field] = {**properties[field], "description": _VIEW_HELP[name]}
            arguments[location].append(field)
            if parameter.get("required"):
                required.add(field)

        parameters: dict[str, Any] = {
            "type": "object",
            "properties": {
                field: {key: value for key, value in schema.items() if key != "title"}
                for field, schema in properties.items()
            },
            "required": sorted(required),
        }
        if body.get("additionalProperties") is False or name in {"export_formal", "read_export"}:
            parameters["additionalProperties"] = False
        actions.append({
            "tool": {"type": "function", "function": {
                "name": name, "description": description,
                "parameters": parameters,
            }},
            "http": {"method": method, "path": path, "arguments": arguments},
        })
    return actions
