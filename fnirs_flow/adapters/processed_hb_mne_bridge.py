"""Explicit time regularization for processed-Hb recordings.

This module does not infer events and never replaces the delivered native
timestamps. It creates a separate runtime view after all thresholds pass.

The nearest-native-time check is computed with a sorted lookup instead of a
``count x samples`` broadcast matrix.  The previous implementation allocated
roughly 2.3 GB for a 20 minute recording at 10 Hz before the deviation gate
could reject a bad configuration.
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
    """Build an equidistant runtime view, failing closed on every gate.

    Raises:
        ValueError: If the recording has fewer than two samples, timestamps
            are not strictly increasing, the requested target sampling rate is
            invalid or would explode the sample count, or any QC gate fails.
    """
    if interpolation_method != "linear":
        raise ValueError("INTERPOLATION_METHOD_UNSUPPORTED: only linear interpolation is supported")
    native = np.asarray(recording.native_timestamps_s, dtype=float)
    if native.ndim != 1:
        raise ValueError("TIMESTAMPS_INVALID: native timestamps must be one-dimensional")
    # A single timestamp cannot define jitter or a sampling rate; fail with a
    # structured message instead of the previous zero-size-array error.
    if native.size < 2:
        raise ValueError("INSUFFICIENT_TIMESTAMPS: at least two native timestamps are required")
    dt = np.diff(native)
    if np.any(dt < 0):
        # Sorted timestamps are required by the nearest-neighbour lookup (and
        # by interpolation); the previous broadcast matrix silently mixed
        # out-of-order samples into the deviation calculation.
        raise ValueError("TIMESTAMPS_NON_MONOTONIC: native timestamps must be strictly increasing")
    median_dt = float(np.median(dt))
    if not np.isfinite(median_dt) or median_dt <= 0:
        raise ValueError("SAMPLING_INTERVAL_INVALID: median timestamp interval must be positive")
    duplicate_fraction = float(np.mean(dt == 0))
    jitter_abs = float(np.max(np.abs(dt - median_dt)))
    jitter_relative = jitter_abs / median_dt
    if duplicate_fraction > max_duplicate_fraction:
        raise ValueError("DUPLICATE_TIMESTAMP_FRACTION_EXCEEDED")
    if jitter_abs > max_jitter_abs_s or jitter_relative > max_jitter_relative:
        raise ValueError("SAMPLING_JITTER_EXCEEDED")
    if target_sfreq_hz is None:
        sfreq = 1.0 / median_dt
    else:
        sfreq = float(target_sfreq_hz)
    # Zero previously fell back to the native rate silently; a non-positive or
    # non-finite request is a configuration error.
    if not np.isfinite(sfreq) or sfreq <= 0:
        raise ValueError("TARGET_SFREQ_INVALID: target sampling rate must be finite and positive")
    count = int(np.floor((native[-1] - native[0]) * sfreq)) + 1
    # Guard against a misconfigured rate exhausting memory before the
    # interpolation-deviation gate can report a useful error.
    if count > 10 * native.size:
        raise ValueError(f"TARGET_SAMPLE_COUNT_EXCEEDED: {count} target samples for {native.size} native samples")
    target = native[0] + np.arange(count) / sfreq

    # Nearest native timestamp: for a sorted timeline the closest point is one
    # of the two insertion neighbours, so O(count) memory is enough.
    right = np.searchsorted(native, target, side="left")
    left = np.clip(right - 1, 0, native.size - 1)
    right = np.clip(right, 0, native.size - 1)
    nearest = np.minimum(np.abs(target - native[left]), np.abs(native[right] - target))
    max_deviation = float(np.max(nearest))
    if max_deviation > max_interpolation_deviation_s:
        raise ValueError("INTERPOLATION_DEVIATION_EXCEEDED")
    hbo = np.vstack([np.interp(target, native, row) for row in recording.hbo])
    hbr = np.vstack([np.interp(target, native, row) for row in recording.hbr])
    return RegularizedHbRecording(target, hbo, hbr, recording, sfreq, interpolation_method, max_deviation)
