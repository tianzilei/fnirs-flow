"""AI draft flow generator: template-based flow creation with AI metadata."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from fnirs_flow.ai.parameter_contract import populate_parameter_reviews
from fnirs_flow.flow.atoms import Position
from fnirs_flow.flow.operation_parameters import canonical_operation
from fnirs_flow.flow.port_schemas import schema_accepts
from fnirs_flow.registry.atom_templates import method_atom_catalog
from fnirs_flow.registry.node_library import MethodAtomLibrary, create_builtin_library
from fnirs_flow.registry.presets import create_builtin_preset_library
from fnirs_flow.registry.scenarios import ScenarioRegistry
from fnirs_flow.resources import load_example_flow

TEMPLATE_ALIASES = {
    "filtering": "bandpass_filter",
    "motion_correction": "tddr_motion_correction",
}

TASK_GLM_TEMPLATE_ORDER = [
    ("dataset_discovery", "dataset_discovery"),
    ("read_run", "read_run"),
    ("study_design", "study_design"),
    ("event_extraction", "event_extraction"),
    ("optical_density", "optical_density"),
    ("bad_channel_detection", "bad_channel_detection"),
    ("motion_correction", "tddr_motion_correction"),
    ("filtering", "bandpass_filter"),
    ("beer_lambert_law", "beer_lambert_law"),
    ("short_channel_regression", "short_channel_regression"),
    ("design_matrix", "design_matrix"),
    ("first_level_glm", "first_level_glm"),
    ("contrast", "contrast"),
    # Channel and ROI outputs consume contrast results. The standalone
    # correction requires an explicitly selected p-value family as input.
    ("channel_output", "channel_output"),
    ("roi_output", "roi_output"),
]

GENERAL_REVIEW_OPERATIONS = {
    "motion_correction", "filtering", "build_design_matrix", "first_level_glm", "estimate_contrast",
}


def _scenario_template_plan(scenario_id: str, required_atom_types: list[str]) -> list[tuple[str, str]]:
    if scenario_id == "task":
        return TASK_GLM_TEMPLATE_ORDER

    plan = [(atom_type, TEMPLATE_ALIASES.get(atom_type, atom_type)) for atom_type in required_atom_types]
    atom_types = [atom_type for atom_type, _ in plan]
    if "dataset_discovery" in atom_types and "optical_density" in atom_types and "read_run" not in atom_types:
        insert_at = atom_types.index("dataset_discovery") + 1
        plan.insert(insert_at, ("read_run", "read_run"))
    return plan


def _default_task_contrasts(conditions: list[str], modeled: list[str]) -> list[dict[str, Any]]:
    if len(conditions) < 2:
        return []
    control = next((condition for condition in conditions if condition.lower() == "control"), conditions[-1])
    return [
        {
            "name": f"{condition}_vs_{control}",
            "condition": condition,
            "baseline": control,
            "conditions": modeled,
            "weights": [int(name == condition) - int(name == control) for name in modeled],
        }
        for condition in conditions
        if condition != control
    ]


def _connect_schema_matched_ports(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    edges: list[dict[str, Any]] = []
    for target_index, target in enumerate(nodes):
        target_ports = [
            port for port in target.get("ports", []) if port.get("direction") == "in" and port.get("required", True)
        ]
        for target_port in target_ports:
            target_schema = target_port.get("schema")
            source_match: tuple[dict[str, Any], dict[str, Any]] | None = None
            for source in reversed(nodes[:target_index]):
                source_port = next(
                    (
                        port
                        for port in source.get("ports", [])
                        if port.get("direction") == "out" and isinstance(port.get("schema"), str)
                        and isinstance(target_schema, str) and schema_accepts(port["schema"], target_schema)
                    ),
                    None,
                )
                if source_port is not None:
                    source_match = (source, source_port)
                    break
            if source_match is None:
                continue
            source, source_port = source_match
            edges.append(
                {
                    "id": (f"e_{source['id']}_{source_port['name']}_{target['id']}_{target_port['name']}"),
                    "source": source["id"],
                    "target": target["id"],
                    "source_handle": source_port["name"],
                    "target_handle": target_port["name"],
                }
            )
    return edges


def _unconnected_required_inputs(
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
) -> list[str]:
    connected_targets = {(edge["target"], edge.get("target_handle")) for edge in edges}
    missing: list[str] = []
    for node in nodes:
        for port in node.get("ports", []):
            if port.get("direction") != "in" or not port.get("required", True):
                continue
            target = (node["id"], port.get("name"))
            if target not in connected_targets:
                missing.append(f"{node['id']}.{port.get('name')}")
    return missing


def generate_draft_flow(
    scenario_id: str,
    *,
    study_name: str = "",
    data_format: str = "snirf",
    conditions: list[str] | None = None,
    model_conditions: list[str] | None = None,
    model_name: str = "template_based",
    assumptions: list[str] | None = None,
    user_confirmations: list[str] | None = None,
) -> dict[str, Any]:
    """Generate a candidate flow JSON from a scenario template.

    This is a template-based draft generator (not LLM-powered).
    It uses scenario definitions and preset libraries to create
    a valid starting flow that requires user review.

    Args:
        scenario_id: One of: task, resting_state, machine_learning, etc.
        study_name: Human-readable study name.
        data_format: Data format (snirf, nirx, hitachi, etc.)
        conditions: Planned comparison conditions for task-based designs.
        model_conditions: Ordered model labels, including any additional recorded regressors.
        model_name: Accepted for compatibility with callers of the template builder.
        assumptions: List of assumptions made during generation.
        user_confirmations: Items requiring user confirmation.

    Returns:
        A flow dict with AI generation metadata.
    """
    if data_format.casefold() == "vendor_processed_hb":
        flow = load_example_flow("vendor_processed_hb_flow.json")
        flow["flow_id"] = f"draft-processed-hb-{uuid.uuid4().hex[:8]}"
        flow["name"] = study_name or "Vendor-processed Hb draft"
        flow["metadata"]["ai_generation"] = {
            "generated_by": "template_based",
            "generation_source": "template",
            "model": "template_based",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "input_summary": "Vendor-processed Hb from the frozen manifest",
            "assumptions": ["Signal is vendor-processed Hb. Absolute units are unverified.", *(assumptions or [])],
            "requires_user_confirmation": [
                "Verify the frozen event and contrast definitions and vendor-processed Hb provenance.",
                *(user_confirmations or []),
            ],
            "confirmed_parameters": [],
            "not_used_for_execution": True,
        }
        populate_parameter_reviews(flow)
        return flow

    if data_format.casefold() not in {"snirf", "bids-snirf"}:
        raise ValueError("The raw-signal Flow templates require SNIRF or BIDS-SNIRF recordings.")

    registry = ScenarioRegistry()
    scenario = registry.get(scenario_id)
    if scenario is None:
        raise ValueError(f"Unknown scenario: {scenario_id}. Available: {list(registry._scenarios.keys())}")

    templates, _, _ = method_atom_catalog(create_builtin_library().all())
    node_lib = MethodAtomLibrary()
    node_lib.register_many(templates)
    preset_lib = create_builtin_preset_library()

    planned_conditions = list(dict.fromkeys(conditions or []))
    confirmed_conditions = list(dict.fromkeys(model_conditions or planned_conditions))
    if not set(planned_conditions).issubset(confirmed_conditions):
        raise ValueError("Every planned comparison condition must be in the task model.")
    contrasts = _default_task_contrasts(planned_conditions, confirmed_conditions)

    # Build nodes from the scenario. The task template is an executable
    # default path; broad optional branches that need unavailable external
    # inputs (physiology/confounds/etc.) stay in the library for manual use.
    nodes: list[dict[str, Any]] = []
    default_confirmations = []
    template_plan = _scenario_template_plan(scenario_id, scenario.required_atom_types)
    missing_templates = [
        f"{atom_type} ({template_id})" for atom_type, template_id in template_plan if node_lib.get(template_id) is None
    ]
    if missing_templates:
        raise ValueError(
            f"Scenario '{scenario_id}' references unavailable required MethodAtom templates: "
            + ", ".join(missing_templates)
        )

    for index, (atom_type, template_id) in enumerate(template_plan):
        template = node_lib.get(template_id)
        if template is None:
            raise ValueError(f"Unavailable required MethodAtom template: {template_id}")

        node_id = f"n_{atom_type}"

        # Apply default presets
        params: dict[str, Any] = {}
        for preset_role, preset_id in scenario.default_presets.items():
            preset = preset_lib.get(preset_id)
            if preset and atom_type in preset.applicable_atom_types:
                params.update(preset.parameters)
        if atom_type == "study_design" and confirmed_conditions:
            params["conditions"] = confirmed_conditions
            params["contrasts"] = contrasts
        if atom_type == "contrast" and contrasts:
            params["contrasts"] = contrasts

        atom = node_lib.create_atom(
            template_id,
            atom_id=node_id,
            position=Position(x=100 + (index % 6) * 220, y=120 + (index // 6) * 170),
            config_override=params,
        )
        if atom is None:
            raise ValueError(f"Could not instantiate required MethodAtom template: {template_id}")
        node = atom.model_dump(mode="json", by_alias=True, exclude_none=True)
        node["label"] = template.name
        node["readiness_status"] = "configured"

        # Mark high-impact atoms
        if canonical_operation(node["operation"]) in GENERAL_REVIEW_OPERATIONS:
            node["readiness_status"] = "needs_attention"
            default_confirmations.append(f"{node_id}: confirm parameters match study design")
        nodes.append(node)

    edges = _connect_schema_matched_ports(nodes)
    unconnected_inputs = _unconnected_required_inputs(nodes, edges)
    if unconnected_inputs:
        raise ValueError(
            f"Scenario '{scenario_id}' requires inputs not available in the built-in draft path: "
            + ", ".join(unconnected_inputs)
        )

    # Build assumptions
    default_assumptions = [
        f"Data format: {data_format}",
        f"Scenario: {scenario.name}",
    ]
    if conditions:
        default_assumptions.append(f"Modeled conditions: {', '.join(confirmed_conditions)}")
        additional = [label for label in confirmed_conditions if label not in planned_conditions]
        if additional:
            default_assumptions.append(
                f"Additional recorded model terms have zero contrast weights: {', '.join(additional)}."
            )
    elif scenario_id == "task":
        default_assumptions.append(
            "Task conditions and event mapping are pending. Fill them from the recorded event labels."
        )
    if contrasts and scenario_id == "task":
        default_assumptions.append("Template contrasts use control, or the last specified condition, as the reference.")
    all_assumptions = default_assumptions + (assumptions or [])

    # Build confirmations
    if scenario_id == "task":
        default_confirmations.append(
            "Verify condition names, event mapping, and contrast weights against the study design."
        )
    all_confirmations = default_confirmations + (user_confirmations or [])

    # Build flow
    now = datetime.now(timezone.utc).isoformat()
    flow = {
        "schema_version": "0.4.0",
        "flow_id": f"draft-{scenario_id}-{uuid.uuid4().hex[:8]}",
        "name": study_name or f"AI Draft: {scenario.name}",
        "description": f"Candidate flow based on {scenario.description}. Requires user review before execution.",
        "metadata": {
            "author": "fnirs-flow",
            "tags": [scenario_id, "template-draft"],
            "ai_generation": {
                "generated_by": "template_based",
                "generation_source": "template",
                "model": "template_based",
                "created_at": now,
                "input_summary": f"Scenario: {scenario_id}, format: {data_format}",
                "assumptions": all_assumptions,
                "requires_user_confirmation": all_confirmations,
                "confirmed_parameters": [],
                "not_used_for_execution": True,
            },
        },
        "flow_atoms": nodes,
        "edges": edges,
    }

    populate_parameter_reviews(flow)
    return flow
