"""Flow compiler: compiles flow.json into plan.json, execution_dag.json, and manifests.

MethodAtom-first: compilation populates atom_id, atom_type, template_id, and operation
on each DagNode for full traceability.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from fnirs_flow.compiler.execution_dag import DagNode, ExecutionDag
from fnirs_flow.compiler.manifests import (
    write_adapter_manifest,
    write_artifact_manifest,
    write_method_atom_manifest,
    write_reporting_checklist,
    write_reproducibility_manifest,
    write_risk_register,
)
from fnirs_flow.dependencies.models import PlanStatus
from fnirs_flow.dependencies.resolver import resolve_dependencies
from fnirs_flow.execution.operations import create_default_registry
from fnirs_flow.flow.empty_markers import normalize_empty_markers
from fnirs_flow.flow.models import FlowGraph
from fnirs_flow.flow.serialization import load_canonical_flow
from fnirs_flow.infrastructure.filesystem import remove_macos_metadata_paths
from fnirs_flow.validation.api import validate_flow

GROUP_SCOPE_OPERATIONS = {
    "participant_table_input",
    "participant_metadata_validate",
    "participant_metadata_join",
    "group_design_matrix",
    "group_level_glm",
    "group_glm_nirs_spm",
    "group_contrast",
    "group_summary",
    "combat_harmonization",
    "site_covariate_glm",
    "linear_mixed_effects_glm",
}

PROJECT_SCOPE_OPERATIONS = {"project_report", "package_export"}


class CompileResult:
    def __init__(
        self,
        flow_graph: FlowGraph,
        plan: dict[str, Any],
        execution_dag: ExecutionDag,
        outdir: Path,
    ):
        self.flow_graph = flow_graph
        self.plan = plan
        self.execution_dag = execution_dag
        self.outdir = outdir


def _plan_atom_record(node: DagNode) -> dict[str, Any]:
    """Return the auditable Atom record used by plan.json chains."""
    return {
        "atom_id": node.atom_id,
        "atom_type": node.atom_type,
        "operation": node.operation,
        "template_id": node.template_id,
        "description": node.description,
        "reference": node.reference,
        "tags": node.tags,
        "origin": node.origin,
        "execution_trust_level": node.execution_trust_level,
        "security_status": node.security_status,
        "capability_manifest": node.capability_manifest,
        "parameters": node.parameters,
        "evidence_refs": node.evidence_refs,
    }


def _topological_layers(flow: FlowGraph) -> list[list[str]]:
    """Compute topological execution layers. Raises ValueError if cycle detected."""
    adjacency: dict[str, list[str]] = defaultdict(list)
    node_ids = {n.id for n in flow.flow_atoms}
    in_degree: dict[str, int] = {n.id: 0 for n in flow.flow_atoms}

    for edge in flow.edges:
        # Skip edges referencing non-existent nodes (ghost edges)
        if edge.source not in node_ids or edge.target not in node_ids:
            continue
        adjacency[edge.source].append(edge.target)
        in_degree[edge.target] += 1

    layers: list[list[str]] = []
    queue = [nid for nid, deg in in_degree.items() if deg == 0]

    while queue:
        layers.append(sorted(queue))
        next_queue: list[str] = []
        for node_id in queue:
            for neighbor in adjacency.get(node_id, []):
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    next_queue.append(neighbor)
        queue = next_queue

    # Check for cycles (nodes not in any layer)
    nodes_in_layers = {nid for layer in layers for nid in layer}
    all_nodes = set(in_degree.keys())
    cycle_nodes = all_nodes - nodes_in_layers
    if cycle_nodes:
        raise ValueError(f"Cycle detected in flow graph. Nodes involved: {cycle_nodes}")

    return layers


def _validate_cross_backend_edges(
    dag_nodes: list[DagNode],
    edges: list[Any],
) -> None:
    """Validate cross-backend adapter edges.

    §7.2: Cross-backend edges must pass through an explicit
    AdapterDefinition or a persisted data boundary. MNE objects must not be
    passed directly to Cedalion MethodAtoms. Compilation must fail when no
    validated bridge adapter exists.

    Raises ValueError if cross-backend edge found without explicit adapter.
    """
    # Build node_id -> backend_id map
    node_backend: dict[str, str | None] = {}
    node_adapter: dict[str, str | None] = {}
    for node in dag_nodes:
        node_backend[node.atom_id] = node.backend_id
        node_adapter[node.atom_id] = node.adapter_id

    # Check each edge
    cross_backend_edges: list[dict[str, Any]] = []
    for edge in edges:
        source = edge.source if hasattr(edge, "source") else edge.get("source", "")
        target = edge.target if hasattr(edge, "target") else edge.get("target", "")

        source_backend = node_backend.get(source)
        target_backend = node_backend.get(target)

        # Skip if either node has no backend
        if source_backend is None or target_backend is None:
            continue

        # Skip if same backend
        if source_backend == target_backend:
            continue

        # Cross-backend edge detected
        # Check if target node has an explicit adapter binding
        target_adapter = node_adapter.get(target)
        if target_adapter is None:
            cross_backend_edges.append(
                {
                    "source": source,
                    "target": target,
                    "source_backend": source_backend,
                    "target_backend": target_backend,
                }
            )

    # Block if cross-backend edges without adapters found
    if cross_backend_edges:
        error_lines = ["Cross-backend edges detected without explicit adapter bindings:"]
        for edge in cross_backend_edges:
            error_lines.append(
                f"  {edge['source']} ({edge['source_backend']}) -> {edge['target']} ({edge['target_backend']})"
            )
        error_lines.append("")
        error_lines.append(
            "Cross-backend data flow requires an explicit AdapterDefinition or "
            "data serialization boundary. Add an adapter binding to the target node."
        )
        raise ValueError("\n".join(error_lines))


def compile_flow(flow_dict: dict[str, Any], outdir: str | Path) -> CompileResult:
    """Compile a flow dict into plan.json, execution_dag.json, and manifest files.

    Outputs are written to ``outdir/compiled/`` following the derivatives-style
    layout convention.
    """
    outdir = Path(outdir)
    compiled_dir = outdir / "compiled"
    compiled_dir.mkdir(parents=True, exist_ok=True)

    flow_dict = normalize_empty_markers(flow_dict)

    # The study design is the authoritative condition/contrast contract.  Copy
    # it into the executable atoms so runtime event parsing does not silently
    # fall back to per-run first-occurrence ordering.
    study_design = flow_dict.get("study_design", {})
    conditions = study_design.get("conditions", [])
    contrasts = study_design.get("contrasts", [])
    declared_condition_names = [
        str(condition.get("name", "")).strip()
        for condition in conditions
        if isinstance(condition, dict) and str(condition.get("name", "")).strip()
    ]
    excluded_event_conditions = [
        str(value).strip()
        for value in study_design.get("excluded_event_conditions", [])
        if str(value).strip()
    ]

    # Parse flow
    flow = load_canonical_flow(flow_dict)

    # Validate: errors (schema/graph) = hard fail, fatal risks = hard fail
    report = validate_flow(flow_dict)
    if not report.is_valid:
        raise ValueError(f"Flow has validation errors: {report.errors}")
    if report.has_fatal_risks:
        raise ValueError(f"Flow has fatal risks: {[r.message for r in report.risks if r.severity == 'fatal']}")

    # Build execution DAG (will raise ValueError if cycles exist)
    layers = _topological_layers(flow)
    node_map = {n.id: n for n in flow.flow_atoms}

    dag_nodes: list[DagNode] = []
    operation_registry = create_default_registry()
    for layer in layers:
        for nid in layer:
            node = node_map[nid]
            # Find dependencies from edges
            deps = [e.source for e in flow.edges if e.target == nid]
            # Find adapter for this node
            adapter_id = None
            if node.adapter_bindings:
                adapter_id = node.adapter_bindings[0].definition_id

            # Find backend binding
            backend_id = None
            backend_operation = None
            backend_version_spec = None
            dependency_profile_id = None
            required_capabilities: list[str] = []
            dependency_optional = False
            if node.backend_binding:
                backend_id = node.backend_binding.backend_id
                backend_operation = node.backend_binding.operation
                backend_version_spec = node.backend_binding.version_spec
                dependency_profile_id = node.backend_binding.dependency_profile_id
                required_capabilities = list(node.backend_binding.required_capabilities)

            # MethodAtom-level dependency declarations
            if node.dependency_profile_id:
                dependency_profile_id = node.dependency_profile_id
            if node.required_capabilities:
                required_capabilities = list(node.required_capabilities)
            dependency_optional = node.dependency_optional

            # MethodAtom-first: populate atom fields
            atom_type = node.atom_type
            operation = node.operation or node.config.get("operation", atom_type)
            execution_scope = node.execution_scope
            if "execution_scope" in node.config:
                execution_scope = str(node.config["execution_scope"])
            elif operation in GROUP_SCOPE_OPERATIONS or atom_type in GROUP_SCOPE_OPERATIONS:
                execution_scope = "group"
            elif operation in PROJECT_SCOPE_OPERATIONS or atom_type in PROJECT_SCOPE_OPERATIONS:
                execution_scope = "project"

            operation_errors = operation_registry.validate_execution(
                str(operation),
                scope=execution_scope,
                backend_id=backend_id,
                required_capabilities=set(required_capabilities),
                require_handler=True,
            )
            if operation_errors:
                raise ValueError("Invalid operation contract: " + "; ".join(operation_errors))

            parameters = dict(node.config)
            if operation == "build_design_matrix" and declared_condition_names:
                parameters["conditions"] = declared_condition_names
                if excluded_event_conditions:
                    parameters["excluded_event_conditions"] = excluded_event_conditions
            elif operation == "estimate_contrast" and contrasts:
                # Preserve an explicit atom-level selection when present, but
                # enrich matching contrasts with their condition-name order.
                atom_contrasts = parameters.get("contrasts")
                selected = atom_contrasts if isinstance(atom_contrasts, list) else contrasts
                contract_by_name = {
                    str(item.get("name", "")): item for item in contrasts if isinstance(item, dict)
                }
                enriched_contrasts = []
                for item in selected:
                    if not isinstance(item, dict):
                        enriched_contrasts.append(item)
                        continue
                    enriched = dict(item)
                    contract = contract_by_name.get(str(item.get("name", "")), {})
                    if "conditions" not in enriched and isinstance(contract, dict):
                        enriched["conditions"] = contract.get("conditions", declared_condition_names)
                    enriched_contrasts.append(enriched)
                parameters["contrasts"] = enriched_contrasts

            dag_nodes.append(
                DagNode(
                    atom_id=nid,
                    atom_type=atom_type,
                    template_id=node.template_id,
                    operation=operation,
                    description=node.description,
                    reference=node.reference,
                    tags=list(node.tags),
                    template_snapshot=dict(node.template_snapshot),
                    origin=(node.origin.value if hasattr(node.origin, "value") else str(node.origin)),
                    execution_trust_level=(
                        node.execution_trust_level.value
                        if hasattr(node.execution_trust_level, "value")
                        else str(node.execution_trust_level)
                    ),
                    security_status=(
                        node.security_status.value
                        if hasattr(node.security_status, "value")
                        else str(node.security_status)
                    ),
                    capability_manifest=(
                        node.capability_manifest.model_dump(mode="json")
                        if node.capability_manifest
                        else None
                    ),
                    category=(node.category.value if hasattr(node.category, "value") else str(node.category)),
                    execution_scope=execution_scope,
                    adapter_id=adapter_id,
                    backend_id=backend_id,
                    backend_operation=backend_operation,
                    backend_version_spec=backend_version_spec,
                    dependency_profile_id=dependency_profile_id,
                    required_capabilities=required_capabilities,
                    dependency_optional=dependency_optional,
                    parameters=parameters,
                    evidence_refs=list(node.evidence_refs),
                    dependencies=deps,
                )
            )

    execution_dag = ExecutionDag(
        flow_id=flow.flow_id,
        atoms=dag_nodes,
        edges=[{"source": e.source, "target": e.target,
                "source_handle": e.source_handle, "target_handle": e.target_handle} for e in flow.edges],
        execution_layers=layers,
    )

    # §7.2: Validate cross-backend adapter edges
    _validate_cross_backend_edges(dag_nodes, flow.edges)

    # Build plan.json
    plan = {
        "schema_version": "0.2.0",
        "flow_id": flow.flow_id,
        "name": flow.name,
        "description": flow.description,
        "metadata": flow.metadata.model_dump(exclude_none=True),
        "project": {},
        "dataset": {},
        "study_design": study_design,
        "data_semantics": flow.data_semantics.model_dump(),
        "solver": flow.solver.model_dump(),
        "processed_hb": flow.processed_hb,
        "acquisition": {},
        "conditions": conditions,
        "contrasts": contrasts,
        "method_atoms": [_plan_atom_record(n) for n in dag_nodes],
        "preprocessing_atoms": [
            _plan_atom_record(n)
            for n in dag_nodes
            if n.category == "preprocessing"
        ],
        "analysis_atoms": [
            _plan_atom_record(n)
            for n in dag_nodes
            if n.category == "analysis"
        ],
        "output_atoms": [
            _plan_atom_record(n)
            for n in dag_nodes
            if n.category == "output"
        ],
        "roi_definitions": [],
        "validation": {},
        "execution": {
            "total_steps": len(dag_nodes),
            "execution_layers": layers,
            "scopes": {
                "run": [n.atom_id for n in dag_nodes if n.execution_scope == "run"],
                "subject": [n.atom_id for n in dag_nodes if n.execution_scope == "subject"],
                "group": [n.atom_id for n in dag_nodes if n.execution_scope == "group"],
                "project": [n.atom_id for n in dag_nodes if n.execution_scope == "project"],
            },
        },
        "exports": {},
    }

    # Reject incompatible backend combinations before publishing compiled files.
    dag_dict = execution_dag.model_dump()
    dep_plan = resolve_dependencies(dag_dict, flow_id=flow.flow_id)
    if dep_plan.status == PlanStatus.BLOCKED:
        raise ValueError(dep_plan.format_user_error())

    # Write outputs to compiled/ subdirectory
    (compiled_dir / "flow.json").write_text(
        json.dumps(flow.model_dump(mode="json", exclude_none=True), indent=2),
        encoding="utf-8",
    )
    (compiled_dir / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    (compiled_dir / "execution_dag.json").write_text(json.dumps(execution_dag.model_dump(), indent=2), encoding="utf-8")

    if flow.metadata.ai_generation is not None:
        ai_generation = flow.metadata.ai_generation
        confirmation_record = {
            "flow_id": flow.flow_id,
            "required": ai_generation.requires_user_confirmation,
            "confirmed": ai_generation.confirmed_parameters,
            "pending": ai_generation.pending_confirmations,
            "confirmed_by": ai_generation.confirmed_by,
            "confirmed_at": ai_generation.confirmed_at,
        }
        (compiled_dir / "parameter_confirmation_record.json").write_text(
            json.dumps(confirmation_record, indent=2),
            encoding="utf-8",
        )

    # Persist the read-only dependency resolution above.
    (compiled_dir / "dependency_plan.json").write_text(
        json.dumps(dep_plan.model_dump(), indent=2, default=str),
        encoding="utf-8",
    )

    # Write manifests (reuse report from validation above)
    write_adapter_manifest(flow, compiled_dir)
    write_method_atom_manifest(flow, compiled_dir)
    write_risk_register(report.risks, compiled_dir)
    write_reporting_checklist(compiled_dir)
    write_artifact_manifest([], compiled_dir)
    write_reproducibility_manifest(compiled_dir)
    remove_macos_metadata_paths(compiled_dir)

    return CompileResult(
        flow_graph=flow,
        plan=plan,
        execution_dag=execution_dag,
        outdir=compiled_dir,
    )
