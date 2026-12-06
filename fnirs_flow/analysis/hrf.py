"""Double-gamma haemodynamic response functions."""

from __future__ import annotations

import numpy as np


def glover_response(times: np.ndarray) -> np.ndarray:
    from scipy.stats import gamma

    response: np.ndarray = gamma.pdf(times, 6) - 0.35 * gamma.pdf(times, 12)
    return response


def canonical_hrf(sfreq: float, model: str, duration: float = 32.0) -> np.ndarray:
    """Return a peak-normalized double-gamma HRF sampled at ``sfreq``."""
    times = np.arange(0.0, duration, 1.0 / sfreq)
    if model == "spm":
        from scipy.stats import gamma

        hrf: np.ndarray = gamma.pdf(times, 6) - gamma.pdf(times, 16) / 6.0
    elif model == "glover":
        hrf = glover_response(times)
    else:
        raise ValueError(f"Unsupported HRF model: {model}")
    scale = np.max(hrf)
    return hrf / scale if scale else hrf
