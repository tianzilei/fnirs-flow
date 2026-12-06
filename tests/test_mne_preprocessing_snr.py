"""Numerical-stability regressions for SNR estimation."""

from __future__ import annotations

import numpy as np

from fnirs_flow.adapters.mne_nirs_preprocessing import compute_snr


def test_snr_stays_finite_at_high_sampling_rates():
    fs = 50.0
    time = np.arange(0.0, 300.0, 1.0 / fs)
    rng = np.random.default_rng(0)
    signal = np.sin(2.0 * np.pi * 0.05 * time) + 0.01 * rng.normal(size=time.size)

    snr = compute_snr(
        signal[None, :],
        fs=fs,
        signal_band=(0.01, 0.1),
        noise_band=(0.15, 0.4),
    )

    assert np.isfinite(snr[0])
    assert 0 < snr[0] < 120


def test_snr_rejects_invalid_sampling_rate():
    with np.testing.assert_raises(ValueError):
        compute_snr(np.zeros((1, 100)), fs=0.0)


def test_detect_bad_channels_uses_actual_sampling_rate():
    """The SNR mask must use the caller's sampling rate, not a hardcoded 10 Hz."""
    from fnirs_flow.adapters.mne_nirs_preprocessing import compute_snr, detect_bad_channels

    fs = 50.0
    time = np.arange(0.0, 60.0, 1.0 / fs)
    rng = np.random.default_rng(0)
    data = (10.0 + np.sin(2.0 * np.pi * 0.05 * time) + 0.01 * rng.normal(size=time.size))[None, :]

    result = detect_bad_channels(
        data,
        sci_values=np.array([1.0]),
        cv_threshold=10.0,
        snr_threshold=-100.0,
        fs=fs,
    )

    expected = compute_snr(data, fs=fs)
    assert np.isfinite(result["snr_values"][0])
    assert result["snr_values"][0] == expected[0]
    assert result["bad_mask"].tolist() == [False]


def test_detect_bad_channels_requires_sampling_rate():
    """Omitting fs must fail instead of silently assuming 10 Hz."""
    from fnirs_flow.adapters.mne_nirs_preprocessing import detect_bad_channels

    with np.testing.assert_raises(TypeError):
        detect_bad_channels(np.random.default_rng(0).normal(size=(2, 100)))
