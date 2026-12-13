"""Publish typed model tools backed by the guided Task GLM HTTP contract."""

from __future__ import annotations

from typing import Any

from fnirs_flow.application.guided_contract import _PROJECT as _PROJECT
from fnirs_flow.application.guided_contract import _TASK as _TASK
from fnirs_flow.application.guided_contract import _VIEW_HELP as _VIEW_HELP
from fnirs_flow.application.guided_contract import GUIDED_HOST_ACTIONS
from fnirs_flow.application.guided_contract import (
    GUIDED_READ_VERSION_HEADER as GUIDED_READ_VERSION_HEADER,
)
from fnirs_flow.application.guided_contract import (
    GUIDED_WRITE_CONTRACT_HEADER as GUIDED_WRITE_CONTRACT_HEADER,
)
from fnirs_flow.application.guided_contract import guided_write_contract as guided_write_contract
from fnirs_flow.application.guided_contract import guided_write_v1 as guided_write_v1

# The host binds project_id from the project it opened or created. The model
# supplies only the specific action arguments exposed by the HTTP API.
_ACTIONS = (
    ("create_project", "POST", "/api/guided-task/projects", "Use approved data_root."),
    ("start_guided_task", "POST", _TASK, "Current revision."),
    ("bind_task_data", "POST", f"{_TASK}/bind", "Bind root."),
    ("read_task_state", "GET", _TASK, "State or preflight."),
    ("prepare_task", "POST", f"{_TASK}/prepare", "Set event labels."),
    ("read_task_plan", "GET", f"{_TASK}/plan", "Plan."),
    ("confirm_task", "POST", f"{_TASK}/confirmation", "Confirm exact scope."),
    ("read_confirmation", "GET", f"{_TASK}/confirmation", "Approval."),
    ("start_preview", "POST", f"{_TASK}/previews", "Preview with fresh key."),
    ("read_preview", "GET", f"{_TASK}/previews/{{attempt_id}}", "Preview status."),
    ("cancel_preview", "POST", f"{_TASK}/previews/{{attempt_id}}/cancel", "Cancel a preview."),
    ("start_formal", "POST", f"{_TASK}/runs", "Run after preview succeeds."),
    ("read_formal", "GET", f"{_TASK}/attempts/{{attempt_id}}", "Batch status."),
    ("export_formal", "POST", f"{_TASK}/export-package", "Export an approved run."),
    ("preview_export", "POST", f"{_TASK}/export-package/preview", "List files for final review."),
    ("confirm_export", "POST", f"{_TASK}/export-package/confirm",
     "After final review, create the ZIP and archive the run. Supply archived_by for a new archive."),
    ("read_export", "GET", f"{_TASK}/export-package", "Recover saved export."),
    ("archive_formal", "POST", f"{_TASK}/attempts/{{attempt_id}}/archive",
     "Detach on request."),
    ("recover_submission", "GET", f"{_TASK}/submission", "Lookup by submission key."),
    ("read_task_history", "GET", f"{_TASK}/history", "Run history and frozen plans."),
)


def _resolve_schema(openapi: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if ref is None:
        ref = next((option["$ref"] for option in schema.get("anyOf", []) if "$ref" in option), None)
    return openapi["components"]["schemas"][ref.rsplit("/", 1)[-1]] if ref else schema


def guided_action_catalog(
    openapi: dict[str, Any], *, only: str | None = None, include_host: bool = False,
) -> list[dict[str, Any]]:
    """Use the live route schemas so the tool bindings and request types agree."""
    actions = []
    for name, method, path, description in _ACTIONS:
        if name in GUIDED_HOST_ACTIONS and not include_host:
            continue
        if only is not None and name != only:
            continue
        operation = openapi["paths"][path][method.lower()]
        request = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
        body = _resolve_schema(openapi, request.get("schema", {}))
        properties = dict(body.get("properties", {}))
        required = set(body.get("required", []))
        arguments = {"body": list(properties), "path": [], "query": []}
        headers = {}
        for parameter in operation.get("parameters", []):
            field = parameter["name"]
            location = parameter["in"]
            if location == "header":
                headers[field] = {"required": parameter["required"], "schema": parameter["schema"]}
                continue
            if field == "project_id" or location not in {"path", "query"}:
                continue
            properties[field] = parameter["schema"]
            if field == "view" and name in _VIEW_HELP:
                properties[field] = {**properties[field], "description": _VIEW_HELP[name]}
            arguments[location].append(field)
            if parameter.get("required"):
                required.add(field)
        schemes = openapi.get("components", {}).get("securitySchemes", {})
        if any("GuidedOperator" in rule for rule in operation.get("security", [])):
            operator_header = schemes["GuidedOperator"]["name"]
            headers[operator_header] = {"required": True, "schema": {"type": "string"}}

        parameters: dict[str, Any] = {
            "type": "object",
            "properties": {
                field: {key: value for key, value in schema.items() if key != "title"}
                for field, schema in properties.items()
            },
            "required": sorted(required),
        }
        if not body or body.get("additionalProperties") is False:
            parameters["additionalProperties"] = False
        binding = {"method": method, "path": path, "arguments": arguments}
        if headers:
            binding["headers"] = headers
        actions.append({
            "tool": {"type": "function", "function": {
                "name": name, "description": description,
                "parameters": parameters,
            }},
            "http": binding,
        })
    return actions
