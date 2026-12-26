"""Double-gamma haemodynamic response functions."""

from __future__ import annotations

import numpy as np


def glover_response(times: np.ndarray) -> np.ndarray:
    from scipy.stats import gamma

    response: np.ndarray = gamma.pdf(times, 6) - 0.35 * gamma.pdf(times, 12)
    return response


def canonical_hrf(sfreq: float, model: str, duration: float = 32.0) -> np.ndarray:
    """Return a peak-normalized double-gamma HRF sampled at ``sfreq``."""
    if not np.isfinite([sfreq, duration]).all() or sfreq <= 0 or duration <= 0:
        raise ValueError("HRF sampling frequency and duration must be finite and positive")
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
    if (not np.isfinite([onset, duration, dt]).all() or duration < 0 or dt <= 0
            or t.ndim != 1 or not t.size or not np.isfinite(t).all() or np.any(t[1:] <= t[:-1])):
        raise ValueError("INVALID_EVENT_TIMING")
    # Work relative to the event. Adding a short duration to a large
    # absolute timestamp can round both endpoints to the same instant.
    with np.errstate(over="ignore"):
        offset = np.asarray(t, dtype=float) - float(onset)
    if duration == 0:
        mass = np.zeros(len(t))
        # Match the half-open bins used for boxcars and BIDS sample indices.
        # An off-grid impulse belongs to its containing bin, not the next one.
        snap = dt * 1e-8
        if t[0] <= onset and -offset[-1] < dt - snap:
            mass[int(np.searchsorted(offset, snap, side="right")) - 1] = 1.0
        return mass
    bin_remaining = dt + np.minimum(offset, 0.0)
    event_remaining = duration - np.maximum(offset, 0.0)
    return np.asarray(np.maximum(0.0, np.minimum(bin_remaining, event_remaining)))
