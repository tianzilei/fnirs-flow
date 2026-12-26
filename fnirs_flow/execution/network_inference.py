"""Extent-based NBS for independent participants and undirected connectivity."""

from __future__ import annotations

from itertools import combinations
from math import comb
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components

from fnirs_flow.execution.scientific_inference import positive_count, random_seed
from fnirs_flow.execution.scientific_ml import checked_groups


def network_based_statistic(
    matrices: Any,
    *,
    groups: Any = None,
    subject_ids: Any = None,
    threshold: float = 3.0,
    n_permutations: int = 1000,
    alpha: float = 0.05,
    alternative: str = "two-sided",
    exact: bool = False,
    random_state: int = 0,
) -> dict[str, Any]:
    networks = np.asarray(matrices, dtype=float)
    if (
        networks.ndim != 3
        or networks.shape[1] != networks.shape[2]
        or networks.shape[1] < 2
        or not np.isfinite(networks).all()
    ):
        raise ValueError("NBS requires finite symmetric participant × node × node matrices.")
    # Test symmetry in relative units, even for subnormal edge weights.
    unit = np.frexp(np.maximum(np.abs(networks), np.abs(networks.swapaxes(1, 2))))[1]
    normalized = np.ldexp(networks, -unit)
    if not np.allclose(normalized, normalized.swapaxes(1, 2), atol=0.0):
        raise ValueError("NBS requires finite symmetric participant × node × node matrices.")
    subjects = checked_groups(subject_ids, len(networks))
    if len(np.unique(subjects)) != len(subjects):
        raise ValueError("NBS requires one matrix per independent participant.")
    labels = checked_groups(groups, len(networks))
    levels, counts = np.unique(labels, return_counts=True)
    if len(levels) != 2 or np.any(counts < 2):
        raise ValueError("NBS requires at least two participants in each of two independent groups.")
    if not np.isfinite(threshold) or threshold <= 0 or not 0 < alpha < 1:
        raise ValueError("NBS requires a positive threshold and 0 < alpha < 1.")
    if alternative not in {"greater", "less", "two-sided"}:
        raise ValueError("Select a greater, less, or two-sided NBS comparison.")
    permutations = positive_count(n_permutations, name="n_permutations")
    row, column = np.triu_indices(networks.shape[1], k=1)
    values = networks[:, row, column]
    # A single scale and origin for each edge are shared by every assignment.
    powers = np.frexp(np.max(np.abs(values), axis=0))[1]
    values = np.ldexp(values, -powers)
    values -= values[0].copy()
    observed = labels == levels[0]
    components = _components(values, observed, row, column, networks.shape[1], threshold, alternative)

    def max_extent(chosen: Any) -> int:
        mask = np.zeros(len(labels), dtype=bool)
        mask[np.asarray(chosen)] = True
        targets = _components(values, mask, row, column, networks.shape[1], threshold, alternative)
        return max((len(edges) for _, edges in targets), default=0)

    size = int(counts[0])
    if exact:
        if comb(len(labels), size) > permutations:
            raise ValueError("The exact NBS permutation count exceeds n_permutations.")
        null_extents = [max_extent(selected) for selected in combinations(range(len(labels)), size)]
    else:
        rng = np.random.default_rng(random_seed(random_state))
        null_extents = [max_extent(rng.choice(len(labels), size=size, replace=False)) for _ in range(permutations)]
    null = np.asarray(null_extents)
    correction = 0 if exact else 1
    results = []
    for direction, edges in components:
        p_value = float((np.count_nonzero(null >= len(edges)) + correction) / (len(null) + correction))
        results.append(
            {
                "direction": direction,
                "edges": [[int(row[i]), int(column[i])] for i in edges],
                "component_size": len(edges),
                "p_value": p_value,
                "significant": p_value <= alpha,
            }
        )
    return {
        "components": results,
        "group_order": levels.tolist(),
        "threshold": threshold,
        "permutation_count": len(null),
        "null_max_extent": null.tolist(),
        "exact": exact,
    }


def _components(values, mask, row, column, nodes, threshold, alternative):
    a, b = values[mask], values[~mask]
    difference = a.mean(axis=0) - b.mean(axis=0)
    pooled = ((len(a) - 1) * a.var(axis=0, ddof=1) + (len(b) - 1) * b.var(axis=0, ddof=1)) / (len(a) + len(b) - 2)
    error = np.sqrt(pooled * (1 / len(a) + 1 / len(b)))
    # Degenerate edges with nonzero differences exceed all finite t thresholds.
    positive = difference > threshold * error
    negative = difference < -threshold * error
    tails = []
    if alternative != "less":
        tails.append(("greater", positive))
    if alternative != "greater":
        tails.append(("less", negative))
    result = []
    for direction, retained in tails:
        indices = np.flatnonzero(retained)
        graph = csr_matrix((np.ones(len(indices)), (row[indices], column[indices])), shape=(nodes, nodes))
        _, assignments = connected_components(graph, directed=False)
        identities = assignments[row[indices]]
        result.extend((direction, indices[identities == component]) for component in np.unique(identities))
    return result
