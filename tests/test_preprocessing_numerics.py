"""Preprocessing checks with explicit units, sample offsets and reference signals."""

import numpy as np
import pytest

from fnirs_flow.adapters import mne_nirs_preprocessing as prep


@pytest.mark.parametrize("power", [0, 640, -640])
def test_joint_projection_retains_mean_and_orthogonal_contrast(power):
    a, b, c = np.array([[1, 1, -1, -1], [1, -1, 1, -1], [1, -1, -1, 1]], dtype=float)
    data = np.stack([np.ldexp(a, power), np.ldexp(b, -power), 8 + 3 * a + b + 2 * c])
    cleaned = prep.short_channel_regression(data, [True, True, False], "joint_ols")
    np.testing.assert_array_equal(cleaned[:2], data[:2])
    np.testing.assert_allclose(cleaned[2], 8 + 2 * c, rtol=1e-14)


def test_legacy_coefficient_and_joint_ols_have_distinct_replay_contracts():
    data = np.array([[1, -1, 1, -1], [0, 0, 0, 0], [3, 1, 3, 1]])
    mask = [True, True, False]
    legacy = prep.short_channel_regression(data, mask, "linear")
    np.testing.assert_allclose(legacy[2], 2 - data[0] / 3)
    np.testing.assert_allclose(prep.short_channel_regression(data, mask, "joint_ols")[2], 2)


@pytest.mark.parametrize("short,mask", [
    ([1., 0.], [True, True]), ([1., 0.], [False, False]),
    ([np.nan, 1.], [True, False]), ([.1, .1], [True, False]),
])
def test_no_estimable_pair(short, mask):
    data = np.array([short, [1., 2.]])
    np.testing.assert_equal(prep.short_channel_regression(data, mask, "joint_ols"), data)


@pytest.mark.parametrize("data,mask,method", [
    ([[1]], [1], "linear"), ([[1]], [True, True], "joint_ols"), ([1], [True], "linear"),
    ([[]], [True], "joint_ols"), ([[1]], [True], "other"),
])
def test_malformed_regression(data, mask, method):
    with pytest.raises(ValueError):
        prep.short_channel_regression(data, mask, method)


def test_motion_preserves_fractional_corrections_and_units():
    hbo = np.array([[1, 3, 5]])
    hbr = np.array([[2, 1, 0]])
    for power in (0, 600, -600):
        a, b = prep.cbsi_motion_correction(np.ldexp(hbo, power), np.ldexp(hbr, -power))
        np.testing.assert_allclose(np.ldexp(a, -power), [[-1.5, .5, 2.5]])
        np.testing.assert_allclose(np.ldexp(b, power), [[.75, -.25, -1.25]])
    oxy, deoxy = prep.cbsi_motion_correction(np.vstack([hbo, hbo * 0 + 1]), np.vstack([hbr * 0, hbr]))
    np.testing.assert_equal(oxy, [[.5, 1.5, 2.5], [.5, .5, .5]])
    np.testing.assert_equal(deoxy, [[-.5, -1.5, -2.5], [0, 0, 0]])
    for invalid in (hbr[:, :1], np.full_like(hbr, np.nan, dtype=float)):
        with pytest.raises(ValueError, match="CBSI"):
            prep.cbsi_motion_correction(hbo, invalid)


def test_spline_on_integer_anchors_matches_cubic():
    data = np.array([[0, 1, 99, 1, 0]])
    mask = np.array([[False, False, True, False, False]])
    repaired = prep.spline_motion_correction(data, artifact_mask=mask)
    np.testing.assert_allclose(repaired, [[0, 1, 4 / 3, 1, 0]])
    np.testing.assert_equal(prep.spline_motion_correction(data), data)
    assert data[0, 2] == 99
    for kwargs in (dict(spline_segments=0), dict(artifact_mask=data)):
        with pytest.raises(ValueError):
            prep.spline_motion_correction(data, **kwargs)


def test_wavelet_does_not_quantize():
    pytest.importorskip("pywt")
    data = np.stack([np.arange(81) % 11, np.zeros(81, dtype=int)])
    result = prep.wavelet_motion_correction(data, 2)
    np.testing.assert_allclose(result, prep.wavelet_motion_correction(data.astype(float), 2))
    np.testing.assert_equal(result[1], 0)
    assert np.any(result != result.astype(int))
    for level, scheme in [(2, "invalid"), (19, "hard")]:
        with pytest.raises(ValueError):
            prep.wavelet_motion_correction(data, level, scheme)


def test_degenerate_decompositions():
    pytest.importorskip("sklearn")
    with pytest.raises(ValueError, match="ICA"):
        prep.ica_motion_correction(np.ones((2, 50)))
    with pytest.raises(ValueError, match="PCA"):
        prep.pca_motion_correction(np.ones((2, 50)), threshold=np.inf)


def test_qc_scale_invariance_and_invalid_samples():
    t = np.arange(500) / 10
    signal = 3 + np.sin(.2 * np.pi * t) + .1 * np.cos(2 * np.pi * t)
    data = np.ldexp(signal, [[0], [600], [-600]])
    snr = prep.compute_snr(data)
    assert np.isfinite(snr[0])
    np.testing.assert_allclose(snr, snr[0])
    np.testing.assert_allclose(prep.compute_coefficient_of_variation(data), np.sqrt(.505) / 3)
    assert np.isneginf(prep.compute_snr(np.full((1, 500), .1))[0])
    assert np.isneginf(prep.compute_snr(data, fs=.5)).all()
    assert np.isposinf(prep.compute_coefficient_of_variation([[1, -1]])[0])
    for method in (prep.compute_snr, prep.compute_coefficient_of_variation):
        with pytest.raises(ValueError, match="2D"):
            method(signal)
    for invalid in (signal, data):
        with pytest.raises(ValueError):
            prep.detect_bad_channels(invalid, fs=10, sci_values=[.9])
    for name in ("cv_threshold", "sci_threshold", "snr_threshold"):
        with pytest.raises(ValueError):
            prep.detect_bad_channels(data, fs=10, **{name: np.nan})


def test_filter_preserves_nonzero_time_origin_and_annotations():
    mne = pytest.importorskip("mne")
    from scipy.signal import butter, sosfiltfilt

    data = np.sin(.08 * np.arange(500))[None, :]
    raw = mne.io.RawArray(data.copy(), mne.create_info(["A"], 10., "eeg"), first_samp=25, verbose=False)
    raw.set_annotations(mne.Annotations([5.], [.1], ["task"]))
    raw._fnirs_flow_acquisition = {"unit": "m"}
    for low, high, kind in [(.1, None, "high"), (None, .2, "low"), (None, None, "")]:
        filtered = prep.filter_raw(raw, low, high)
        assert filtered.first_samp == 25
        np.testing.assert_equal(filtered.annotations.onset, [7.5])
        assert filtered._fnirs_flow_acquisition == raw._fnirs_flow_acquisition
        if kind:
            sos = butter(4, low or high, btype=kind, fs=10., output="sos")
            np.testing.assert_allclose(filtered.get_data(), sosfiltfilt(sos, data))
    np.testing.assert_equal(raw.get_data(), data)
    with pytest.raises(ValueError, match="filter implementation"):
        prep.filter_raw(raw, method="unsupported")
    with pytest.raises(ValueError, match="notch"):
        prep.notch_filter(raw, method="unsupported")
    filtered = prep.notch_filter(raw, freqs=[2.], method="scipy_butterworth_sos", verbose=False)
    assert np.isfinite(filtered.get_data()).all()
    np.testing.assert_equal(filtered.annotations.onset, raw.annotations.onset)
