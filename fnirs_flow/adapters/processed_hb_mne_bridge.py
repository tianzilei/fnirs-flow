"""Explicit time regularization for processed-Hb recordings.

This module does not infer events and never replaces the delivered native
timestamps. It creates a separate runtime view after all thresholds pass.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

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


def _interpolate(
    target: np.ndarray, native: np.ndarray, row: np.ndarray, left: np.ndarray, right: np.ndarray,
) -> np.ndarray:
    # A slope in signal units per second may overflow or underflow even
    # though the interpolant lies strictly between two finite samples.
    values = row[right].astype(float)
    middle = np.flatnonzero((target > native[left]) & (target < native[right]))
    lo, hi = left[middle], right[middle]
    a, b = row[lo].astype(float), row[hi].astype(float)
    fraction = (target[middle] - native[lo]) / (native[hi] - native[lo])
    with np.errstate(over="ignore"):
        result = a + (b - a) * fraction
    # Re-evaluate only ill-conditioned intervals using the input dyadics.
    scale = np.maximum(np.abs(a), np.abs(b))
    fragile = ~np.isfinite(result) | ((a != b) & (
        (np.abs(result) < scale * 1e-7) | (fraction == 0) | (fraction == 1)
    ))
    for i in np.flatnonzero(fragile):
        start = Fraction(float(native[lo[i]]))
        weight = (Fraction(float(target[middle[i]])) - start) / (Fraction(float(native[hi[i]])) - start)
        result[i] = float((1 - weight) * Fraction(float(a[i])) + weight * Fraction(float(b[i])))
    values[middle] = result
    return np.asarray(values)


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
    limits = [max_duplicate_fraction, max_jitter_abs_s, max_jitter_relative, max_interpolation_deviation_s]
    if not np.isfinite(limits).all() or min(limits) < 0 or max_duplicate_fraction > 1:
        raise ValueError("TIME_GRID_INVALID: invalid time regularization thresholds.")
    native = np.asarray(recording.native_timestamps_s, dtype=float)
    if native.ndim != 1 or native.size < 2 or not np.isfinite(native).all():
        raise ValueError("TIME_GRID_INVALID: require at least two finite timestamps.")
    span = float(native[-1]) - float(native[0])
    if not np.isfinite(span) or np.any(native[1:] < native[:-1]):
        raise ValueError("TIME_GRID_INVALID: require an increasing, representable time span.")
    dt = np.diff(native)
    duplicate_fraction = float(np.mean(dt == 0))
    if duplicate_fraction > max_duplicate_fraction:
        raise ValueError("DUPLICATE_TIMESTAMP_FRACTION_EXCEEDED")
    if (dt <= 0).any():
        raise ValueError("TIME_GRID_INVALID: interpolation requires unique increasing timestamps.")
    if (recording.hbo.ndim != 2 or not recording.hbo.size or recording.hbo.shape != recording.hbr.shape
            or recording.hbo.shape[1] != native.size):
        raise ValueError("SIGNAL_SHAPE_INVALID: HbO and HbR must align to the native time axis.")
    if not np.isfinite(recording.hbo).all() or not np.isfinite(recording.hbr).all():
        raise ValueError("SIGNAL_NONFINITE: time regularization requires finite Hb samples.")
    # Adjacent differences lose precision on long decimal grids. Use the
    # endpoint interval only if every timestamp agrees up to roundoff.
    tolerance = max(8 * np.finfo(float).eps * span, float(np.max(np.abs(np.nextafter(native, 0) - native))))
    regular = np.all(np.abs(native - np.linspace(native[0], native[-1], native.size)) <= tolerance)
    median_dt = float(span / (len(native) - 1) if regular else np.median(dt))
    jitter_abs = 0.0 if regular else float(np.max(np.abs(dt - median_dt)))
    jitter_relative = jitter_abs / median_dt
    if jitter_abs > max_jitter_abs_s or jitter_relative > max_jitter_relative:
        raise ValueError("SAMPLING_JITTER_EXCEEDED")
    sfreq = float(1.0 / median_dt if target_sfreq_hz is None else target_sfreq_hz)
    if isinstance(target_sfreq_hz, (bool, np.bool_)) or not 0 < sfreq < np.inf:
        raise ValueError("TIME_GRID_INVALID: sampling rate must be finite and positive.")
    intervals = span * sfreq
    if not np.isfinite(intervals) or intervals >= 2**53:
        raise ValueError("TIME_GRID_INVALID: target time grid exceeds numeric range.")
    rounded = round(intervals)
    aligned = abs(intervals - rounded) <= 8 * np.finfo(float).eps * intervals
    count = (rounded if aligned else int(intervals)) + 1
    with np.errstate(over="ignore"):
        target = native[0] + np.arange(count) / sfreq
    if aligned and count > 1:
        target[-1] = native[-1]
    if target.size < 2 or not np.isfinite(target).all() or np.any(target[1:] <= target[:-1]):
        raise ValueError("TIME_GRID_INVALID: target grid must contain at least two distinct samples.")
    if regular and count == len(native) and np.max(np.abs(target - native)) <= tolerance:
        return RegularizedHbRecording(native.copy(), recording.hbo.copy(), recording.hbr.copy(),
                                      recording, sfreq, interpolation_method, 0.0)
    right = np.searchsorted(native, target).clip(0, len(native) - 1)
    left = (right - 1).clip(0, len(native) - 1)
    nearest = np.minimum(abs(target - native[left]), abs(target - native[right]))
    max_deviation = float(np.max(nearest))
    if max_deviation > max_interpolation_deviation_s:
        raise ValueError("INTERPOLATION_DEVIATION_EXCEEDED")
    hbo = np.vstack([_interpolate(target, native, row, left, right) for row in recording.hbo])
    hbr = np.vstack([_interpolate(target, native, row, left, right) for row in recording.hbr])
    return RegularizedHbRecording(target, hbo, hbr, recording, sfreq, interpolation_method, max_deviation)
