"""Pure DAG scheduling helpers independent of scientific backends."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from fnirs_flow.execution.operation_contracts import canonical_operation

_NAMED_RESULT_INPUTS = {
    "first_level_glm": {"design_matrix": "design_matrix"},
    "short_channel_pca_design": {"design_matrix": "design_matrix"},
    "estimate_contrast": {"glm_result": "glm_result", "glm_results": "glm_result"},
    "channel_output": {"contrast_result": "contrast_result", "contrast_results": "contrast_result"},
    "roi_output": {
        "channel_results": "channel_results",
        "contrast_result": "contrast_result",
        "contrast_results": "contrast_result",
    },
}


def bind_named_result_inputs(
    atom_id: str, operation: str, params: dict[str, Any], state: dict[str, Any], edges: list[dict[str, str]],
) -> None:
    """Bind whole structured results before the legacy operation-based fallback."""
    handles = _NAMED_RESULT_INPUTS.get(operation)
    if handles is None:
        return
    for edge in edges:
        parameter = handles.get(edge.get("target_handle", ""))
        if edge["target"] == atom_id and parameter and parameter not in params and edge["source"] in state:
            params[parameter] = state[edge["source"]]


def resolve_edge_dependency(
    atom_id: str,
    atom: dict[str, Any],
    params: dict[str, Any],
    state: dict[str, Any],
    predecessors: set[str],
    atom_map: dict[str, dict[str, Any]],
) -> None:
    """Inject a typed input from the target's actual DAG predecessors.

    Ambiguous fan-in fails closed. This resolver is independent from the
    execution host and can be unit-tested without a backend.
    """
    operation = canonical_operation(str(atom.get("operation") or atom.get("atom_type") or ""))
    requirements: dict[str, tuple[str, tuple[str, ...]]] = {
        "first_level_glm": ("design_matrix", ("build_design_matrix", "short_channel_pca_design")),
        "short_channel_pca_design": ("design_matrix", ("build_design_matrix",)),
        "estimate_contrast": ("glm_result", ("first_level_glm",)),
        "channel_output": ("contrast_result", ("estimate_contrast",)),
        "roi_output": ("channel_results", ("channel_output",)),
    }
    requirement = requirements.get(operation)
    if requirement is None:
        return
    param_key, source_operations = requirement
    if param_key in params:
        return

    exact_candidates: list[str] = []
    alias_candidates: list[str] = []
    for predecessor in sorted(predecessors):
        source = atom_map.get(predecessor, {})
        declared = str(source.get("operation") or source.get("atom_type") or "")
        if canonical_operation(declared) in source_operations and predecessor in state:
            (exact_candidates if declared in source_operations else alias_candidates).append(predecessor)
    candidates = exact_candidates or alias_candidates
    if len(candidates) > 1:
        raise ValueError(f"Atom '{atom_id}' has ambiguous '{param_key}' inputs from: {candidates}")
    if candidates:
        params[param_key] = state[candidates[0]]


class DAGScheduler:
    """Validate and normalize execution layers from the compiled DAG artifact."""

    @staticmethod
    def project_scope(
        layers: list[list[str]], edges: list[dict[str, str]], atom_ids: list[str],
    ) -> tuple[list[list[str]], list[dict[str, str]]]:
        """Keep the scope's declared layers and append atoms omitted by legacy plans."""
        scope = set(atom_ids)
        scoped_layers = [[atom_id for atom_id in layer if atom_id in scope] for layer in layers]
        scoped_layers = [layer for layer in scoped_layers if layer]
        covered = {atom_id for layer in scoped_layers for atom_id in layer}
        if missing := [atom_id for atom_id in atom_ids if atom_id not in covered]:
            scoped_layers.append(missing)
        scoped_edges = [
            edge for edge in edges
            if str(edge.get("source", "")) in scope and str(edge.get("target", "")) in scope
        ]
        return scoped_layers, scoped_edges

    @staticmethod
    def normalize_layers(layers: Iterable[Iterable[str]], edges: Iterable[dict[str, str]]) -> list[list[str]]:
        normalized = [[str(item) for item in layer] for layer in layers]
        positions: dict[str, tuple[int, int]] = {}
        for layer_index, layer in enumerate(normalized):
            for item_index, item in enumerate(layer):
                if item in positions:
                    raise ValueError(f"Duplicate atom '{item}' in execution DAG layers")
                positions[item] = (layer_index, item_index)

        dependencies: dict[str, set[str]] = {item: set() for item in positions}
        for edge in edges:
            source = str(edge.get("source", ""))
            target = str(edge.get("target", ""))
            if source not in positions or target not in positions:
                raise ValueError(f"Execution edge {source!r} -> {target!r} refers to an unscheduled atom.")
            dependencies[target].add(source)

        result: list[list[str]] = []
        remaining = set(positions)
        while remaining:
            ready = [item for item in remaining if not (dependencies[item] & remaining)]
            if not ready:
                raise ValueError("Cycle detected in execution DAG")

            # Preserve compiler layer boundaries for independent atoms while
            # repairing dependencies that cross malformed or legacy layers.
            next_layer = min(positions[item][0] for item in ready)
            batch = sorted(
                (item for item in ready if positions[item][0] == next_layer),
                key=lambda item: positions[item][1],
            )
            result.append(batch)
            remaining.difference_update(batch)
        return result


def schedule_run_atoms(
    dag: dict[str, Any], atoms_list: list[dict[str, Any]], run_atoms: list[dict[str, Any]],
) -> tuple[list[list[str]], dict[str, dict[str, Any]], dict[str, set[str]]]:
    """Validate the compiled layers and repair legacy run-only ordering."""
    # Validate scheduling declarations before execution. A malformed layer
    # must not silently skip work or refer to an atom that cannot execute.
    atom_ids = [str(atom["atom_id"]) for atom in atoms_list]
    duplicate_atom_ids = sorted(atom_id for atom_id, count in Counter(atom_ids).items() if count > 1)
    if duplicate_atom_ids:
        raise ValueError(f"Duplicate atom declarations in execution DAG: {duplicate_atom_ids}")
    atom_map = dict(zip(atom_ids, atoms_list, strict=True))
    run_atom_ids = [str(atom["atom_id"]) for atom in run_atoms]

    declared_layers = [[str(atom_id) for atom_id in layer] for layer in dag.get("execution_layers", [])]
    declared_layer_ids = [atom_id for layer in declared_layers for atom_id in layer]
    unknown_layer_ids = sorted(set(declared_layer_ids) - set(atom_map))
    if unknown_layer_ids:
        raise ValueError(f"Unknown atoms in execution DAG layers: {unknown_layer_ids}")
    edges_list = dag.get("edges", [])
    layers, run_edges = DAGScheduler.project_scope(declared_layers, edges_list, run_atom_ids)
    dep_map: dict[str, set[str]] = {}
    for edge in edges_list:
        src = str(edge.get("source", ""))
        tgt = str(edge.get("target", ""))
        dep_map.setdefault(tgt, set()).add(src)

    fixed_layers = []
    for layer in layers:
        layer_set = set(layer)
        # Find atoms in this layer that depend on other atoms in the same layer
        if any(dep_map.get(atom_id, set()) & layer_set for atom_id in layer):
            intra_layer_edges = [
                edge for edge in run_edges
                if str(edge.get("source", "")) in layer_set and str(edge.get("target", "")) in layer_set
            ]
            fixed_layers.extend(DAGScheduler.normalize_layers([sorted(layer)], intra_layer_edges))
        else:
            fixed_layers.append(layer)
    layers = DAGScheduler.normalize_layers(fixed_layers, run_edges)
    return layers, atom_map, dep_map
