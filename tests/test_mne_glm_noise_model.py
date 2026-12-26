"""OLS and AR(1) noise-model regressions for the MNE first-level GLM."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters.mne_nirs_analysis import channel_output, estimate_contrast, first_level_glm, roi_output


def _ar1_noise(size: int, rho: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = np.zeros(size)
    for index in range(1, size):
        noise[index] = rho * noise[index - 1] + rng.normal()
    return noise


def _design(size: int) -> dict[str, object]:
    time = np.arange(size)
    x = np.column_stack([np.ones(size), np.sin(2 * np.pi * time / 40.0)])
    return {
        "design_matrix": x,
        "conditions": ["task"],
        "regressor_names": ["constant", "task"],
    }


def test_ar1_is_estimated_and_reduces_inflated_significance():
    size = 400
    design = _design(size)
    task = design["design_matrix"][:, 1]  # type: ignore[index]
    data = 1e-6 * (task + _ar1_noise(size, rho=0.8))
    raw = SimpleNamespace(get_data=lambda: data[None, :])

    ols = first_level_glm(raw, design, noise_model="ols")
    ar1 = first_level_glm(raw, design, noise_model="ar1")

    assert ar1["noise_model"] == "ar1"
    assert len(ar1["ar1_rho"]) == 1
    assert abs(ar1["ar1_rho"][0]) > 0.5
    assert abs(float(ar1["t_stats"][0, 1])) < abs(float(ols["t_stats"][0, 1]))


def test_unknown_noise_model_fails_closed():
    raw = SimpleNamespace(get_data=lambda: np.ones((1, 40)))

    try:
        first_level_glm(raw, _design(40), noise_model="ar1_irls")
    except ValueError as exc:
        assert "noise_model" in str(exc)
    else:  # pragma: no cover - assertion helper
        raise AssertionError("unknown noise model was accepted")


def test_ar1_nonzero_contrast_matches_whitened_reference_across_units():
    import statsmodels.api as sm

    size = 400
    design = _design(size)
    x = np.asarray(design["design_matrix"])
    x = np.column_stack((x, np.cos(np.arange(size) / 17)))
    design.update(design_matrix=x, regressor_names=["constant", "task", "control"], conditions=["task", "control"])
    y = x @ np.array([0.5, 1.0, 0.1]) + _ar1_noise(size, rho=0.7, seed=28)
    signals = np.vstack([y * 1e-6, y * 1e6])
    fit = first_level_glm(SimpleNamespace(get_data=lambda: signals), design, noise_model=" AR1 ")
    contrast = estimate_contrast(fit, [{"name": "difference", "weights": [1, -1]}])
    weights = np.array([0, 1, -1])
    np.testing.assert_allclose(fit["ar1_rho"][0], fit["ar1_rho"][1], atol=1e-12)
    for index, (row, rho) in enumerate(zip(signals, fit["ar1_rho"], strict=True)):
        first_sample_scale = np.sqrt(1 - rho**2)
        x_whitened = np.vstack([first_sample_scale * x[0], x[1:] - rho * x[:-1]])
        y_whitened = np.r_[first_sample_scale * row[0], row[1:] - rho * row[:-1]]
        reference = sm.OLS(y_whitened, x_whitened).fit().t_test(weights)
        result = channel_output(contrast)["channels"][index]

        np.testing.assert_allclose(result["difference_beta"], reference.effect[0], rtol=1e-9)
        np.testing.assert_allclose(result["difference_standard_error"], reference.sd[0, 0], rtol=1e-9)
        np.testing.assert_allclose(result["difference_t_statistic"], reference.tvalue[0, 0], rtol=1e-9)
        np.testing.assert_allclose(result["difference_p_value"], reference.pvalue, rtol=1e-9)
        assert result["difference_df"] == size - 3


def test_ar1_perfect_fit_retains_beta_and_leaves_inference_undefined():
    design = _design(60)
    x = np.asarray(design["design_matrix"])
    signals = np.vstack([np.zeros(60), np.full(60, np.nan), 1e-6 * (2 + 3 * x[:, 1])])
    fit = first_level_glm(
        SimpleNamespace(get_data=lambda: signals), design, noise_model="ar1", nonfinite_policy="drop_channels",
    )

    assert fit["channel_indices"] == [0, 2]
    assert fit["ar1_rho"] == [None, None]
    assert fit["ar1_iterations"] == [0, 0]
    channels = channel_output(estimate_contrast(fit, [{"name": "task", "weights": [1]}]))
    assert channels["channels"][1]["task_beta"] == pytest.approx(3e-6)
    assert all(row["task_t_statistic"] is None and row["task_p_value"] is None for row in channels["channels"])
    roi = roi_output(channels, roi_mapping={"region": [0, 2]})["rois"][0]
    assert roi == {"roi_name": "region", "n_channels": 2, "task_beta_mean": pytest.approx(1.5e-6)}


def test_ar1_nearly_collinear_sum_matches_whitened_reference():
    import statsmodels.api as sm

    from fnirs_flow.analysis.first_level_solvers import prais_winsten

    t = np.linspace(-1, 1, 200)
    z = np.sin(10 * t)
    x = np.c_[np.ones_like(t), t, t + 1e-9 * z]
    y = 0.2 + 0.7 * t + 0.1 * _ar1_noise(len(t), 0.5)
    fit = first_level_glm(SimpleNamespace(get_data=lambda: y[None, :]),
                          {"design_matrix": x, "conditions": []}, noise_model="ar1")
    result = estimate_contrast(fit, [{"name": "sum", "weights": [0, 1, 1]}])["contrasts"][0]
    reference_x, reference_y = prais_winsten(np.c_[np.ones_like(t), t, z], y, fit["ar1_rho"][0], True)
    reference = sm.OLS(reference_y, reference_x).fit()
    assert result["standard_error"][0] == pytest.approx(reference.bse[1], rel=2e-6)
    assert result["t_statistic"][0] == pytest.approx(reference.tvalues[1], rel=2e-6)


def test_ar1_rejects_known_recording_discontinuities():
    raw = SimpleNamespace(
        get_data=lambda: np.ones((1, 40)),
        annotations=SimpleNamespace(description=["BAD boundary"]),
    )
    with pytest.raises(ValueError, match="contiguous recording"):
        first_level_glm(raw, _design(40), noise_model="ar1")


def test_ols_uses_the_design_rank_for_coefficients_and_standard_errors():
    t = np.linspace(-1.0, 1.0, 100)
    x = np.column_stack((np.ones_like(t), t, t + 1e-9 * np.sin(10 * t)))
    y = 1 + 0.7 * t + 0.1 * np.cos(2 * t) + 0.002 * np.sin(10 * t)
    fit = first_level_glm(SimpleNamespace(get_data=lambda: y[None]), {"design_matrix": x, "conditions": ["task"]})
    # Solve by QR independently. The normal equations lose one direction on this design.
    q, r = np.linalg.qr(x)
    beta = np.linalg.solve(r, q.T @ y)
    sigma = np.linalg.norm(y - x @ beta) / np.sqrt(len(y) - 3)
    se = sigma * np.linalg.norm(np.linalg.inv(r), axis=1)
    np.testing.assert_allclose(fit["betas"][0], beta, rtol=2e-6)
    np.testing.assert_allclose(fit["t_stats"][0], beta / se, rtol=2e-6)


def test_ols_perfect_fit_is_not_estimable_without_affecting_other_channels():
    design = _design(120)
    x = np.asarray(design["design_matrix"])
    y = np.vstack((np.zeros(120), x[:, 1] + 0.25, x[:, 1] + np.cos(np.arange(120))))
    fit = first_level_glm(SimpleNamespace(get_data=lambda: y), design)
    np.testing.assert_allclose(fit["betas"][1], [0.25, 1.0])
    assert np.isnan(fit["t_stats"][:2]).all()
    assert np.isfinite(fit["t_stats"][2]).all()
    assert fit["data_quality"]["not_estimable_channel_indices"] == [0, 1]
    with pytest.raises(ValueError, match="rank deficient"):
        first_level_glm(SimpleNamespace(get_data=lambda: y), {**design, "design_matrix": x[:, [0, 1, 1]]})


def test_ols_long_recording_distinguishes_exact_fit_from_small_residuals():
    time = np.arange(50_000)
    task = np.sin(time * 0.14)
    x = np.column_stack((np.ones_like(task), task))
    signals = np.vstack((1 + 2 * task, task * 1e-6, task + 1e-8 * np.cos(time * 0.31)))
    fit = first_level_glm(SimpleNamespace(get_data=lambda: signals), {"design_matrix": x, "conditions": ["task"]})
    assert fit["data_quality"]["not_estimable_channel_indices"] == [0, 1]
    assert np.isnan(fit["t_stats"][:2]).all()
    assert np.isfinite(fit["t_stats"][2]).all()
