"""Independent references for extrema and identities across GLM, CSV and ROI."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters import mne_nirs_analysis as a
from fnirs_flow.analysis import contrasts as c


def model(**kw):
    return {
        **dict(n_channels=1, conditions=["x"], regressor_names=["x", "y", "z"], betas=np.array([[1e16, 1, -1e16]])),
        **kw,
    }


def contrast(m=None, values=(1, 1, 1)):
    return a.estimate_contrast(m or model(), [dict(name="c", weights=values)])["contrasts"][0]


@pytest.mark.parametrize(
    "values,beta,exact",
    [
        ([1, 1, 1], [1e16, 1, -1e16], 1.0),
        ([2, 1, -2], [1e308, 2, 1e308], 2.0),
        ([1 - 2**-27, -1, 0], [1 + 2**-27, 1, 0], -(2**-54)),
    ],
)
def test_effect(values, beta, exact):
    assert contrast(model(betas=[beta]), values)["contrast_values"][0] == exact


@pytest.mark.parametrize(
    "kw",
    [
        dict(channel_indices=[1.1]),
        dict(channel_indices=[-1]),
        dict(channel_indices=[True]),
        dict(n_conditions=2),
        dict(n_regressors=3.1),
        dict(n_channels=True),
    ],
)
def test_bad_index(kw):
    with pytest.raises(ValueError):
        contrast(model(**kw))


def test_no_silent_replacement():
    with pytest.raises(ValueError, match="unique"):
        a.estimate_contrast(model(), [dict(name="x", weights=[1]), dict(name="x", weights=[-1])])
    with pytest.raises(ValueError):
        a.channel_output(dict(n_channels=1, n_contrasts=2, contrasts=[contrast(), contrast()]))
    with pytest.raises(ValueError):
        a.channel_output(dict(n_channels=1, n_contrasts=1, channel_indices=[2], contrasts=[contrast()]))
    with pytest.raises(ValueError):
        a.channel_output(dict(n_channels=2, n_contrasts=1, contrasts=[contrast()]))


def test_factor_matmul():
    # A rank-one error source contributes 1 despite near cancellation across coefficients.
    f = np.array([[1e16, 0, 0], [1, 0, 0], [-1e16, 0, 0]])
    cov = f @ f.T
    fit = model(noise_model="ar1", df=10, covariances=[cov], covariance_factors=[f])
    r = contrast(fit)
    assert r["standard_error"][0] == 1 and r["t_statistic"][0] == 1
    y = c.estimate_contrast(dict(beta=fit["betas"][0], covariance_factor=f, covariance=cov, df=10), np.ones(3))
    assert y["statistic"] == 1
    fit["df"] = True
    with pytest.raises(ValueError, match="degrees"):
        contrast(fit)


@pytest.mark.parametrize("scale", [1e-200, 1e200])
def test_covariance_standard_error_avoids_squaring_the_scale(scale):
    result = contrast(model(betas=[[1.0, 0, 0]], noise_model="ar1", df=10, covariances=[np.eye(3)]), [scale])
    assert result["standard_error"][0] == pytest.approx(scale, abs=0)
    assert result["t_statistic"][0] == pytest.approx(1.0)


def test_projection_cancellation():
    cov = np.diag([0.0, 1.0, 0.0]) + np.outer([1e8, 0.0, -1e8], [1e8, 0.0, -1e8])
    for option in (False, True):
        assert c.contrast_covariance(cov, np.ones((1, 3)), np.ones((1, 3)), optimize=option)[0, 0] == 1.0


@pytest.mark.parametrize("values,expected", [([1e308, 1e308], 1e308), ([1e16, 1, -1e16], 1 / 3)])
def test_safe_roi(values, expected):
    channels = [dict(channel_idx=i, c_beta=x) for i, x in enumerate(values)]
    mapping = {"x": list(range(len(values)))}
    out = a.roi_output(dict(channels=channels), roi_mapping=mapping)
    assert out["rois"][0]["c_beta_mean"] == expected
    with pytest.raises(ValueError, match="unique"):
        a.roi_output(dict(channels=channels + [channels[0]]), roi_mapping=mapping)
    with pytest.raises(ValueError):
        a.roi_output(dict(channels=[dict(channel_idx=0.5, c_beta=1.0)]), roi_mapping=mapping)


@pytest.mark.parametrize("events", [[[2, -1, 1]], [[2, 0, np.inf]], [[2, 0.5, 1]], [[2, 0, 1.5]]])
def test_invalid_block_input(events):
    with pytest.raises(ValueError):
        a.block_averaging(np.ones((1, 4)), np.array(events), 1.0, (-2, 0), (0, 1))


def test_trial_statistics():
    def blocks(x):
        return a.block_averaging(np.array([x]), np.array([[1, 0, 1], [3, 0, 1], [5, 0, 1]]), 1.0, (-1, 0), (0, 1))

    assert blocks([0, 1e16, 0, 1, 0, -1e16])["average"][0, 0] == 1 / 3
    with pytest.raises(ValueError, match="range"):
        blocks([0, 1.7e308, 0, 1.7e308, 0, -1.7e308])
    with pytest.raises(ValueError, match="range"):
        blocks([1.5e308, -1.5e308, 0, 1, 0, 2])
    with pytest.raises(ValueError):
        a.block_averaging(np.ones((1, 4)), np.array([[2, 0, 1]]), 1e308, (-2, 0), (0, 1))


@pytest.mark.parametrize(
    "params",
    [
        dict(drift_order=-1),
        dict(drift_order=True),
        dict(drift_order=1.5),
        dict(high_pass=-0.1),
        dict(high_pass=float("nan")),
        dict(high_pass=5),
        dict(event_id={"constant": 1}),
        dict(event_id={"drift_1": 1}),
        dict(event_id={"x": True}),
        dict(events=np.array([[1, 0, 2]])),
    ],
)
def test_model_settings(params):
    raw = SimpleNamespace(times=np.arange(100) / 10)
    with pytest.raises(ValueError):
        a.build_design_matrix(raw, **{**dict(events=np.array([[10, 0, 1]]), event_id={"x": 1}, sfreq=10.0), **params})


def test_reject_overflow_and_invalid_uncertainty(monkeypatch):
    from fnirs_flow.analysis import first_level_solvers

    X = np.ones((8, 1))
    data = np.arange(8, dtype=float)[None, :]
    raw = SimpleNamespace(get_data=lambda: data)
    design = dict(design_matrix=X, conditions=[])
    data[0, 0] = np.nan
    with pytest.raises(a.GLMInputDataError):
        a.first_level_glm(raw, design)
    data[0, 0] = 0.0
    for df, reason in [(2, "rank deficient"), (7, "numeric range")]:
        fit = dict(beta=[1e308], covariance=[[1.0]], residuals=data, covariance_factor=[[1.0]], df=df)
        monkeypatch.setattr(first_level_solvers, "fit_first_level", lambda *args, _f=fit, **kwargs: _f)
        with pytest.raises(ValueError, match=reason):
            a.first_level_glm(raw, design, noise_model="ar1")
    with pytest.raises(ValueError, match="OLS fit exceeds"):
        a.first_level_glm(raw, dict(design, design_matrix=X * 1e-311))
    with pytest.raises(ValueError, match="standard error"):
        contrast(model(noise_model="ar1", df=5, betas=[[0.0, 0.0, 0.0]], covariances=[np.eye(3) * 4]), [1.7e308])
    with pytest.raises(ValueError, match="statistic"):
        contrast(model(noise_model="ar1", df=5, betas=[[1e308, 0.0, 0.0]], covariances=[np.eye(3) * 1e-8]), [1.0])
    with pytest.raises(ValueError, match="COVARIANCE_NONFINITE"):
        c.contrast_covariance(np.eye(2), np.array([[1e300, 1.0]]), np.array([[1e300, 1.0]]))


def test_partial_roi_and_missing_channel():
    rows = [dict(channel_idx=0, task_beta=1), dict(channel_idx=1, control_beta=2)]
    report = a.roi_output(dict(channels=rows), roi_mapping={"part": [0, 1], "removed": [2]})
    assert report["rois"][1]["status"] == "no_retained_channels"
    assert not any(k.endswith("_mean") for k in report["rois"][0])
