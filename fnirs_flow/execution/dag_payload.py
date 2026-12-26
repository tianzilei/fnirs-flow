"""Canonical execution-DAG payload conversion at the runtime boundary."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from fnirs_flow.flow.operation_parameters import LEGACY_MNE_OLS_SOURCE, is_legacy_mne_ar1_label


def normalize_execution_dag_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize legacy DAG JSON into the canonical atoms shape."""
    result = deepcopy(payload)
    used_legacy_nodes = result.get("atoms") is None and isinstance(result.get("nodes"), list)
    if used_legacy_nodes:
        result["atoms"] = result["nodes"]
    result.pop("nodes", None)
    atoms = result.get("atoms")
    if isinstance(atoms, list):
        normalized: list[Any] = []
        for atom in atoms:
            if not isinstance(atom, dict):
                normalized.append(atom)
                continue
            item = dict(atom)
            step_id = item.pop("step_id", None)
            node_type = item.pop("node_type", None)
            if item.get("atom_id") is None and step_id:
                item["atom_id"] = step_id
            if item.get("atom_type") is None and node_type:
                item["atom_type"] = node_type
            if (used_legacy_nodes or step_id and node_type) and result.get("schema_version", "0.1.0") == "0.1.0":
                _normalize_legacy_mne_solver(item)
            normalized.append(item)
        result["atoms"] = normalized
    return result


def _normalize_legacy_mne_solver(item: dict[str, Any]) -> None:
    parameters = item.get("parameters")
    sources = item.get("parameter_sources", {})
    if not isinstance(parameters, dict) or not isinstance(sources, dict):
        return
    if item.get("execution_trust_level", "builtin_managed") != "builtin_managed":
        return
    if item.get("backend_operation") not in (None, "first_level_glm"):
        return
    if is_legacy_mne_ar1_label(
        item.get("operation") or item.get("atom_type"),
        parameters,
        origin=item.get("origin", "builtin"),
        backend_id=item.get("backend_id"),
    ):
        parameters["noise_model"] = "ols"
        item["parameter_sources"] = {**sources, "noise_model": LEGACY_MNE_OLS_SOURCE}


def execution_atoms(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return canonical atoms from current or legacy DAG JSON."""
    atoms = normalize_execution_dag_payload(payload).get("atoms", [])
    if not isinstance(atoms, list) or any(not isinstance(atom, dict) for atom in atoms):
        raise ValueError("Expected a list of execution atom objects.")
    return atoms


def assert_atom_security(payload: dict[str, Any]) -> None:
    """Fail closed before executing a DAG containing blocked Atom states."""
    blocked = [
        str(atom.get("atom_id") or atom.get("atom_type") or "<unknown>")
        for atom in execution_atoms(payload)
        if str(atom.get("security_status", "trusted")) in {"quarantined", "blocked"}
    ]
    if blocked:
        raise ValueError(
            "QUARANTINED_ATOMS: explicitly review and trust these atoms before execution: "
            + ", ".join(blocked)
        )
