"""Versioned Flow payload conversion at the persistence boundary.

The domain model is canonical ``flow_atoms``/``atom_type``. Legacy ``nodes``
and ``type`` fields are accepted only when crossing this module.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from fnirs_flow.flow.models import FlowGraph
from fnirs_flow.flow.operation_parameters import is_legacy_mne_ar1_label

CURRENT_SCHEMA_VERSION = "0.4.0"
_LEGACY_READINESS = {"warning": "needs_attention", "executed": "configured", "failed": "configured"}


def _normalize_atom_status(item: dict[str, Any]) -> None:
    if "status" not in item:
        return
    status = item.pop("status")
    if status == "quarantined":
        if item.get("security_status") != "blocked":
            item["security_status"] = "quarantined"
    else:
        readiness = _LEGACY_READINESS.get(status, status) if isinstance(status, str) else status
        item.setdefault("readiness_status", readiness)
        if status in ("executed", "failed"):
            item.setdefault("execution_status", status)


def _uses_legacy_mne_solver(flow: dict[str, Any]) -> bool:
    if flow.get("schema_version") not in ("0.1.0", "0.2.0"):
        return False
    semantics = flow.get("data_semantics", {})
    solver = flow.get("solver", {})
    return (
        isinstance(semantics, dict)
        and semantics.get("branch", "raw_intensity_or_snirf") == "raw_intensity_or_snirf"
        and isinstance(solver, dict)
        and solver.get("requested", "ols") == "ols"
        and solver.get("confirmatory") is not True
    )


def _normalize_legacy_mne_solver(item: dict[str, Any]) -> None:
    config = item.get("config")
    metadata = item.get("metadata", {})
    binding = item.get("backend_binding")
    if not isinstance(config, dict) or not isinstance(metadata, dict):
        return
    if binding is not None and (
        not isinstance(binding, dict) or binding.get("operation") != "first_level_glm"
    ):
        return
    if item.get("execution_trust_level", "builtin_managed") != "builtin_managed":
        return
    if is_legacy_mne_ar1_label(
        item.get("operation") or config.get("operation", item.get("atom_type")),
        config,
        origin=item.get("origin", "builtin"),
        backend_id=binding.get("backend_id") if binding is not None else None,
    ):
        config["noise_model"] = "ols"
        item["metadata"] = {**metadata, "legacy_noise_model": "ar1"}


def normalize_flow_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize historical Flow JSON into one canonical in-memory shape."""
    result = deepcopy(payload)
    if "flow_atoms" not in result and "nodes" in result:
        if not isinstance(result["nodes"], list):
            raise ValueError("Legacy Flow field 'nodes' must be a list")
        result["flow_atoms"] = result["nodes"]
    result.pop("nodes", None)
    atoms = result.get("flow_atoms")
    if isinstance(atoms, list):
        uses_legacy_mne_solver = _uses_legacy_mne_solver(result)
        normalized: list[Any] = []
        for atom in atoms:
            if not isinstance(atom, dict):
                normalized.append(atom)
                continue
            item = dict(atom)
            if "atom_type" not in item and item.get("type"):
                item["atom_type"] = item["type"]
            item.pop("type", None)
            _normalize_atom_status(item)
            if uses_legacy_mne_solver:
                _normalize_legacy_mne_solver(item)
            normalized.append(item)
        result["flow_atoms"] = normalized
    result.setdefault("schema_version", CURRENT_SCHEMA_VERSION)
    return result


def serialize_flow_payload(flow: FlowGraph, *, schema_version: str | None = None) -> dict[str, Any]:
    """Serialize a canonical Flow to the requested persistence schema."""
    version = schema_version or flow.schema_version or CURRENT_SCHEMA_VERSION
    data = flow.model_dump(mode="json", exclude_none=True)
    atoms = data.pop("flow_atoms", [])
    if schema_version == "0.1.0":
        data["nodes"] = [
            {**{key: value for key, value in atom.items() if key != "atom_type"}, "type": atom.get("atom_type", "")}
            for atom in atoms
        ]
    else:
        data["flow_atoms"] = atoms
    data["schema_version"] = version
    return data


def load_canonical_flow(payload: dict[str, Any]) -> FlowGraph:
    """Deserialize a historical or current payload into the canonical model."""
    normalized = normalize_flow_payload(payload)
    return FlowGraph.model_validate(normalized)
