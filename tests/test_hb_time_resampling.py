"""Validate interpolation on the same physical time axis, including nonzero time origins."""

from fractions import Fraction
from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.adapters.processed_hb_mne_bridge import regularize_processed_hb_time


def sample(t, y=None, **settings):
    data = np.asarray([y if y is not None else np.arange(len(t))], float)
    rec = NS(native_timestamps_s=np.asarray(t, float), hbo=data, hbr=-data)
    opts = dict(
        max_duplicate_fraction=0.0, max_jitter_abs_s=0.0, max_jitter_relative=0.0, max_interpolation_deviation_s=1.0
    )
    return regularize_processed_hb_time(rec, **{**opts, **settings})


@pytest.mark.parametrize(
    "t,opts,reason",
    [
        ([0.0, 1.0], dict(interpolation_method="nearest"), "METHOD_UNSUPPORTED"),
        ([0.0, 1.0], dict(max_jitter_abs_s=-1.0), "GRID_INVALID"),
        ([0.0, 1.0], dict(max_duplicate_fraction=1.2), "GRID_INVALID"),
        ([0.0, np.inf], {}, "GRID_INVALID"),
        ([0.0], {}, "GRID_INVALID"),
        ([0.0, 1.0, 1.0], {}, "DUPLICATE_TIMESTAMP"),
        ([0.0, 1.0, 1.0], dict(max_duplicate_fraction=0.8), "GRID_INVALID"),
        ([0.0, 1.0, 0.5], {}, "GRID_INVALID"),
        ([0.0, 0.7, 2.0], {}, "JITTER_EXCEEDED"),
        ([1e15, 1e15 + 1, 1e15 + 4], {}, "JITTER_EXCEEDED"),
        ([0.0, 1.0], dict(target_sfreq_hz=-1), "GRID_INVALID"),
        ([0.0, 1.0], dict(target_sfreq_hz=True), "GRID_INVALID"),
        ([0.0, 1.0], dict(target_sfreq_hz=0.5), "GRID_INVALID"),
        ([0.0, 1.0], dict(target_sfreq_hz=2, max_interpolation_deviation_s=0.49), "DEVIATION_EXCEEDED"),
        ([0.0, 2.0], dict(target_sfreq_hz=1e308), "GRID_INVALID"),
        ([-1e308, 1e308], {}, "GRID_INVALID"),
        ([0.0, 2.0], dict(target_sfreq_hz=1e27), "GRID_INVALID"),
        ([0.0, 1e-318], {}, "GRID_INVALID"),
    ],
)
def test_reject(t, opts, reason):
    with pytest.raises(ValueError, match=reason):
        sample(t, **opts)


@pytest.mark.parametrize(
    "dt,a,b", [(1.0, 1e308, -1e308), (0.01, 0.0, 1e308), (1e170, 1e-200, 3e-200), (1.0, -1e100, 1e100), (1.0, 2.0, 6.0)]
)
def test_interpolation_keeps_finite_convex_combinations(dt, a, b):
    rec = sample([0.0, dt], [a, b], target_sfreq_hz=2 / dt, max_interpolation_deviation_s=dt)
    t = Fraction.from_float(float(rec.timestamps_s[1])) / Fraction.from_float(dt)
    exact = float((1 - t) * Fraction.from_float(a) + t * Fraction.from_float(b))
    assert np.isfinite(rec.hbo).all()
    assert rec.hbo[0, 1] == pytest.approx(exact, rel=1e-14, abs=0)
    np.testing.assert_array_equal(rec.hbr, -rec.hbo)
    np.testing.assert_array_equal(rec.hbo[0, ::2], [a, b])


def test_clipped_final_and_offset():
    rec = sample([2.0, 2.5, 3.0], [2.0, 3.0, 4.0], target_sfreq_hz=2.5)
    np.testing.assert_allclose(rec.timestamps_s, [2.0, 2.4, 2.8])
    np.testing.assert_allclose(rec.hbo, [[2.0, 2.8, 3.6]])
    assert rec.max_time_deviation_s == pytest.approx(0.2)
    rec = sample(np.arange(40) / 10.0)
    rec.hbo[0, 1] = 99
    assert rec.source.hbo[0, 1] == 1 and rec.target_sfreq_hz == pytest.approx(10)


def test_invalid_dimensions_and_signal():
    settings = dict(
        max_duplicate_fraction=0.0, max_jitter_abs_s=0.0, max_jitter_relative=0.0, max_interpolation_deviation_s=0.0
    )
    for x, y, code in [
        (np.empty((0, 2)), np.empty((0, 2)), "SHAPE"),
        (np.zeros((1, 3)), np.zeros((1, 2)), "SHAPE"),
        (np.zeros((1, 2)), np.array([[1.0, np.inf]]), "NONFINITE"),
    ]:
        with pytest.raises(ValueError, match=code):
            regularize_processed_hb_time(NS(native_timestamps_s=[0.0, 1.0], hbo=x, hbr=y), **settings)
