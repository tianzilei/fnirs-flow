"""Shared operation contracts that do not depend on concrete handlers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from fnirs_flow.flow.operation_parameters import OPERATION_ALIASES as OPERATION_ALIASES
from fnirs_flow.flow.operation_parameters import canonical_operation as canonical_operation

PRIMARY_OBSERVATION_PORTS = frozenset({
    "input_data", "observations", "haemoglobin", "hb_data", "od_data", "raw_data", "p_values",
})


def resolve_atom_backend_id(atom: dict[str, Any], default_backend_id: str) -> str:
    """Return the atom backend, treating missing/null backend ids as default."""
    return atom.get("backend_id") or default_backend_id


class OperationHandler(Protocol):
    spec: OperationSpec

    def execute(self, context: Any) -> Any: ...


@dataclass
class OperationContext:
    adapter: Any
    raw: Any
    parameters: dict[str, Any]
    service: Any = None


def resolve_observations(context: OperationContext) -> Any:
    """Bind an explicit observation value or the Atom's primary input edge."""
    inputs = context.parameters.get("_inputs", {})
    connected = [inputs[name] for name in inputs.keys() & PRIMARY_OBSERVATION_PORTS]
    if len(connected) > 1 or (connected and "observations" in context.parameters):
        raise ValueError("OBSERVATIONS_AMBIGUOUS: choose one input edge or configured observation value.")
    return connected[0] if connected else context.parameters.get("observations", context.raw)


class CallableOperationHandler:
    def __init__(self, spec: OperationSpec, callback: Callable[[OperationContext], Any]) -> None:
        self.spec = spec
        self.callback = callback

    def execute(self, context: OperationContext) -> Any:
        return self.callback(context)


@dataclass
class OperationSpec:
    operation_id: str
    category: str = ""
    input_schemas: list[str] = field(default_factory=list)
    output_schemas: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    execution_scope: str = "run"
    supported_backends: list[str] = field(default_factory=list)
    artifact_contract: dict[str, Any] = field(default_factory=dict)
    allow_reviewed_noop: bool = False
    handler_factory: Callable[..., OperationHandler] | None = None
    backend_handler_factories: dict[str, Callable[..., OperationHandler]] = field(default_factory=dict)
    contract_variants: dict[str, dict[str, Any]] = field(default_factory=dict)
    execution_route: str = "dedicated_handler"
    blocked_reason: str | None = None

    def handler_factory_for(self, backend_id: str | None = None) -> Callable[..., OperationHandler] | None:
        if backend_id and backend_id in self.backend_handler_factories:
            return self.backend_handler_factories[backend_id]
        if backend_id and self.supported_backends and backend_id not in self.supported_backends:
            return None
        return self.handler_factory
