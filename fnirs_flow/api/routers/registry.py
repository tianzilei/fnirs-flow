"""Registry-driven palette and guided checklist endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import ValidationError

from fnirs_flow.api.models import AtomTemplate, EmptyMarkerSpec, FlowChecklist, FlowChecklistSummary
from fnirs_flow.application.models import AtomImportItem, AtomImportRequest, AtomSource
from fnirs_flow.dependencies.models import PlanStatus
from fnirs_flow.dependencies.module_probe import module_exists
from fnirs_flow.dependencies.resolver import resolve_dependencies
from fnirs_flow.execution.operation_contracts import canonical_operation
from fnirs_flow.registry.dependency_profiles import research_profile

router = APIRouter()


def _is_parameter_option_value(value: Any) -> bool:
    return isinstance(value, str | int | float) and not isinstance(value, bool)


def _unique_parameter_options(values: list[Any]) -> list[Any]:
    seen: set[tuple[str, str]] = set()
    options: list[Any] = []
    for value in values:
        if not _is_parameter_option_value(value):
            continue
        key = (type(value).__name__, str(value))
        if key in seen:
            continue
        seen.add(key)
        options.append(value)
    return options


def _template_parameter_options(template: Any, templates: list[Any]) -> dict[str, list[Any]]:
    default_config = dict(getattr(template, "default_config", {}) or {})
    explicit = dict(getattr(template, "parameter_options", {}) or {})
    operation = canonical_operation(template.operation or template.atom_type)
    peers = [
        item for item in templates
        if canonical_operation(item.operation or item.atom_type) == operation
        and item.backend_binding == template.backend_binding
        and (item.origin.value != "imported" or item.template_id == template.template_id)
    ]
    options: dict[str, list[Any]] = {}
    for name, value in default_config.items():
        values = explicit.get(name)
        if values is None:
            spec = template.parameter_specs.get(name)
            values = [value, *(
                peer.default_config.get(name) for peer in peers
                if peer.parameter_specs.get(name) == spec
            )]
        merged = _unique_parameter_options(values)
        if len(merged) > 1 or explicit.get(name):
            current_included = any(str(item) == str(value) for item in merged)
            options[name] = merged if current_included or not _is_parameter_option_value(value) else [value, *merged]
    return options


@router.get("/api/atom-templates", response_model=list[AtomTemplate])
async def list_atom_templates(include_legacy: bool = False) -> list[dict[str, Any]]:
    """List methods for new Flows, or exact template definitions for saved Flows."""
    from fnirs_flow.application.atom_imports import managed_preset_path
    from fnirs_flow.execution.operations import create_default_registry
    from fnirs_flow.registry.atom_templates import create_method_atom_library, method_atom_catalog
    from fnirs_flow.registry.node_library import MethodAtomLibrary
    from fnirs_flow.registry.node_templates import attach_common_parameter_options, parameter_editor_specs

    library = create_method_atom_library()
    all_templates = library.all()
    attach_common_parameter_options(all_templates)
    legacy_ids: dict[str, str] = {}
    variants: dict[str, tuple[str, ...]] = {}
    if not include_legacy:
        catalog, legacy_ids, variants = method_atom_catalog(all_templates)
        all_templates = [template for template in catalog if template.template_id not in legacy_ids]
        library = MethodAtomLibrary()
        library.register_many(all_templates)
    operation_registry = create_default_registry()
    templates: list[dict[str, Any]] = []
    environments: dict[tuple[str, str | None], str] = {}
    for template in all_templates:
        readiness_status = getattr(template, "default_readiness_status", None)
        operation = template.operation or template.atom_type
        operation_spec = operation_registry.get(operation)
        binding = template.backend_binding
        route = operation_spec.execution_route if operation_spec else "literature_candidate"
        if binding and (operation_spec is None or operation_spec.handler_factory_for(binding.backend_id) is None):
            route = "literature_candidate"
        backend = binding.backend_id if binding else "core" if route == "delegated" else "mne_nirs"
        profile = template.dependency_profile_id or (binding.dependency_profile_id if binding else None)
        if backend == "mne_nirs":
            profile = research_profile(operation, template.default_config) or profile
        environment = "not_applicable"
        if route != "literature_candidate" and (backend != "core" or profile):
            key = (backend, profile)
            if key not in environments:
                dependency_plan = resolve_dependencies({
                    "atoms": [{
                        "atom_id": template.template_id,
                        "backend_id": backend,
                        "dependency_profile_id": profile,
                    }],
                })
                environments[key] = (
                    "not_checked" if not dependency_plan.requirements
                    else "available" if dependency_plan.status == PlanStatus.SATISFIED
                    else "needs_dependencies"
                )
            environment = environments[key]
            if operation == "dcm_fnirs" and environment == "available":
                from fnirs_flow.execution.spm_batch import dcm_runtime_configured

                prepared = template.default_config.get("method") == "spm_prepared_fisher"
                if not dcm_runtime_configured(prepared=prepared):
                    environment = "needs_dependencies"
            if route == "deep_learning" and not module_exists("torch"):
                environment = "needs_dependencies"
        blueprint = library.create_atom(template.template_id, atom_id="__METHOD_ATOM_INSTANCE_ID__")
        if blueprint is None:  # pragma: no cover - guarded by iteration over this library
            continue
        blueprint_data = blueprint.model_dump(mode="json", by_alias=True, exclude_none=True)
        blueprint_data.pop("id", None)
        blueprint_data.pop("position", None)
        blueprint_metadata = dict(blueprint_data.get("metadata") or {})
        blueprint_metadata.update(
            {
                "template_reference": template.reference,
                "template_tags": list(template.tags),
                "implementation_status": template.implementation_status,
            }
        )
        blueprint_data["metadata"] = blueprint_metadata
        templates.append(
            {
                "id": template.node_id,
                "atom_type": template.atom_type,
                "display_name": template.display_name,
                "category": template.category.value if hasattr(template.category, "value") else str(template.category),
                "operation": operation,
                "description": getattr(template, "description", ""),
                "default_config": dict(getattr(template, "default_config", {}) or {}),
                "parameter_options": _template_parameter_options(template, all_templates),
                "parameter_specs": parameter_editor_specs(template),
                "default_readiness_status": (
                    readiness_status.value if readiness_status is not None else "not_configured"
                ),
                "default_execution_scope": getattr(template, "default_execution_scope", None) or "run",
                "input_ports": [
                    {"name": port.name, "schema": port.port_schema, "required": port.required}
                    for port in getattr(template, "input_ports", [])
                ],
                "output_ports": [
                    {"name": port.name, "schema": port.port_schema, "required": port.required}
                    for port in getattr(template, "output_ports", [])
                ],
                "evidence_refs": list(getattr(template, "evidence_refs", [])),
                "origin": template.origin.value,
                "reference": template.reference,
                "tags": list(template.tags),
                "evidence_conditions": template.metadata.get("evidence_conditions", {}),
                "flow_atom_blueprint": blueprint_data,
                "webui_managed": managed_preset_path(template) is not None,
                "python_source_sha256": template.metadata.get("python_source_sha256"),
                "implementation_module": template.implementation_module,
                "implementation_callable": template.implementation_callable,
                "implementation_status": template.implementation_status,
                "capability_manifest": (
                    template.capability_manifest.model_dump(mode="json")
                    if template.capability_manifest
                    else None
                ),
                "operation_contract": (
                    {
                        "canonical_operation": canonical_operation(operation_spec.operation_id),
                        "execution_scope": operation_spec.execution_scope,
                        "execution_route": route,
                        "environment_status": environment,
                        "numerical_equivalence": "not_applicable" if route in {
                            "delegated", "literature_candidate",
                        } else "unverified",
                        "capabilities": operation_spec.capabilities,
                        "supported_backends": operation_spec.supported_backends,
                        "handler_backends": sorted(operation_spec.backend_handler_factories),
                        "artifact_contract": operation_spec.artifact_contract,
                        "allow_reviewed_noop": operation_spec.allow_reviewed_noop,
                        "blocked_reason": operation_spec.blocked_reason,
                    }
                    if operation_spec is not None
                    else None
                ),
            }
        )
    if include_legacy:
        return templates
    by_id = {template["id"]: template for template in templates}
    variant_ids = {variant_id for items in variants.values() for variant_id in items}
    for legacy_id, primary_id in legacy_ids.items():
        by_id[primary_id].setdefault("legacy_template_ids", []).append(legacy_id)
    for primary_id, items in variants.items():
        by_id[primary_id]["variants"] = [by_id[item] for item in items]
    return [template for template in templates if template["id"] not in variant_ids]


@contextmanager
def _local_atom_errors() -> Iterator[None]:
    from fnirs_flow.application.atom_imports import AtomConflict

    try:
        yield
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="WebUI-managed Atom template not found.") from exc
    except AtomConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        detail = f"{'.'.join(map(str, first['loc']))} — {first['msg']}"
        raise HTTPException(status_code=422, detail=detail) from exc
    except (ValueError, TypeError, SyntaxError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail=f"Invalid Atom declaration. {str(exc)[:300]}") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not access the local Atom directory.") from exc


@router.post("/api/atom-templates/import", response_model=list[AtomImportItem])
def import_atom_templates(request: AtomImportRequest) -> list[AtomImportItem]:
    """Check or register declarations and single-file Python Atoms shared by this server."""
    from fnirs_flow.application.atom_imports import import_atom_declarations

    with _local_atom_errors():
        return import_atom_declarations(request)


@router.get("/api/atom-templates/local", responses={200: {"headers": {
    "ETag": {"description": "Template version to send in If-Match", "schema": {"type": "string"}},
}}})
def get_local_atom_template(template_id: str, response: Response) -> dict[str, Any]:
    """Read one WebUI-managed JSON preset without expanding registry defaults."""
    from fnirs_flow.application.atom_imports import read_preset

    with _local_atom_errors():
        declaration, version = read_preset(template_id)
    response.headers["ETag"] = f'"{version}"'
    response.headers["Cache-Control"] = "no-store"
    return declaration


def _expected_version(if_match: str | None) -> str:
    if not if_match or len(if_match) < 3 or not (if_match.startswith('"') and if_match.endswith('"')):
        raise HTTPException(status_code=428, detail="Open the template before making changes.")
    return if_match[1:-1]


@router.put("/api/atom-templates/local", status_code=204)
def update_local_atom_template(
    template_id: str, declaration: dict[str, Any], if_match: str | None = Header(default=None),
) -> Response:
    """Replace one preset without changing its ID or existing Flow nodes."""
    from fnirs_flow.application.atom_imports import change_preset

    with _local_atom_errors():
        change_preset(template_id, _expected_version(if_match), declaration)
    return Response(status_code=204)


@router.delete("/api/atom-templates/local", status_code=204)
def delete_local_atom_template(template_id: str, if_match: str | None = Header(default=None)) -> Response:
    """Remove a preset and leave other members of its batch intact."""
    from fnirs_flow.application.atom_imports import change_preset

    with _local_atom_errors():
        change_preset(template_id, _expected_version(if_match))
    return Response(status_code=204)


@router.get("/api/atom-templates/export", response_model=AtomSource)
def export_atom_template(template_id: str) -> AtomSource:
    """Download the selected template, including managed Python implementations."""
    from fnirs_flow.application.atom_imports import export_atom_source

    try:
        return export_atom_source(template_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Atom not found.") from exc
    except (ValueError, OSError, SyntaxError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/atom-registry-status")
async def atom_registry_status() -> dict[str, Any]:
    """Return the current built-in, literature, and local Atom composition state."""
    from fnirs_flow.registry.atom_templates import refresh_method_atom_templates

    return refresh_method_atom_templates()


@router.get("/api/empty-marker-specs", response_model=list[EmptyMarkerSpec])
async def list_empty_marker_specs() -> list[dict[str, Any]]:
    from fnirs_flow.flow.empty_markers import empty_marker_specs_json

    return cast(list[dict[str, Any]], empty_marker_specs_json())


@router.get("/api/flow-checklists", response_model=list[FlowChecklistSummary])
async def list_checklists() -> list[dict[str, Any]]:
    from fnirs_flow.flow.checklists import list_flow_checklists

    return cast(list[dict[str, Any]], list_flow_checklists())


@router.get("/api/flow-checklists/{scenario_id}", response_model=FlowChecklist)
async def get_checklist(scenario_id: str) -> dict[str, Any]:
    from fnirs_flow.flow.checklists import checklist_to_dict, get_flow_checklist

    checklist = get_flow_checklist(scenario_id)
    if checklist is None:
        raise HTTPException(status_code=404, detail="Checklist not found")
    return cast(dict[str, Any], checklist_to_dict(checklist))
