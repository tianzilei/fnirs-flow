"""Shared port type compatibility and derived pass-through output types."""

from __future__ import annotations

from fnirs_flow.flow.models import AtomPort, FlowAtom, FlowGraph

SCHEMA_ALIASES = {
    "GLMResult": "GLMResults",
    "ContrastResult": "ContrastResults",
}


def schema_accepts(source: str, target: str) -> bool:
    """A typed input must handle every alternative offered by its source."""
    source_types = {SCHEMA_ALIASES.get(kind, kind) for kind in map(str.strip, source.split("|"))}
    target_types = {SCHEMA_ALIASES.get(kind, kind) for kind in map(str.strip, target.split("|"))}
    return source_types <= target_types


def resolve_passthrough_schemas(flow: FlowGraph) -> FlowGraph:
    """Resolve a pass-through output from its unique compatible input edge."""
    if not any(p.direction == "out" and p.port_schema == "same as input" for n in flow.flow_atoms for p in n.ports):
        return flow

    resolved = flow.model_copy(deep=True)
    nodes = {node.id: node for node in resolved.flow_atoms}

    def output_schema(node: FlowAtom, port: AtomPort, seen: set[str]) -> str:
        if port.port_schema != "same as input" or node.id in seen:
            return port.port_schema
        inputs = [p for p in node.ports if p.direction == "in"]
        if len(inputs) != 1:
            return port.port_schema
        incoming = [e for e in resolved.edges if e.target == node.id and e.target_handle == inputs[0].name]
        if len(incoming) != 1 or incoming[0].adapter_id:
            return port.port_schema
        edge = incoming[0]
        source = nodes.get(edge.source)
        source_port = next(
            (p for p in source.ports if p.direction == "out" and p.name == edge.source_handle), None,
        ) if source else None
        if source is None or source_port is None:
            return port.port_schema
        schema = output_schema(source, source_port, seen | {node.id})
        return schema if schema_accepts(schema, inputs[0].port_schema) else port.port_schema

    for node in resolved.flow_atoms:
        for port in node.ports:
            if port.direction == "out" and port.port_schema == "same as input":
                port.port_schema = output_schema(node, port, set())
    return resolved
