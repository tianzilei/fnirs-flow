"""Memory and behaviour regressions for processed-Hb time regularization."""

from __future__ import annotations

import tracemalloc
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters.processed_hb_mne_bridge import regularize_processed_hb_time


def _recording(times: np.ndarray, channels: int = 1) -> SimpleNamespace:
    """Minimal duck-typed recording: the function only reads timestamps/Hb arrays."""
    times = np.asarray(times, dtype=float)
    rng = np.random.default_rng(0)
    return SimpleNamespace(
        native_timestamps_s=times,
        hbo=rng.normal(size=(channels, times.size)),
        hbr=rng.normal(size=(channels, times.size)),
    )


def _kwargs(**overrides):
    values = {
        "max_duplicate_fraction": 0.0,
        "max_jitter_abs_s": 1.0,
        "max_jitter_relative": 1.0,
        "max_interpolation_deviation_s": 1.0,
    }
    values.update(overrides)
    return values


def test_searchsorted_deviation_matches_bruteforce():
    """The bounded lookup must reproduce the old broadcast nearest-time value exactly."""
    rng = np.random.default_rng(42)
    times = np.cumsum(0.1 + rng.normal(scale=1e-4, size=200))
    recording = _recording(times)
    target_sfreq = 10.0

    result = regularize_processed_hb_time(recording, target_sfreq_hz=target_sfreq, **_kwargs())

    count = int(np.floor((times[-1] - times[0]) * target_sfreq)) + 1
    target = times[0] + np.arange(count) / target_sfreq
    expected = float(np.max(np.min(np.abs(target[:, None] - times[None, :]), axis=1)))
    assert result.max_time_deviation_s == pytest.approx(expected, abs=1e-12)
    assert result.timestamps_s.shape == (count,)
    assert result.hbo.shape == recording.hbo.shape[:-1] + (count,)


def test_large_recording_stays_memory_bounded():
    """20 min @ 10 Hz previously allocated a ~2.3 GB count x samples matrix."""
    samples = 12_000
    times = np.arange(samples) / 10.0
    recording = _recording(times, channels=2)
    # Keep the recording arrays out of the measured region.
    tracemalloc.start()
    try:
        result = regularize_processed_hb_time(recording, target_sfreq_hz=10.0, **_kwargs())
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    expected_count = int(np.floor((times[-1] - times[0]) * 10.0)) + 1
    assert result.hbo.shape == (2, expected_count)
    # The old broadcast matrix alone would exceed 1 GB here; the bounded
    # implementation peaks in the low megabytes even with interpolation.
    assert peak < 16 * 1024 * 1024, f"peak allocation {peak / 1024**2:.1f} MiB is not bounded"


def test_single_timestamp_fails_with_structured_error():
    with pytest.raises(ValueError, match="INSUFFICIENT_TIMESTAMPS"):
        regularize_processed_hb_time(_recording(np.array([0.0])), **_kwargs())


def test_non_monotonic_timestamps_fail_closed():
    with pytest.raises(ValueError, match="TIMESTAMPS_NON_MONOTONIC"):
        regularize_processed_hb_time(_recording(np.array([0.0, 1.0, 0.5, 2.0])), **_kwargs())


def test_invalid_target_sampling_rate_fails_closed():
    recording = _recording(np.arange(100) / 10.0)
    with pytest.raises(ValueError, match="TARGET_SFREQ_INVALID"):
        regularize_processed_hb_time(recording, target_sfreq_hz=0.0, **_kwargs())
    with pytest.raises(ValueError, match="TARGET_SFREQ_INVALID"):
        regularize_processed_hb_time(recording, target_sfreq_hz=float("nan"), **_kwargs())


def test_excessive_target_sample_count_fails_before_allocation():
    recording = _recording(np.arange(100) / 10.0)
    with pytest.raises(ValueError, match="TARGET_SAMPLE_COUNT_EXCEEDED"):
        regularize_processed_hb_time(recording, target_sfreq_hz=1e6, **_kwargs())


def test_interpolation_deviation_gate_still_fires():
    times = np.arange(100) / 10.0
    recording = _recording(times)
    with pytest.raises(ValueError, match="INTERPOLATION_DEVIATION_EXCEEDED"):
        regularize_processed_hb_time(
            recording,
            target_sfreq_hz=13.0,
            **_kwargs(max_interpolation_deviation_s=0.0),
        )
