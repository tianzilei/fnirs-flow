"""Explicit time regularization for processed-Hb recordings.

This module does not infer events and never replaces the delivered native
timestamps. It creates a separate runtime view after all thresholds pass.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from fnirs_flow.data.processed_hb_models import ProcessedHbRecording


@dataclass(frozen=True)
class RegularizedHbRecording:
    timestamps_s: np.ndarray
    hbo: np.ndarray
    hbr: np.ndarray
    source: ProcessedHbRecording
    target_sfreq_hz: float
    interpolation_method: str
    max_time_deviation_s: float


def regularize_processed_hb_time(
    recording: ProcessedHbRecording,
    *,
    max_duplicate_fraction: float,
    max_jitter_abs_s: float,
    max_jitter_relative: float,
    max_interpolation_deviation_s: float,
    interpolation_method: str = "linear",
    target_sfreq_hz: float | None = None,
) -> RegularizedHbRecording:
    """Build an equidistant runtime view, failing closed on every gate."""
    if interpolation_method != "linear":
        raise ValueError("INTERPOLATION_METHOD_UNSUPPORTED: only linear interpolation is supported")
    native = np.asarray(recording.native_timestamps_s, dtype=float)
    if native.ndim != 1 or native.size < 2 or not np.isfinite(native).all():
        raise ValueError("TIME_GRID_INVALID: require at least two finite timestamps.")
    dt = np.diff(native)
    median_dt = float(np.median(dt))
    duplicate_fraction = float(np.mean(dt == 0))
    jitter_abs = float(np.max(np.abs(dt - median_dt)))
    jitter_relative = jitter_abs / median_dt
    if duplicate_fraction > max_duplicate_fraction:
        raise ValueError("DUPLICATE_TIMESTAMP_FRACTION_EXCEEDED")
    if (dt <= 0).any():
        raise ValueError("TIME_GRID_INVALID: interpolation requires unique increasing timestamps.")
    if jitter_abs > max_jitter_abs_s or jitter_relative > max_jitter_relative:
        raise ValueError("SAMPLING_JITTER_EXCEEDED")
    sfreq = float(1.0 / median_dt if target_sfreq_hz is None else target_sfreq_hz)
    if not 0 < sfreq < np.inf:
        raise ValueError("TIME_GRID_INVALID: sampling rate must be finite and positive.")
    count = int(np.floor((native[-1] - native[0]) * sfreq)) + 1
    target = native[0] + np.arange(count) / sfreq
    right = np.searchsorted(native, target).clip(0, len(native) - 1)
    left = (right - 1).clip(0, len(native) - 1)
    nearest = np.minimum(abs(target - native[left]), abs(target - native[right]))
    max_deviation = float(np.max(nearest))
    if max_deviation > max_interpolation_deviation_s:
        raise ValueError("INTERPOLATION_DEVIATION_EXCEEDED")
    hbo = np.vstack([np.interp(target, native, row) for row in recording.hbo])
    hbr = np.vstack([np.interp(target, native, row) for row in recording.hbr])
    return RegularizedHbRecording(target, hbo, hbr, recording, sfreq, interpolation_method, max_deviation)
