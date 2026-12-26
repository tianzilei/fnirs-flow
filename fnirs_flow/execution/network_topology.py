"""Signed triangle HOFC and descending H1 filtration (Luo et al., BOE.589685, §2.1).

Use lexicographic simplex order for ties. Work over F2. Cycle representatives
are deterministic but, unlike persistence intervals, are not unique.
"""

from __future__ import annotations

from itertools import combinations
from math import comb

import numpy as np

from fnirs_flow.execution.scientific_connectivity import scaled_signals
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array


def _signals(call):
    raw = call.observations
    data = _array(raw)
    if data.ndim != 2:
        raise ValueError("Provide a channels-by-time matrix.")
    labels = list(getattr(raw, "ch_names", range(len(data))))
    if isinstance(raw, dict) and "parcels" in raw:
        kind = raw.get("chromophore")
        if kind not in ("hbo", "hbr") or call.parameters.get("chromophore", kind) != kind:
            raise ValueError("Requested chromophore does not match the parcel time series.")
        labels = list(raw["parcels"])
        if len(labels) != len(data) or len(set(labels)) != len(data) or raw.get("unit") != "M":
            raise ValueError("Expected unique parcel labels and molar concentration signals.")
    if hasattr(raw, "get_channel_types"):
        types = np.array(raw.get_channel_types())
        kind = call.parameters.get("chromophore")
        if kind is None and len(set(types)) == 1:
            kind = types[0]
        if kind not in ("hbo", "hbr"):
            raise ValueError("Select chromophore hbo or hbr for a mixed recording.")
        keep = [i for i in np.flatnonzero(types == kind) if labels[i] not in raw.info.get("bads", [])]
        data, labels = data[keep], [labels[i] for i in keep]
    data = scaled_signals(data)
    data -= data[:, :1]
    data -= data.mean(axis=1, keepdims=True)
    return data / data.std(axis=1, keepdims=True), labels


def _limit(size):
    # ScientificResult currently materializes JSON, including nested arrays.
    if size > 4_000_000:
        raise ValueError("Result too large for JSON. Reduce nodes or select fewer frames for time-resolved outputs.")


def _degenerate(low, high):
    # A constant product can have a nonzero standard deviation after
    # centering around a rounded mean. Test its uncentered range first.
    return high - low <= 16 * np.finfo(float).eps * np.maximum(np.abs(low), np.abs(high))


def edge_connectivity(call: ScientificInputs):
    z, names = _signals(call)
    n = len(z)
    if n < 3:
        raise ValueError("Edge correlations require at least three nodes.")
    m = comb(n, 2)
    _limit(m * m + 2 * m)
    a, b = np.triu_indices(n, 1)
    # Merge centered cross-products across time blocks for long recordings.
    low, high = np.full(m, np.inf), np.full(m, -np.inf)
    mean = np.zeros(m)
    scatter = np.zeros((m, m))
    block = max(1, 1_000_000 // m)
    for start in range(0, z.shape[1], block):
        chunk = z[:, start : start + block]
        products = chunk[a] * chunk[b]
        low = np.minimum(low, products.min(axis=1))
        high = np.maximum(high, products.max(axis=1))
        count = products.shape[1]
        local = products.mean(axis=1)
        delta = local - mean
        products -= local[:, None]
        scatter += np.dot(products, products.T)
        scatter += np.outer(delta, delta) * (start * count / (start + count))
        mean += delta * (count / (start + count))
    if not np.isfinite(scatter).all():
        raise ValueError("Nonfinite edge covariance.")
    norm = np.sqrt(scatter.diagonal())
    if _degenerate(low, high).any() or not np.all(norm > 0):
        raise ValueError("Connectivity is undefined for constant edge products.")
    corr = np.clip(scatter / norm[:, None] / norm, -1, 1)
    return {"nodes": names, "edge_index": np.column_stack((a, b)), "connectivity_matrix": corr}


def _triplet_indices(n):
    triples = np.array(list(combinations(range(n), 3)))
    lookup = np.zeros((n, n), dtype=int)
    edge = np.triu_indices(n, 1)
    lookup[edge] = np.arange(len(edge[0]))
    i, j, k = triples.T
    boundary = np.column_stack((lookup[i, j], lookup[i, k], lookup[j, k]))
    return triples, boundary


def cofluctuation(call: ScientificInputs):
    z, labels = _signals(call)
    n, samples = z.shape
    if n < 3:
        raise ValueError("Triangle analysis requires at least three nodes.")
    frames = np.asarray(call.parameters.get("frame_indices", np.arange(samples)))
    if (
        frames.ndim != 1
        or not len(frames)
        or frames.dtype.kind not in "iu"
        or np.any(frames < 0)
        or np.any(frames >= samples)
        or np.any(frames[1:] <= frames[:-1])
    ):
        raise ValueError("Provide strictly increasing zero-based frame_indices within the recording.")
    # The summary route reduces the entire run in blocks without storing T x C(n,3).
    summary = call.operation_id == "higher_order_connectivity"
    if summary:
        _limit(4 * comb(n, 3) + len(frames))
    else:
        _limit((comb(n, 2) + comb(n, 3)) * len(frames) + 3 * comb(n, 3))
        i, j = np.triu_indices(n, 1)
        subset = z[:, frames]
        edges = subset[i] * subset[j]
    triples = np.array(list(combinations(range(n), 3)))
    values = np.empty(len(triples) if summary else (len(triples), len(frames)))
    block = max(1, 250_000 // samples)
    for start in range(0, len(triples), block):
        section = slice(start, start + block)
        x, y, v = z[triples[section].T]
        products = x * y * v
        scale = products.std(axis=1, keepdims=True)
        if _degenerate(products.min(axis=1), products.max(axis=1)).any() or np.any(scale == 0):
            raise ValueError("Constant triplet product cannot be standardized.")
        magnitude = np.abs((products - products.mean(axis=1, keepdims=True)) / scale)
        same = ((x > 0) & (y > 0) & (v > 0)) | ((x < 0) & (y < 0) & (v < 0))
        weights = np.where(same, magnitude, -magnitude)[:, frames]
        if summary:
            minimum = np.minimum(np.minimum(x * y, x * v), y * v)[:, frames]
            values[section] = np.where((weights > minimum) & (weights > 0), weights, 0).mean(axis=1)
        else:
            values[section] = weights
    common = {"nodes": labels, "triples": triples, "frame_indices": frames, "standardization_samples": samples}
    if summary:
        return {**common, "hofc": values}
    return {**common, "edges": edges.T, "weights": values.T}


def _topology_input(call: ScientificInputs, schema: str, required: set[str]) -> dict:
    data = call.observations
    if not isinstance(data, dict) or not required.issubset(data) or any(data[k] is None for k in required):
        raise ValueError(f"{call.operation_id} requires {schema} on input_data with {sorted(required)}")
    return data


_SIMPLEX_FIELDS = {"nodes", "frame_indices", "edges", "weights", "triples"}


def _indexed(data):
    n = len(data["nodes"])
    frames = np.asarray(data["frame_indices"])
    if n < 3 or frames.ndim != 1 or not len(frames):
        raise ValueError("Expected at least three nodes and one frame.")
    if (frames.dtype.kind not in "iu" or frames[0] < 0 or np.any(frames[1:] <= frames[:-1])
            or len(set(data["nodes"])) != n):
        raise ValueError("Expected unique nodes and increasing zero-based frame indices.")
    _limit(len(frames) * (comb(n, 3) + comb(n, 2)))
    triples, boundary = _triplet_indices(n)
    edges = np.asarray(data["edges"], dtype=float)
    weights = np.asarray(data["weights"], dtype=float)
    if (
        edges.shape != (len(frames), comb(n, 2))
        or weights.shape != (len(frames), len(triples))
        or not np.array_equal(triples, data["triples"])
        or not np.isfinite(edges).all()
        or not np.isfinite(weights).all()
    ):
        raise ValueError("Invalid ordered simplex weights or indices.")
    return edges, weights, boundary


def simplicial_complex(call: ScientificInputs):
    data = _topology_input(call, "TripletSeries", _SIMPLEX_FIELDS)
    edges, weights, boundary = _indexed(data)
    return {**data, "included": weights <= edges[:, boundary].min(axis=2)}


def _cycles(n, edges, weights, boundary, included):
    # Insert edges in descending order. Forest paths give fundamental
    # representatives, including cycles which never die.
    forest = [[] for _ in range(n)]
    pairs = list(combinations(range(n), 2))
    order = np.argsort(-edges, kind="stable")
    ranks = np.argsort(order)
    births = {}
    for rank, index in enumerate(order):
        a, b = pairs[index]
        queue = [(a, -1, 1 << rank)]
        while queue:
            node, prev, chain = queue.pop()
            if node == b:
                births[rank] = chain
                break
            queue.extend((u, node, chain ^ bit) for u, bit in forest[node] if u != prev)
        else:
            forest[a].append((b, 1 << rank))
            forest[b].append((a, 1 << rank))
    # Standard left-to-right reduction of the triangle boundary matrix.
    reduced = {}
    for t in np.argsort(-weights, kind="stable"):
        if not included[t]:
            continue
        column = sum(1 << int(ranks[e]) for e in boundary[t])
        while column:
            pivot = column.bit_length() - 1
            if pivot not in reduced:
                reduced[pivot] = (column, float(weights[t]))
                break
            column ^= reduced[pivot][0]
    intervals = []
    for rank, chain in births.items():
        birth = float(edges[order[rank]])
        chain, death = reduced.get(rank, (chain, None))
        if death is not None and death >= birth:
            continue
        members = []
        while chain:
            bit = chain & -chain
            members.append(int(order[bit.bit_length() - 1]))
            chain ^= bit
        intervals.append({"birth": birth, "death": death, "edge_ids": members})
    return intervals


def persistence(call: ScientificInputs):
    data = _topology_input(call, "SignedComplex", _SIMPLEX_FIELDS | {"included"})
    edges, weights, boundary = _indexed(data)
    included = np.asarray(data["included"])
    if included.dtype.kind != "b" or not np.array_equal(included, weights <= edges[:, boundary].min(axis=2)):
        raise ValueError("Filtration must exclude precisely the violating triangles.")
    frames = []
    for e, w, mask in zip(edges, weights, included, strict=True):
        frames.append(_cycles(len(data["nodes"]), e, w, boundary, mask))
    return {"nodes": data["nodes"], "frame_indices": data["frame_indices"], "h1": frames}


def _checked_h1(data):
    frames = np.asarray(data["frame_indices"])
    n = len(data["nodes"])
    if (
        frames.ndim != 1
        or not frames.size
        or frames.dtype.kind not in "iu"
        or n < 3
        or len(set(data["nodes"])) != n
        or frames[0] < 0
        or np.any(frames[1:] <= frames[:-1])
        or len(frames) != len(data["h1"])
    ):
        raise ValueError("H1 frames must match increasing sample indices.")
    _limit(n * n)
    endpoints = np.column_stack(np.triu_indices(n, 1))
    for frame in data["h1"]:
        for loop in frame:
            ids = np.asarray(loop["edge_ids"])
            if (
                ids.ndim != 1
                or len(ids) < 3
                or ids.dtype.kind not in "ui"
                or np.any(ids < 0)
                or np.any(ids >= len(endpoints))
                or len(np.unique(ids)) != len(ids)
            ):
                raise ValueError("Unknown scaffold edge.")
            if np.any(np.bincount(endpoints[ids].ravel()) % 2):
                raise ValueError("A representative H1 cycle must have zero boundary over F2.")
            b, d = loop["birth"], loop["death"]
            if not np.isfinite(b) or d is not None and (not np.isfinite(d) or d >= b):
                raise ValueError("Invalid descending persistence interval.")
    return data["h1"]


def scaffold(call: ScientificInputs):
    data = _topology_input(call, "H1Intervals", {"nodes", "frame_indices", "h1"})
    frames = _checked_h1(data)
    n = len(data["nodes"])
    counts = np.zeros(comb(n, 2), dtype=int)
    for frame in frames:
        for loop in frame:
            counts[np.asarray(loop["edge_ids"], dtype=np.intp)] += 1
    matrix = np.zeros((n, n), dtype=int)
    matrix[np.triu_indices(n, 1)] = counts
    return {"nodes": data["nodes"], "frame_count": len(data["h1"]), "scaffold": matrix + matrix.T}


def persistence_summary(call: ScientificInputs):
    data = _topology_input(call, "H1Intervals", {"nodes", "frame_indices", "h1"})
    levels = np.asarray(call.parameters.get("thresholds"), dtype=float)
    if levels.ndim != 1 or not levels.size or not np.isfinite(levels).all():
        raise ValueError("Specify finite filtration thresholds.")
    summaries = []
    _limit(len(levels) * len(data["h1"]))
    for loops in _checked_h1(data):
        betti = np.zeros(len(levels), dtype=int)
        lengths = []
        for item in loops:
            b, d = item["birth"], item["death"]
            betti += (levels <= b) if d is None else (levels <= b) & (levels > d)
            if d is not None:
                lengths.append(b - d)
        entropy = None
        if lengths:
            p = np.asarray(lengths) / sum(lengths)
            entropy = float(-np.dot(p, np.log(p)))
        summaries.append({"betti1": betti, "finite_entropy_nats": entropy, "essential": len(loops) - len(lengths)})
    return {"frame_indices": data["frame_indices"], "thresholds": levels, "frames": summaries}
