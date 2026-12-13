"""Resolve the compound ports of saved literature-derived GLM nodes."""

from __future__ import annotations

from fnirs_flow.flow.models import FlowGraph

_LEGACY_TEMPLATE_ID = "atom_first_level_glm"
_INPUTS_BY_SCHEMA = {"HaemoglobinData": "haemoglobin", "DesignMatrix": "design_matrix"}


def resolve_legacy_glm_ports(flow: FlowGraph) -> tuple[FlowGraph, list[str]]:
    """Return an execution view with typed links where the saved graph proves both inputs."""
    legacy_ids = {
        atom.id for atom in flow.flow_atoms
        if (atom.template_id or atom.metadata.get("template_id")) == _LEGACY_TEMPLATE_ID
        and (atom.operation or atom.atom_type) == "first_level_glm"
        and any(port.name == "input_data" and port.direction == "in" for port in atom.ports)
    }
    if not legacy_ids:
        return flow, []

    resolved = flow.model_copy(deep=True)
    atoms = {atom.id: atom for atom in resolved.flow_atoms}
    errors = []
    for atom in resolved.flow_atoms:
        if atom.id not in legacy_ids:
            continue
        input_ports = [port for port in atom.ports if port.direction == "in"]
        incoming = [edge for edge in resolved.edges if edge.target == atom.id]
        targets = {}
        for edge in incoming:
            if edge.target_handle != "input_data" or edge.adapter_id or edge.source not in atoms:
                continue
            upstream = next(
                (port for port in atoms[edge.source].ports
                 if port.direction == "out" and port.name == edge.source_handle),
                None,
            )
            if upstream and upstream.port_schema in _INPUTS_BY_SCHEMA:
                targets[edge.id] = _INPUTS_BY_SCHEMA[upstream.port_schema]
        if (
            len(input_ports) != 1
            or input_ports[0].port_schema != "HaemoglobinData + DesignMatrix"
            or input_ports[0].default is not None
            or len(incoming) != 2
            or set(targets.values()) != set(_INPUTS_BY_SCHEMA.values())
        ):
            errors.append(
                f"Atom '{atom.id}' uses a legacy First-Level GLM input that needs review. "
                "Replace it with First-Level GLM and connect exactly one haemoglobin output "
                "and one design matrix to the separate input ports."
            )
            continue

        atom.ports = [
            input_ports[0].model_copy(update={"name": name, "port_schema": schema})
            for schema, name in _INPUTS_BY_SCHEMA.items()
        ] + [
            port.model_copy(update={"name": "glm_results"})
            if port.name == "output_data" else port
            for port in atom.ports if port.direction == "out"
        ]
        for edge in resolved.edges:
            if edge.target == atom.id:
                edge.target_handle = targets[edge.id]
            if edge.source == atom.id and edge.source_handle == "output_data":
                edge.source_handle = "glm_results"

    return resolved, errors
