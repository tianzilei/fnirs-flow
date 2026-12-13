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


def stimulus_mass(t: np.ndarray, onset: float, duration: float, dt: float) -> np.ndarray:
    """Integrate a unit-height box over each sample bin, or insert a unit impulse."""
    if not np.isfinite([onset, duration, dt]).all() or duration < 0 or dt <= 0:
        raise ValueError("INVALID_EVENT_TIMING")
    if duration == 0:
        mass = np.zeros(len(t))
        if t[0] <= onset < t[-1] + dt:
            mass[min(int(np.searchsorted(t, onset)), len(t) - 1)] = 1.0
        return mass
    return np.asarray(np.maximum(0.0, np.minimum(t + dt, onset + duration) - np.maximum(t, onset)))
