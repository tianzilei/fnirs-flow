from __future__ import annotations

import numpy as np
import pytest
import statsmodels.api as sm

from fnirs_flow.analysis.contrasts import estimate_contrast
from fnirs_flow.analysis.first_level_solvers import (
    SolverConfig,
    _check_covariance,
    _huber_weights,
    _weighted_fit,
    fit_first_level,
    prais_winsten,
)
from fnirs_flow.analysis.numerics import finite_matmul, lag_one_correlation


def test_constant_decimal_lag_has_no_correlation():
    assert lag_one_correlation(np.array([.1, .1, .1, .2])) is None


@pytest.mark.parametrize("field, value", [
    ("huber_c", np.nan), ("rho_bound", 1), ("irls_beta_tolerance", np.inf),
    ("ar_max_iterations", 0), ("minimum_effective_weight", -0.5),
])
def test_invalid_parameters_do_not_silently_disable_solver_checks(field, value):
    with pytest.raises(ValueError, match=field):
        SolverConfig(**{field: value})


def test_singleton_inner_dimension_is_not_a_valid_matrix_product():
    with pytest.raises(ValueError, match="dimensions"):
        finite_matmul(np.ones((3, 1)), np.arange(5.0))


def test_rank_cutoff_is_relative_and_matches_the_actual_solve():
    t = np.linspace(-1, 1, 60)
    x = np.c_[t, t + 1e-5 * np.sin(np.arange(len(t)))]
    for scale in (1e-7, 1, 1e7):
        with pytest.raises(ValueError, match="rank deficient"):
            fit_first_level(t**2, scale * x, solver_config=SolverConfig(rank_rcond=1e-3))


@pytest.mark.parametrize("solver", ["ols", "ar1", "ar1_irls"])
def test_exact_linear_fit_keeps_coefficients_but_has_no_inference(solver):
    t = np.linspace(-1, 1, 60)
    fit = fit_first_level((2 + t) * 1e-9, np.c_[np.ones_like(t), t], solver_requested=solver)
    np.testing.assert_allclose(fit["beta"], [2e-9, 1e-9], rtol=1e-13)
    assert fit["calculation_status"] == "not_estimable"
    assert np.isnan(fit["statistic"]).all() and np.isnan(fit["p_value"]).all()
    with pytest.raises(ValueError, match="NOT_ESTIMABLE"):
        estimate_contrast(fit, np.array([0, 1]))


@pytest.mark.parametrize("solver", ["ols", "ar1", "ar1_irls"])
def test_response_and_design_units_do_not_change_inference(solver):
    t = np.linspace(-1, 1, 120)
    x = np.c_[np.ones_like(t), t]
    y = 2 + t + np.random.default_rng(123).normal(size=len(t))
    y[9] += 10
    reference = fit_first_level(y, x, solver_requested=solver)
    scaled = fit_first_level(y * 1e-17, x * [1, 1e-15], solver_requested=solver)
    np.testing.assert_allclose(scaled["statistic"], reference["statistic"], rtol=1e-9)
    np.testing.assert_allclose(scaled["weights"], reference["weights"], rtol=1e-9)
    np.testing.assert_allclose(scaled["residuals"] / 1e-17, reference["residuals"], atol=1e-10)
    assert scaled["ar1_rho"] == pytest.approx(reference["ar1_rho"], abs=1e-10)


def test_contrast_covariance_is_projected_before_squaring():
    t = np.linspace(-1, 1, 100)
    z = np.sin(10 * t)
    x = np.c_[np.ones_like(t), t, t + 1e-9 * z]
    y = 1 + 0.7 * t + 0.1 * np.cos(2 * t) + 0.002 * z
    fit = fit_first_level(y, x)
    result = estimate_contrast(fit, np.array([0, 1, 1]))
    # In the well-conditioned basis the sum is the slope on t.
    reference = sm.OLS(y, np.c_[np.ones_like(t), t, z]).fit()
    assert result["standard_error"] == pytest.approx(reference.bse[1], rel=2e-6)
    assert result["statistic"] == pytest.approx(reference.tvalues[1], rel=2e-6)
    joint = estimate_contrast(fit, np.eye(3)[1:])
    assert joint["statistic"] == pytest.approx(reference.fvalue, rel=2e-6)


def test_wald_tests_preserve_small_nonzero_weights_and_reject_negative_variance():
    fit = {"beta": [1.0, -1.0], "covariance": [[1.0, 0.0], [0.0, 1.0]], "df": 42}
    assert estimate_contrast(fit, np.array([1e-12, 0]))["statistic"] == pytest.approx(1)
    assert estimate_contrast(fit, np.diag([1.0, 1e-12]))["statistic"] == pytest.approx(1)
    with pytest.raises(ValueError, match="NOT_PSD"):
        estimate_contrast({**fit, "covariance": [[1, 2], [2, 1]]}, np.eye(2))


def test_ols_beta_covariance_and_contrast_are_reconstructable():
    x = np.c_[np.ones(50), np.linspace(-1, 1, 50)]
    y = x @ np.array([2.0, 3.0]) + np.sin(np.arange(50)) * 0.01
    fit = fit_first_level(y, x, solver_requested="ols")
    assert fit["solver_effective"] == "ols"
    assert np.allclose(fit["beta"], [2, 3], atol=0.01)
    result = estimate_contrast(fit, np.array([0.0, 1.0]))
    assert np.isclose(result["estimate"], fit["beta"][1])
    assert result["covariance"] >= 0


def test_ar1_is_effective_prewhitening_not_ols_label():
    rng = np.random.default_rng(7)
    x = np.c_[np.ones(100), np.linspace(-1, 1, 100)]
    noise = np.zeros(100)
    for i in range(1, 100):
        noise[i] = 0.7 * noise[i - 1] + rng.normal(scale=0.1)
    fit = fit_first_level(x @ np.array([1.0, 2.0]) + noise, x, solver_requested="ar1")
    assert fit["solver_effective"] == "ar1"
    assert abs(fit["ar1_rho"]) > 0.1
    assert np.asarray(fit["covariance"]).shape == (2, 2)


def test_rank_deficient_design_fails_closed():
    x = np.c_[np.ones(20), np.ones(20)]
    with __import__("pytest").raises(ValueError, match="rank deficient"):
        fit_first_level(np.arange(20.0), x, solver_requested="ols")


def test_ols_matches_statsmodels_reference():
    rng = np.random.default_rng(41)
    x = np.c_[np.ones(120), np.linspace(-1, 1, 120), np.sin(np.linspace(0, 4, 120))]
    y = x @ np.array([0.5, -1.2, 0.7]) + rng.normal(scale=0.2, size=120)
    fit = fit_first_level(y, x, solver_requested="ols")
    reference = sm.OLS(y, x).fit()
    assert np.allclose(fit["beta"], reference.params, rtol=1e-12, atol=1e-12)
    assert np.allclose(fit["covariance"], reference.cov_params(), rtol=1e-10, atol=1e-12)
    assert fit["df"] == reference.df_resid


def test_multidimensional_contrast_uses_wald_f():
    x = np.c_[np.ones(80), np.linspace(-1, 1, 80), np.sin(np.linspace(0, 6, 80))]
    y = x @ np.array([1.0, 0.5, -0.25]) + np.cos(np.arange(80)) * 0.02
    fit = fit_first_level(y, x, solver_requested="ols")
    result = estimate_contrast(fit, np.array([[0, 1, 0], [0, 0, 1]]))
    assert result["statistic_type"] == "F"
    assert result["contrast_dimension"] == 2
    assert np.asarray(result["covariance_matrix"]).shape == (2, 2)


def test_ar1_matches_explicit_final_prais_winsten_fit():
    rng = np.random.default_rng(17)
    x = np.c_[np.ones(160), np.linspace(-1, 1, 160), np.sin(np.linspace(0, 5, 160))]
    noise = np.zeros(160)
    for index in range(1, len(noise)):
        noise[index] = 0.55 * noise[index - 1] + rng.normal(scale=0.15)
    y = x @ np.array([0.2, 1.1, -0.4]) + noise
    fit = fit_first_level(y, x, solver_requested="ar1")
    whitened_x, whitened_y = prais_winsten(x, y, float(fit["ar1_rho"]), True)
    reference_beta = np.linalg.lstsq(whitened_x, whitened_y, rcond=None)[0]
    reference = sm.OLS(whitened_y, whitened_x).fit()
    assert np.allclose(fit["beta"], reference_beta, rtol=1e-10, atol=1e-12)
    assert np.allclose(fit["covariance"], reference.cov_params(), rtol=1e-9, atol=1e-12)


def test_ar1_irls_matches_explicit_staged_reference():
    rng = np.random.default_rng(23)
    x = np.c_[np.ones(140), np.linspace(-1, 1, 140)]
    y = x @ np.array([1.0, -0.8]) + rng.normal(scale=0.1, size=140)
    y[[20, 70, 120]] += [2.0, -2.5, 1.8]
    config = SolverConfig()
    fit = fit_first_level(y, x, solver_requested="ar1_irls", solver_config=config)
    whitened_x, whitened_y = prais_winsten(x, y, float(fit["ar1_rho"]), True)
    beta = np.linalg.lstsq(whitened_x, whitened_y, rcond=None)[0]
    weights = np.ones(len(whitened_y))
    for _ in range(config.irls_max_iterations):
        next_weights, _ = _huber_weights(whitened_y - whitened_x @ beta, config.huber_c)
        next_beta, _ = _weighted_fit(whitened_y, whitened_x, next_weights, config.rank_rcond)
        if (
            np.max(np.abs(next_beta - beta)) <= config.irls_beta_tolerance
            and np.max(np.abs(next_weights - weights)) <= config.irls_weight_tolerance
        ):
            beta, weights = next_beta, next_weights
            break
        beta, weights = next_beta, next_weights
    assert np.allclose(fit["beta"], beta, rtol=1e-11, atol=1e-12)
    assert np.allclose(fit["weights"], weights, rtol=1e-11, atol=1e-12)


def test_ar_and_irls_nonconvergence_fail_closed():
    x = np.c_[np.ones(60), np.linspace(-1, 1, 60)]
    y = x @ np.array([1.0, 2.0]) + np.sin(np.arange(60))
    with pytest.raises(ValueError, match="AR_NOT_CONVERGED"):
        fit_first_level(
            y,
            x,
            solver_requested="ar1",
            solver_config=SolverConfig(ar_max_iterations=1, ar_tolerance=0.0),
        )
    with pytest.raises(ValueError, match="IRLS_NOT_CONVERGED"):
        fit_first_level(
            y + (np.arange(60) == 15) * 20,
            x,
            solver_requested="ar1_irls",
            solver_config=SolverConfig(irls_max_iterations=1),
        )


def test_covariance_numeric_gates_honor_tolerances():
    config = SolverConfig(covariance_symmetry_atol=1e-6, covariance_psd_tolerance=1e-6)
    _check_covariance(np.array([[1.0, 1e-8], [0.0, 1.0]]), config)
    _check_covariance(np.array([[1.0, 0.0], [0.0, -5e-7]]), config)
    with pytest.raises(ValueError, match="COVARIANCE_ASYMMETRIC"):
        _check_covariance(np.array([[1.0, 1e-3], [0.0, 1.0]]), config)
    with pytest.raises(ValueError, match="COVARIANCE_NOT_PSD"):
        _check_covariance(np.array([[1.0, 0.0], [0.0, -1e-3]]), config)


def test_ar1_covariance_is_stable_for_an_ill_conditioned_whitened_design():
    rng = np.random.default_rng(73)
    time = np.linspace(0, 8, 200)
    x = np.c_[np.ones(len(time)), np.sin(time), np.sin(time) + 1e-7 * np.cos(time)]
    y = x @ [0.5, 1.0, -1.0] + rng.normal(size=len(time))
    fit = fit_first_level(y, x, solver_requested="ar1")

    x_fit, y_fit = prais_winsten(x, y, float(fit["ar1_rho"]), True)
    reference = sm.OLS(y_fit, x_fit).fit()
    np.testing.assert_allclose(fit["covariance"], reference.cov_params(), rtol=1e-7)
