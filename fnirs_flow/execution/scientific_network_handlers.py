"""Connectivity, network, and cluster inference handlers."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.analysis.numerics import finite_mean
from fnirs_flow.execution.scientific_connectivity import (
    fisher_z,
    magnitude_squared_coherence,
    phase_locking,
    sampling_rate,
    scaled_signals,
    varying_signals,
)
from fnirs_flow.execution.scientific_inference import (
    positive_count,
)
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array


def wavelet_coherence(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.wavelet_coherence import wavelet_coherence

    if (p.get("mother_wavelet", "morlet") != "morlet" or p.get("omega0", 6) != 6
            or p.get("significance_level") is not None):
        raise ValueError("This WTC route uses Morlet ω₀=6 and reports descriptive coherence without significance.")
    return wavelet_coherence(_array(raw), sampling_rate(raw, p.get("sfreq")), **{key: p[key] for key in (
        "band_hz", "voices_per_octave", "pairs",
    ) if key in p})


def dyad_connectivity(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    from fnirs_flow.execution.dyad_connectivity import dyad_connectivity

    if p.get("method", "pearson") != "pearson" or p.get("level", "dyad") != "dyad":
        raise ValueError("The verified inter-brain analysis uses Pearson correlation at the dyad level.")
    return dyad_connectivity(inputs.get("haemoglobin_multi", raw), surrogate=p.get("surrogate", ""), **{
        key: p[key] for key in ("n_permutations", "random_state", "exact", "min_shift_samples") if key in p
    })


def network_statistic(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.network_inference import network_based_statistic

    return network_based_statistic(raw, **{key: p[key] for key in (
        "groups", "subject_ids", "threshold", "n_permutations", "alpha", "alternative", "exact", "random_state",
    ) if key in p})


def roi_or_laterality(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    if op == "roi_analysis":
        data = _array(raw)
        mapping = p.get("roi_mapping")
        if not isinstance(mapping, dict) or not mapping or data.ndim != 2 or not np.isfinite(data).all():
            raise ValueError("ROI analysis requires a finite channel matrix and explicit ROI mapping.")
        roi_series: dict[str, np.ndarray] = {}
        for name, indices in mapping.items():
            if (
                not isinstance(indices, (tuple, list)) or not indices
                or any(type(index) is not int or not 0 <= index < len(data) for index in indices)
                or len(set(indices)) != len(indices)
            ):
                raise ValueError(f"ROI {name!r} must identify unique existing channel indices.")
            roi_series[name] = np.apply_along_axis(finite_mean, 0, data[list(indices)])
        return roi_series
    if p.get("left") is None or p.get("right") is None:
        raise ValueError("Laterality requires explicitly aggregated left and right values.")
    left, right = float(p["left"]), float(p["right"])
    scale = max(left, right)
    if not np.isfinite([left, right]).all() or min(left, right) < 0 or scale == 0:
        raise ValueError("This laterality index requires nonnegative values with a positive sum.")
    index = ((left - right) / scale) / (left / scale + right / scale)
    return {"laterality_index": index, "left": left, "right": right}


def correlate(call: ScientificInputs) -> Any:
    raw = call.observations
    from fnirs_flow.execution.network_inference_extensions import distinct_labels

    signals = scaled_signals(_array(raw))
    matrix = np.corrcoef(signals)
    if isinstance(raw, dict) and "parcels" in raw:
        labels, kind = raw["parcels"], raw["chromophore"]
    elif hasattr(raw, "ch_names"):
        labels = raw.ch_names
        types = set(raw.get_channel_types()) if hasattr(raw, "get_channel_types") else set()
        kind = next(iter(types)) if types in ({"hbo"}, {"hbr"}) else None
    else:
        return matrix
    result = {"connectivity_matrix": matrix, "node_names": distinct_labels(labels, len(signals))}
    if kind:
        result["chromophore"] = kind
    return result


def phase_locking_value(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    band = p.get("band_hz")
    return phase_locking(
        varying_signals(_array(raw)),
        fs=sampling_rate(raw, p.get("sfreq")) if band is not None else None,
        band=band, prefiltered=p.get("prefiltered") is True,
    )


def coherence(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.scientific_connectivity import frequency_band

    fs = sampling_rate(raw, p.get("sfreq"))
    spectrum = magnitude_squared_coherence(
        varying_signals(_array(raw)), fs=fs,
        nperseg=p.get("nperseg"), noverlap=p.get("noverlap"),
    )
    if p.get("band_hz") is not None:
        lower, upper = p["band_hz"]
        lo, hi = frequency_band(lower, upper, fs)
        frequency, coherence = spectrum["coherence"]
        selected_bins = (frequency >= lo) & (frequency <= hi)
        if not selected_bins.any():
            raise ValueError("The requested band contains no frequency bin at this Welch resolution.")
        spectrum["coherence"] = frequency[selected_bins], coherence[selected_bins]
        spectrum["defined_bins"] = spectrum["defined_bins"][selected_bins]
        spectrum["band_hz"] = [lo, hi]
    return spectrum


def granger(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from statsmodels.api import OLS

    data = scaled_signals(_array(raw))
    lag = positive_count(p.get("max_lag"), name="max_lag")
    if data.shape[0] != 2 or data.shape[1] <= 3 * lag + 1:
        raise ValueError("Granger testing requires two signals and enough observations for all specified lags.")
    target, predictor = data
    lags = []
    for k in range(1, lag + 1):
        target_lags = np.lib.stride_tricks.sliding_window_view(target[:-1], k)
        predictor_lags = np.lib.stride_tricks.sliding_window_view(predictor[:-1], k)
        restricted = np.column_stack([np.ones(len(target_lags)), target_lags])
        full = np.column_stack([restricted, predictor_lags])
        if np.linalg.matrix_rank(full) != full.shape[1]:
            raise ValueError("Granger regressions require an identifiable lag design.")
        model = OLS(target[k:], full).fit()
        if model.ssr <= np.finfo(float).eps * np.dot(target[k:], target[k:]):
            raise ValueError("Granger F inference is undefined for a perfect lag fit.")
        f_value, p_value, dof = model.compare_f_test(OLS(target[k:], restricted).fit())
        lags.append({"lag": k, "f_statistic": float(f_value), "p_value": float(p_value), "numerator_df": int(dof)})
    return {"direction": "channel_1_to_channel_0", "lags": lags}


def cross_correlation(call: ScientificInputs) -> Any:
    raw = call.observations
    data = scaled_signals(_array(raw))
    if data.shape[0] != 2:
        raise ValueError("Select exactly two signals for cross-correlation.")
    a, b = data - data.mean(axis=1, keepdims=True)
    correlation = np.correlate(a, b, mode="full") / (np.linalg.norm(a) * np.linalg.norm(b))
    return {"lags": np.arange(-len(a) + 1, len(a)), "correlation": correlation, "lag_unit": "samples"}


def graph_metrics(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    import networkx as nx

    matrix = _array(inputs.get("connectivity_matrix", raw))
    threshold = float(p.get("threshold", 0.0))
    if (
        matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or matrix.shape[0] < 2
        or not np.isfinite(matrix).all() or not np.allclose(matrix, matrix.T)
        or not np.isfinite(threshold) or threshold < 0
    ):
        raise ValueError("Graph metrics require finite symmetric weights and a nonnegative threshold.")
    edges = np.where(np.abs(matrix) >= threshold, matrix, 0.0)
    np.fill_diagonal(edges, 0)
    graph = nx.from_numpy_array(edges)
    # Normalize signed weights by the largest absolute edge. NetworkX
    # divides by the algebraic maximum, which can be tiny or negative.
    scale = float(np.max(np.abs(edges)))
    if scale and np.any(edges < 0):
        roots = np.cbrt(edges / scale)
        triangle_sums = np.einsum("ij,ji->i", np.dot(roots, roots), roots)
        clustering = {i: float(triangle_sums[i] / (d * (d - 1))) if d >= 2 else 0.0
                      for i, d in graph.degree()}
    else:
        clustering = nx.clustering(graph, weight="weight")
    return {
        "threshold": threshold,
        "weight_normalization": "max_abs",
        "degree": dict(graph.degree()),
        "clustering": clustering,
        "density": float(nx.density(graph)),
        "n_nodes": graph.number_of_nodes(),
        "n_edges": graph.number_of_edges(),
    }


def cluster_test(call: ScientificInputs) -> Any:
    op = call.operation_id
    p = call.parameters
    from fnirs_flow.execution.scientific_clusters import cluster_permutation

    return cluster_permutation(p.get("groups"), p, spatiotemporal=op == "spatiotemporal_cluster_test")


def transform_fisher_z(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    return fisher_z(_array(raw), clip=p.get("clip"), exclude_diagonal=p.get("exclude_diagonal") is True)


def mutual_information(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from sklearn.metrics import mutual_info_score

    data = varying_signals(_array(raw))
    bins = positive_count(p.get("bins", 20), name="bins", minimum=2)
    disc = np.vstack([np.digitize(row, np.histogram_bin_edges(row, bins=bins)[1:-1]) for row in data])
    return np.array([[mutual_info_score(a, b) for b in disc] for a in disc])


def enhance_tfce(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.scientific_clusters import tfce

    return tfce(_array(raw), p)
