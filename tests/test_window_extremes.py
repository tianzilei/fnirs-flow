"""Frozen windows retain their original sample support and units."""

import numpy as np
import pytest

from fnirs_flow.execution.processed_hb_preflight import check_frozen_preset
from fnirs_flow.processed_hb.windows import (
    FrozenWindow,
)
from fnirs_flow.processed_hb.windows import (
    evaluate_processed_hb_window_qc as evaluate,
)
from fnirs_flow.processed_hb.windows import (
    extract_processed_hb_channel_window_features as extract,
)


def signal(x, dt=1.0):
    y = np.array(x, dtype=float)[:, None]
    return dict(time_s=np.arange(len(y)) * dt, hbo=y, hbr=-y, channel_names=["A"])


def features(data, window, **kwargs):
    qc = evaluate(data, [window])
    rows = extract(data, qc, [window], **kwargs)
    return {r["feature_name"]: r["feature_value"] for r in rows if r["chromophore"] == "hbo"}


@pytest.mark.parametrize("scale,dt", [(1e-240, 1e240), (1e240, 1e-240), (1.0, 1.0)])
def test_moments_and_area(scale, dt):
    data = signal(np.arange(5) * scale, dt)
    results = features(
        data, FrozenWindow("x", 0, 5 * dt), feature_names=["sd", "auc_abs_signal", "mean", "median", "iqr"]
    )
    assert results["sd"] / scale == pytest.approx(np.sqrt(2.5))
    for key in ("mean", "iqr", "median"):
        assert results[key] / scale == pytest.approx(2)
    assert results["auc_abs_signal"] == pytest.approx(8)


@pytest.mark.parametrize("unit", [1e-230, 1e230])
def test_slope_units(unit):
    d = signal(np.arange(4) * unit, unit)
    assert features(d, FrozenWindow("x", 0, 4 * unit), feature_names=["linear_slope"])["linear_slope"] == pytest.approx(
        1
    )


def test_large_baseline_and_small_median():
    window = FrozenWindow("x", 0, 3)
    result = features(signal([1e308] * 3), window, feature_names=["mean", "sd", "median"])
    assert result == dict(mean=1e308, sd=0.0, median=1e308)
    result = features(signal([1e-270, 2e-270, 1e270]), window, feature_names=["median"])
    assert result["median"] == 2e-270
    result = features(signal([1e16, 1, -1e16]), window, feature_names=["mean"])
    assert result["mean"] == 1 / 3
    for name in ("iqr", "sd", "auc_abs_signal"):
        with pytest.raises(ValueError):
            features(signal([-1.7e308, -1.7e308, 1.7e308, 1.7e308]), FrozenWindow("x", 0, 4), feature_names=[name])


def test_same_count_different_support():
    d = signal([1, 2, 3, 4, 5])
    w = FrozenWindow("x", 0, 5)
    qc = evaluate(d, [w], artifact_mask=[0, 0, 0, 0, 1])
    with pytest.raises(ValueError, match="QC"):
        extract(d, qc, [w], artifact_mask=[0, 1, 0, 0, 0])
    with pytest.raises(ValueError, match="QC"):
        extract(d, qc, [FrozenWindow("x", 0, 4)])
    with pytest.raises(ValueError, match="QC"):
        extract(d, [{**qc[0], "valid_sample_count": 4.5}], [w], artifact_mask=[0, 0, 0, 0, 1])


@pytest.mark.parametrize("count", [3, 4])
def test_artifact_duration_clipped_at_right_boundary(count):
    d = signal(np.arange(count))
    qc = evaluate(
        d,
        [FrozenWindow("x", 0, 2.2)],
        artifact_mask=np.arange(count) == 2,
        min_valid_sample_fraction=0.5,
        max_artifact_duration_s=0.25,
    )
    assert qc[0]["longest_artifact_duration_s"] == pytest.approx(0.2)
    assert qc[0]["qc_status"] == "pass"


@pytest.mark.parametrize("params", [dict(sd_ddof=0.5), dict(sd_ddof=True), dict(feature_names=["mean", "mean"])])
def test_invalid_feature_contract(params):
    with pytest.raises(ValueError):
        features(signal([1, 2, 3]), FrozenWindow("x", 0, 3), **params)


@pytest.mark.parametrize(
    "key,value",
    [
        ("hbt_absolute_tolerance", -1.0),
        ("event_coverage_tolerance_s", True),
        ("hbt_exceedance_fraction_max", 1.2),
        ("low_weight_fraction_max", "0.2"),
        ("whitening_improvement_min", "NaN"),
    ],
)
def test_reject_silent_qc_bypass(key, value):
    with pytest.raises(ValueError, match="qc_gates." + key):
        check_frozen_preset(dict(qc_gates={key: value}))
