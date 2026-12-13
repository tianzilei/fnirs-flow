"""Core Flow models: FlowGraph, FlowAtom, FlowEdge, adapters, references.

MethodAtom-first naming convention:
  - FlowAtom       = business-level flow atom instance (legacy alias: FlowNode)
  - AtomPort       = input/output port on a FlowAtom (legacy alias: NodePort)
  - MethodAtomCategory = functional category of a MethodAtom (legacy alias: NodeCategory)
  - ReadinessStatus    = readiness state (legacy alias: NodeStatus)
  - ExecutionStatus    = execution state (new)
  - SecurityStatus     = security state (new)
  - MethodAtomOrigin   = origin of a MethodAtom (legacy alias: NodeOrigin)

GraphNode is reserved for graph implementation layer (React Flow, DAG).

Split status fields:
  - readiness_status: not_configured | configured | needs_attention | ready | blocked
  - execution_status: not_run | queued | running | executed | failed | skipped
  - security_status: trusted | needs_review | quarantined | blocked
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

# Import first-class models from atoms.py
from fnirs_flow.flow.atoms import (
    AdapterDefinition,
    AIGenerationMetadata,
    AtomPort,
    AtomReference,
    FlowAtom,
    FlowAtomStateContract,
    MethodAtomCategory,
    MethodAtomOrigin,
)

# ============================================================================
# Backward-compatible re-exports
# ============================================================================
# These aliases ensure existing code continues to work while new code
# can use the MethodAtom-first naming convention.

# Business-level atom instance (DEPRECATED: use FlowAtom)
FlowNode = FlowAtom

# Port on a FlowAtom (DEPRECATED: use AtomPort)
NodePort = AtomPort

# Functional category (DEPRECATED: use MethodAtomCategory)
NodeCategory = MethodAtomCategory

# Origin (DEPRECATED: use MethodAtomOrigin)
NodeOrigin = MethodAtomOrigin


# Legacy status enum - maps to ReadinessStatus for backward compatibility
class NodeStatus(str, Enum):
    """Legacy status enum. DEPRECATED: use ReadinessStatus, ExecutionStatus, or SecurityStatus."""

    NOT_CONFIGURED = "not_configured"
    CONFIGURED = "configured"
    WARNING = "warning"
    QUARANTINED = "quarantined"
    BLOCKED = "blocked"
    READY = "ready"
    EXECUTED = "executed"
    FAILED = "failed"


# State contract for a FlowAtom (DEPRECATED: use FlowAtomStateContract)
FlowAtomStateContractAlias = FlowAtomStateContract
NodeStateContract = FlowAtomStateContract

# Reference (DEPRECATED: use AtomReference)
NodeReference = AtomReference


# ============================================================================
# FlowGraph
# ============================================================================


class FlowEdge(BaseModel):
    id: str
    source: str
    target: str
    source_handle: str
    target_handle: str
    adapter_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    schema_version: str = "0.1.0"


class FlowOrderPolicy(BaseModel):
    """Risk acceptance switches for atom ordering and empty-link handling."""

    allow_order_violations: bool = False
    allow_empty_edges: bool = False


class FlowMetadata(BaseModel):
    created_at: str = ""
    modified_at: str = ""
    author: str = ""
    tags: list[str] = Field(default_factory=list)
    ai_generation: AIGenerationMetadata | None = None
    order_policy: FlowOrderPolicy = Field(default_factory=FlowOrderPolicy)
    checklist: dict[str, Any] = Field(default_factory=dict)


class DataSemantics(BaseModel):
    branch: str = "raw_intensity_or_snirf"
    signal_level: str = "raw_intensity_or_snirf"
    absolute_unit_verified: bool = False


class SolverContract(BaseModel):
    requested: str = "ols"
    fallback_policy: str = "forbid"
    confirmatory: bool = False


def _normalize_confirmation_numbers(value: Any) -> Any:
    """Keep a browser JSON round-trip from changing the digest of integral numbers."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _normalize_confirmation_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_confirmation_numbers(item) for item in value]
    return value


class FlowGraph(BaseModel):
    schema_version: str = "0.1.0"
    flow_id: str = ""
    name: str = ""
    description: str = ""
    flow_atoms: list[FlowAtom] = Field(default_factory=list)
    edges: list[FlowEdge] = Field(default_factory=list)
    adapter_registry: list[AdapterDefinition] = Field(default_factory=list)
    metadata: FlowMetadata = Field(default_factory=FlowMetadata)
    study_design: dict[str, Any] = Field(default_factory=dict)
    data_semantics: DataSemantics = Field(default_factory=DataSemantics)
    solver: SolverContract = Field(default_factory=SolverContract)
    processed_hb: dict[str, Any] = Field(default_factory=dict)

    def ai_confirmation_digest(self) -> str:
        """Hash the reviewed graph and confirmation scope independently of layout and audit data."""
        from fnirs_flow.flow.canonical_json import canonical_json_sha256
        from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters

        payload = self.model_dump(
            mode="json",
            exclude={
                "name": True,
                "description": True,
                "metadata": {
                    "created_at": True,
                    "modified_at": True,
                    "author": True,
                    "tags": True,
                    "ai_generation": True,
                    # The editor infers this navigation context when the canvas opens.
                    "checklist": {"scenario_id", "updated_at", "recommendation_source"},
                },
                "flow_atoms": {"__all__": {"position", "readiness_status", "execution_status"}},
            },
        )
        for atom in payload["flow_atoms"]:
            atom["required_capabilities"].sort()
            if atom["backend_binding"] is not None:
                atom["backend_binding"]["required_capabilities"].sort()
            operation = str(atom["operation"] or atom["config"].get("operation", atom["atom_type"]))
            atom["resolved_parameters"] = resolve_builtin_parameters(operation, atom["config"])
        payload["requires_user_confirmation"] = sorted(set(
            self.metadata.ai_generation.requires_user_confirmation if self.metadata.ai_generation else ()
        ))
        return canonical_json_sha256(_normalize_confirmation_numbers(payload))

    @property
    def nodes(self) -> list[FlowAtom]:
        """Deprecated read-only alias for source compatibility."""
        return self.flow_atoms

    def node_map(self) -> dict[str, FlowAtom]:
        return {n.id: n for n in self.flow_atoms}

    def edge_map(self) -> dict[str, FlowEdge]:
        return {e.id: e for e in self.edges}

    def get_node(self, node_id: str) -> FlowAtom | None:
        return self.node_map().get(node_id)

    def atom_map(self) -> dict[str, FlowAtom]:
        return {n.id: n for n in self.flow_atoms}

    def get_atom(self, atom_id: str) -> FlowAtom | None:
        """MethodAtom-first accessor."""
        return self.atom_map().get(atom_id)
