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
