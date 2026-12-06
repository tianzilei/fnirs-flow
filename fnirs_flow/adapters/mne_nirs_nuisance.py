"""Joint Task GLM design with pooled short-separation nuisance components."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

import numpy as np
from mne.preprocessing.nirs import source_detector_distances


def nuisance_signal_identity(raw: Any, data: np.ndarray) -> dict[str, Any]:
    return {
        "channel_names": list(raw.ch_names),
        "sample_rate_hz": float(raw.info["sfreq"]),
        "sample_count": data.shape[1],
        "signal_sha256": sha256(np.ascontiguousarray(data, dtype="<f8").data).hexdigest(),
    }


def short_channel_pca_design(
    raw: Any,
    design: dict[str, Any],
    *,
    short_channel_threshold: float,
    n_components: int,
) -> dict[str, Any]:
    """Append an explicitly sized PCA basis for usable short Hb channels."""
    if getattr(raw, "_fnirs_flow_short_channel_regression", False):
        raise ValueError("Joint short-channel PCA requires haemoglobin before separate short-channel regression.")
    if not 0 < short_channel_threshold < 1 or n_components < 1:
        raise ValueError("Provide a positive short threshold in metres and a positive number of components.")
    signal = raw.get_data()
    if set(raw.get_channel_types()) - {"hbo", "hbr"}:
        raise ValueError("The PCA nuisance design requires an HbO/HbR recording.")
    matrix = np.asarray(design["design_matrix"], dtype=float)
    names = list(design["regressor_names"])
    if matrix.ndim != 2 or matrix.shape != (signal.shape[1], len(names)) or not np.isfinite(matrix).all():
        raise ValueError("The design matrix must be finite and aligned to the haemoglobin samples.")
    distances = source_detector_distances(raw.info)
    if not np.isfinite(distances).all() or (distances <= 0).any():
        raise ValueError("The PCA nuisance design requires valid source–detector distances in metres.")
    short = distances < short_channel_threshold
    if not short.any() or short.all():
        raise ValueError("The PCA nuisance design requires both short and long channels.")
    usable = [
        index for index in np.flatnonzero(short)
        if raw.ch_names[index] not in raw.info["bads"]
        and np.isfinite(signal[index]).all() and np.ptp(signal[index]) > 0
    ]
    if not usable:
        raise ValueError("No usable short-channel signal remains after quality exclusions.")
    centered = signal[usable].T
    centered = centered - centered.mean(axis=0)
    left, singular, _ = np.linalg.svd(centered, full_matrices=False)
    rank = int(np.count_nonzero(singular > singular.max() * max(centered.shape) * np.finfo(float).eps))
    if n_components > rank:
        raise ValueError(f"Requested {n_components} short-channel components but only {rank} are identifiable.")
    scores = left[:, :n_components] * singular[:n_components]
    sign = np.sign(scores[np.abs(scores).argmax(axis=0), np.arange(n_components)])
    augmented = np.column_stack((matrix, scores * sign))
    if augmented.shape[0] <= augmented.shape[1] or np.linalg.matrix_rank(augmented) != augmented.shape[1]:
        raise ValueError("The augmented Task GLM design has insufficient degrees of freedom or is rank deficient.")

    component_names = [f"short_channel_pc_{number + 1}" for number in range(n_components)]
    if set(names) & set(component_names):
        raise ValueError("Short-channel component names already exist in the base design.")
    variance = singular**2
    return {
        **design,
        "design_matrix": augmented,
        "regressor_names": [*names, *component_names],
        "n_regressors": augmented.shape[1],
        "short_channel_indices": np.flatnonzero(short).tolist(),
        "short_channel_input_identity": nuisance_signal_identity(raw, signal),
        "short_channel_pca": {
            "short_channel_threshold": short_channel_threshold,
            "n_components": n_components,
            "rank": rank,
            "channels": [raw.ch_names[index] for index in usable],
            "explained_variance_ratio": (variance[:n_components] / variance.sum()).tolist(),
        },
    }
