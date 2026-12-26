"""Independent signal and design checks for MNE adapter outputs."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters import mne_nirs_analysis as analysis
from fnirs_flow.adapters.qc_metrics import QCMetricsCalculator


def raw(data):
    return SimpleNamespace(get_data=lambda: data, ch_names=["A", "B"], info={"sfreq": 10.})


def test_qc_metrics_at_extreme_scales_and_sensor_saturation():
    calc = QCMetricsCalculator()
    row = np.array([1., 2., 4., 2., 1.])
    for power in (-600, 0, 600):
        data = raw(np.ldexp(np.stack([row, row * 0]), power))
        assert calc.compute_cv(data) == pytest.approx({"A": row.std() / 2, "B": np.inf})
        assert calc.compute_snr(data) == pytest.approx({"A": 2 / np.std(np.diff(row)), "B": 0})
        assert calc.compute_saturation(data) == {"A": .2, "B": 0}
    for bad in (np.full((2, 5), np.nan), np.empty((2, 0))):
        assert np.isnan(calc.compute_saturation(raw(bad))["A"])
    with pytest.raises(ValueError, match="unique"):
        calc.compute_cv(raw(np.ones((1, 5))))
    with pytest.raises(ValueError, match="threshold"):
        calc.compute_saturation(data, -1)


def test_qc_report_retains_channel_identity_and_handles_missing_metrics(monkeypatch):
    mne = pytest.importorskip("mne")
    names = ["S1_D1 760", "S1_D1 850"]
    info = mne.create_info(names, 10., "fnirs_od")
    for channel, wave in zip(info["chs"], (760, 850), strict=True):
        channel["loc"][3:10] = [0, 0, 0, .03, 0, 0, wave]
    row = np.sin(2 * np.pi * np.arange(1000) / 10)
    data = mne.io.RawArray(np.stack([row, row]), info, verbose=False)
    calc = QCMetricsCalculator()
    reports = calc.compute_full_report(data)
    assert [r.channel for r in reports] == names
    assert [len(r.metrics) for r in reports] == [5, 5]
    for report in reports:
        assert all(m.channel == report.channel for m in report.metrics)
        assert report.metrics[-1].value == pytest.approx(.03)
    monkeypatch.setattr(mne.preprocessing.nirs, "scalp_coupling_index", lambda *a, **k: [1.])
    monkeypatch.setattr(mne.preprocessing.nirs, "source_detector_distances", lambda *a, **k: [])
    with pytest.raises(ValueError, match="SCI result length"):
        calc.compute_sci(data)
    with pytest.raises(ValueError, match="Distance result length"):
        calc.compute_sd_distances(info)
    for name in ("sci", "sd_distances", "snr", "cv", "saturation"):
        monkeypatch.setattr(calc, f"compute_{name}", lambda _: {})
    assert all(not report.metrics for report in calc.compute_full_report(data))


def test_block_standardization_uses_trial_baseline():
    x = np.array([[1, 3, 4, 5, 3, 5, 7, 8]], dtype=float)
    events = np.array([[0, 0, 1], [2, 0, 1], [6, 0, 1]])
    for power in (0, 650, -650):
        out = analysis.block_averaging(np.ldexp(x, power), events, 1., (-2, 0), (0, 2), "zscore")
        assert out["n_trials"] == 2 and out["n_excluded_trials"] == 1
        np.testing.assert_allclose(out["average"], [[2.5, 3.5]])
        np.testing.assert_allclose(out["sem"], [[.5, .5]])
    with pytest.raises(ValueError, match="nonconstant"):
        analysis.block_averaging(np.full((1, 15), .1), np.array([[12, 0, 1]]), 1., (-12, 0), (0, 2), "zscore")


@pytest.mark.parametrize("kwargs", [
    dict(data=np.ones(2)), dict(events=np.zeros((1, 2))), dict(events=np.array([[.5, 0, 1]])),
    dict(sfreq=np.inf), dict(baseline_correction="other"), dict(response_window=(0, .1)),
    dict(events=np.array([[0, 0, 1]])),
])
def test_invalid_blocks(kwargs):
    spec = dict(data=np.ones((1, 5)), events=np.array([[2, 0, 1]]), sfreq=1.,
                baseline_window=(-2, 0), response_window=(0, 2))
    with pytest.raises(ValueError):
        analysis.block_averaging(**{**spec, **kwargs})


def test_stimulus_samples_and_qc_pair_ids():
    for onset, duration in [(1, -1), (1.5, 0), (1, .5)]:
        with pytest.raises(ValueError):
            analysis.stimulus_sample_bounds(onset, duration, 20)
    for events, ids, rate in [(np.zeros((1, 2)), {}, 10.), (np.zeros((1, 3)), {}, np.nan),
                              (np.ones((1, 3)), {"X": 1, "Y": 1}, 1.), (np.full((1, 3), .5), {}, 1.)]:
        with pytest.raises(ValueError):
            analysis.build_design_matrix(None, events, ids, rate)
    for report in (None, dict(channel_names=["A"], bad_channel_mask=[0]),
                   dict(channel_names=["A"], bad_channel_mask=[True])):
        with pytest.raises(ValueError, match="QC_"):
            analysis.qc_exclusion_indices(raw([]), report)


@pytest.mark.parametrize("params", [
    dict(qc_excluded_indices=[-1]), dict(qc_excluded_indices=[2]), dict(short_channel_indices=[0, 1]),
    dict(short_channel_indices=[0]), dict(qc_excluded_indices=[0, 1]), dict(design_matrix=np.ones((3, 1))),
    dict(design_matrix=np.eye(6)), dict(design_matrix=np.full((6, 1), np.inf)),
    dict(design_matrix=np.ones((6, 2))),
])
def test_reject_invalid_design_or_channel_exclusions(params):
    data = raw(np.arange(12.).reshape(2, 6))
    design = {"design_matrix": np.ones((6, 1)), "conditions": [], **params}
    with pytest.raises(ValueError):
        analysis.first_level_glm(data, design)


def test_glm_noise_policy_and_exclusion_identity():
    design = {"design_matrix": np.ones((6, 1)), "conditions": []}
    data = raw(np.arange(12.).reshape(2, 6))
    with pytest.raises(ValueError, match="noise_model"):
        analysis.first_level_glm(data, design, noise_model="other")
    with pytest.raises(ValueError, match="nonfinite_policy"):
        analysis.first_level_glm(data, design, nonfinite_policy="other")
    invalid = raw(np.full((2, 6), np.nan))
    with pytest.raises(ValueError, match="nonfinite_policy"):
        analysis.first_level_glm(invalid, design, nonfinite_policy="other")
    with pytest.raises(analysis.GLMInputDataError, match="no fully finite"):
        analysis.first_level_glm(invalid, design, nonfinite_policy="drop_channels")
    data.annotations = SimpleNamespace(description=["BAD boundary"])
    with pytest.raises(ValueError, match="contiguous"):
        analysis.first_level_glm(data, design, noise_model="ar1")
    out = analysis.first_level_glm(data, dict(design, qc_excluded_indices=[0]))
    assert out["channel_indices"] == [1]
    np.testing.assert_allclose(out["betas"], [[8.5]])


def test_ols_extreme_design_keeps_representable_slope():
    # A tiny coefficient multiplied by a tiny response unit before division
    # by the regressor unit would be rounded to zero.
    x = np.ldexp(np.array([-1., -1., 1., 1.]), -1040)
    y = np.ldexp(np.array([1., -1., 1., -1.]), -1040) + x / 1024
    fit = analysis.first_level_glm(raw(np.stack([y, y])), {"design_matrix": x[:, None], "conditions": ["A"]})
    np.testing.assert_allclose(fit["betas"], np.full((2, 1), 1 / 1024), rtol=1e-10)


def model(**kwargs):
    return {"betas": [[1., 2.]], "n_channels": 1, "regressor_names": ["A", "bias"], "conditions": ["A"], **kwargs}


@pytest.mark.parametrize("params,contrast", [
    ({"betas": [[np.nan]]}, [1]), ({"n_channels": 2}, [1]), ({"regressor_names": ["A", "A"]}, [1]),
    ({"conditions": ["B"]}, [1]), ({}, [1, 2, 3]), ({}, [0]), ({}, [np.inf]),
    ({"betas": [[1e308, 1e308]]}, [2]), ({"noise_model": "ar1", "covariances": []}, [1]),
    ({"noise_model": "ar1", "covariances": [np.eye(2)], "covariance_factors": []}, [1]),
    ({"noise_model": "ar1", "covariances": [np.eye(2)], "df": 0}, [1]),
    ({"noise_model": "ar1", "covariances": [-np.eye(2)], "df": 4}, [1]),
])
def test_malformed_or_nonestimable_contrast(params, contrast):
    with pytest.raises(ValueError):
        analysis.estimate_contrast(model(**params), [{"weights": contrast}])


@pytest.mark.parametrize("names", [["A", "A"], ["A", "bias"], ["X"]])
def test_named_contrasts_must_identify_each_weight_once(names):
    with pytest.raises(ValueError):
        analysis.estimate_contrast(model(), [{"weights": [1], "conditions": names}])


@pytest.mark.parametrize("power", [600, -600])
def test_contrast_norm_with_large_or_small_weights(power):
    scale = float(2.**power)
    result = analysis.estimate_contrast(
        model(noise_model="ar1", covariances=[np.eye(2)], covariance_factors=[np.eye(2)], df=5),
        [{"name": "A", "weights": [scale, 0]}])
    values = result["contrasts"][0]
    assert values["standard_error"][0] == scale
    assert values["t_statistic"][0] == 1.
    with pytest.raises(ValueError, match="align"):
        analysis.channel_output(dict(result, chromophores=["hbr", "hbo"]))
    channels = analysis.channel_output(result)
    with pytest.raises(ValueError, match="aggregation"):
        analysis.roi_output(channels, aggregation="median")
    with pytest.raises(ValueError, match="unique"):
        analysis.roi_output(channels, roi_mapping={"R": [0, 0]})
