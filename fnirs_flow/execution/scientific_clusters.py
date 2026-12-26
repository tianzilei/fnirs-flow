"""Cluster-level inference with explicit observation units and adjacency."""

from __future__ import annotations

import warnings
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.csgraph import connected_components

from fnirs_flow.execution.scientific_inference import positive_count, random_seed


def checked_adjacency(value: Any, size: int) -> sparse.csr_matrix:
    if value is None:
        raise ValueError("Supply explicit adjacency for the feature or channel axis.")
    result = sparse.csr_matrix(value, dtype=float)
    if result.shape != (size, size) or not np.isfinite(result.data).all():
        raise ValueError("Adjacency must be a finite square matrix matching the feature or channel axis.")
    if (result != result.T).nnz or np.any(result.data < 0):
        raise ValueError("Adjacency must be symmetric with nonnegative edges.")
    result.setdiag(0)
    result.eliminate_zeros()
    return result.astype(bool)


def cluster_permutation(groups: Any, p: dict[str, Any], *, spatiotemporal: bool) -> dict[str, Any]:
    from mne.stats import combine_adjacency, permutation_cluster_test, ttest_ind_no_p

    if p.get("design", "independent") != "independent":
        raise ValueError("This cluster test supports independent observations only.")
    if not isinstance(groups, (list, tuple)) or len(groups) != 2:
        raise ValueError("Cluster permutation requires two independent groups.")
    a, b = (np.asarray(group, dtype=float) for group in groups)
    ndim = 3 if spatiotemporal else 2
    if (
        a.ndim != ndim or b.ndim != ndim or a.shape[1:] != b.shape[1:]
        or len(a) < 2 or len(b) < 2 or not np.isfinite(a).all() or not np.isfinite(b).all()
    ):
        raise ValueError("Supply finite observation-first groups with matching feature shapes.")
    if 0 in a.shape[1:]:
        raise ValueError("Cluster inference requires at least one feature and time point.")
    if np.any(np.all(a == a[0], axis=0) & np.all(b == b[0], axis=0)):
        raise ValueError("Cluster inference requires nonzero variance for every tested feature.")
    # Use the same power of two for both groups and all permutations of a feature.
    peak = np.maximum(np.abs(a).max(axis=0), np.abs(b).max(axis=0))
    shift = -np.frexp(peak)[1]
    a, b = np.ldexp(a, shift), np.ldexp(b, shift)
    adjacency: sparse.spmatrix = checked_adjacency(p.get("adjacency"), a.shape[1])
    threshold = float(p.get("cluster_threshold", np.nan))
    if not np.isfinite(threshold) or threshold <= 0:
        raise ValueError("Provide a positive cluster_threshold in t-statistic units.")
    if spatiotemporal:
        adjacency = combine_adjacency(adjacency, a.shape[2])
    n = positive_count(p.get("n_permutations", 1000), name="n_permutations", minimum=2)
    seed = random_seed(p.get("random_state", 0))

    def welch(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        return np.asarray(ttest_ind_no_p(x, y, equal_var=False))

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="No clusters found.*", category=RuntimeWarning)
        statistic, masks, p_values, null = permutation_cluster_test(
            [a, b], threshold=threshold, stat_fun=welch, tail=0, adjacency=adjacency,
            n_permutations=n, seed=seed, out_type="mask", n_jobs=1, verbose=False,
        )
    cluster_points = [np.argwhere(np.asarray(mask).reshape(statistic.shape)).tolist() for mask in masks]
    return {
        "statistic": statistic, "cluster_points": cluster_points, "cluster_p_values": p_values,
        "null_size": len(null), "cluster_threshold": threshold, "n_permutations": n,
        "random_state": seed, "unit": "observation", "method": "max_cluster_mass_welch_t",
        "feature_axes": ["channel", "time"] if spatiotemporal else ["feature"],
    }


def tfce(data: np.ndarray, p: dict[str, Any]) -> np.ndarray:
    if data.ndim not in {1, 2} or not data.size or not np.isrealobj(data) or not np.isfinite(data).all():
        raise ValueError("TFCE requires a finite statistical map.")
    flat = data.astype(float, copy=False).ravel()
    if p.get("adjacency") is None:
        if data.ndim == 2 and min(data.shape) > 1:
            raise ValueError("Supply explicit adjacency for a multidimensional TFCE map.")
        adjacency = sparse.csr_matrix((flat.size, flat.size))
        if flat.size > 1:
            values = np.ones(flat.size - 1)
            adjacency = sparse.diags(
                [values, values], [-1, 1], shape=(flat.size, flat.size), format="csr", dtype=float
            )
    else:
        adjacency = checked_adjacency(p["adjacency"], flat.size)
    start, step = float(p.get("start", 0)), float(p.get("step", 0.1))
    e_power, h_power = float(p.get("E", 0.5)), float(p.get("H", 2))
    if (
        not np.isfinite([start, step, e_power, h_power]).all()
        or start < 0 or step <= 0 or min(e_power, h_power) < 0
    ):
        raise ValueError("Specify nonnegative finite TFCE start and exponents and a positive step.")
    max_height = float(np.max(np.abs(flat)))
    if (max_height - start) / step > 100_000:
        raise ValueError("TFCE step is too small for the range of the statistical map.")
    out = np.zeros_like(flat)
    for sign in (1, -1):
        for level in np.arange(start, max_height, step):
            width = min(step, max_height - level)
            midpoint = level + width / 2
            active = np.flatnonzero(sign * flat >= midpoint)
            if not active.size:
                continue
            _, labels = connected_components(adjacency[active][:, active], directed=False)
            extent = np.bincount(labels)[labels]
            out[active] += sign * extent**e_power * midpoint**h_power * width
    return out.reshape(data.shape)
