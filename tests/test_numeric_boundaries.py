"""Failure paths and scale invariants for numerical inference."""

import numpy as np
import pytest

from fnirs_flow.analysis.contrasts import contrast_covariance, estimate_contrast
from fnirs_flow.analysis.first_level_solvers import (
    SolverConfig,
    _check_covariance,
    _covariance_factor,
    _estimate_rho,
    _huber_weights,
    _matrix_vector,
    fit_first_level,
    least_squares,
    prais_winsten,
    sandwich_covariance,
)
from fnirs_flow.analysis.group_identity import checked_groups
from fnirs_flow.analysis.hrf import canonical_hrf, stimulus_mass
from fnirs_flow.analysis.numerics import (
    design_rank_and_condition,
    finite_matmul,
    finite_pinv,
    lag_one_correlation,
)


def test_empty_design_has_zero_rank_and_empty_inverse():
    empty = np.empty((0, 2))
    assert design_rank_and_condition(empty) == (0, np.inf)
    assert finite_pinv(empty).shape == (2, 0)
    assert design_rank_and_condition(np.eye(3)) == (3, 1)
    assert lag_one_correlation(np.arange(5.0)) == pytest.approx(1)
    with pytest.raises(ValueError, match="finite matrix"):
        design_rank_and_condition(np.array([[np.nan]]))
    with pytest.raises(ValueError, match="finite matrix"):
        finite_pinv(np.array([[np.inf]]))
    with pytest.raises(ValueError, match="rcond"):
        finite_pinv(np.eye(1), rcond=1)
    with pytest.raises(ValueError, match="result must be finite"):
        finite_pinv(np.array([[1e-310]]))


def test_finite_products_match_rectangular_dot_products():
    matrix = np.arange(6.).reshape(2, 3)
    for left in (matrix, matrix[0]):
        for right in (matrix.T, matrix[1]):
            np.testing.assert_array_equal(finite_matmul(left, right), np.dot(left, right))


def test_corrupt_backend_factors_are_rejected_even_without_a_floating_point_flag(monkeypatch):
    def broken_svd(values, full_matrices):
        return np.array([[np.nan]]), np.ones(1), np.eye(1)

    monkeypatch.setattr(np.linalg, "svd", broken_svd)
    with pytest.raises(ValueError, match="result must be finite"):
        finite_pinv(np.eye(1))


def test_unflagged_nonfinite_coefficient_is_rejected(monkeypatch):
    original = np.ldexp

    def nonfinite_result(values, shift):
        result = original(values, shift)
        if isinstance(values, np.ndarray) and values.ndim == 1:
            result[0] = np.inf
        return result

    monkeypatch.setattr(np, "ldexp", nonfinite_result)
    with pytest.raises(ValueError, match="NONFINITE_SOLVER_RESULT"):
        fit_first_level(np.arange(5.0), np.ones((5, 1)))


@pytest.mark.parametrize("operation", [finite_matmul, _matrix_vector])
def test_nonfinite_products_are_not_returned(operation):
    with pytest.raises(ValueError, match="dimensions"):
        operation(np.ones((3, 1)), np.ones(3))
    with pytest.raises(ValueError, match="finite"):
        operation(np.array([[np.nan]]), np.ones(1))
    with pytest.raises(ValueError, match="result must be finite"):
        operation(np.array([[1e308]]), np.array([10.0]))
    with pytest.raises(ValueError):
        operation(np.ones((3, 2, 1)), np.ones(1))


def test_weighting_cannot_create_extra_observations():
    x = np.ones((3, 1))
    for y in [np.array([7.0]), np.ones((1, 2)), np.ones((3, 1, 1))]:
        with pytest.raises(ValueError, match="dimensions"):
            least_squares(x, y, weights=np.ones(3))
    for w in [np.array([-1, 2, 1]), np.ones(2), np.array([1, np.inf, 2])]:
        with pytest.raises(ValueError, match="weights"):
            least_squares(x, np.ones(3), weights=w)
    with pytest.raises(ValueError, match="NONFINITE_SOLVER_INPUT"):
        least_squares(x, np.array([1, np.nan, 2]))
    with pytest.raises(ValueError, match="NONFINITE_WEIGHTED_INPUT"):
        least_squares(x, np.full(3, 1e308), weights=np.full(3, 4.0))
    with pytest.raises(ValueError, match="rcond"):
        least_squares(x, np.ones(3), rcond=-1)
    y = np.array([[1, 6], [2, 4], [3, 2]])
    np.testing.assert_allclose(least_squares(x, y), [[2, 4]])
    np.testing.assert_allclose(least_squares(x, y, weights=np.arange(3)), [[8/3, 8/3]])


def test_rescaling_does_not_overflow_an_estimable_coefficient():
    x = np.full((4, 1), 1e308)
    y = np.full(4, 1.7e308)
    result = fit_first_level(y, x)
    assert result["beta"][0] == pytest.approx(1.7)
    assert result["calculation_status"] == "not_estimable"
    with pytest.raises(ValueError, match="NONFINITE_SOLVER_RESULT"):
        fit_first_level(y, np.full((4, 1), 1e-10))


@pytest.mark.parametrize("kwargs, reason", [
    ({"solver_requested": "typo"}, "unsupported solver"),
    ({"fallback_policy": "silent"}, "fallback_policy"),
    ({"solver_requested": "ar1_irls", "solver_config": SolverConfig(robust_covariance="other")}, "HC0"),
    ({"max_iter": 0}, "irls_max_iterations"),
    ({"huber_c": -1}, "huber_c"),
])
def test_solver_option_errors(kwargs, reason):
    with pytest.raises(ValueError, match=reason):
        fit_first_level(np.arange(4.0), np.ones((4, 1)), **kwargs)


def test_whitening_and_weighting_must_leave_residual_degrees_of_freedom():
    x = np.ones((4, 1))
    with pytest.raises(ValueError, match="dimensions"):
        fit_first_level(np.arange(3.0), x)
    with pytest.raises(ValueError, match="NONFINITE_SOLVER_INPUT"):
        fit_first_level(np.full(4, np.nan), x)
    with pytest.raises(ValueError, match="INSUFFICIENT_RESIDUAL_DF"):
        fit_first_level(np.arange(4.0), np.eye(4))
    with pytest.raises(ValueError, match="INSUFFICIENT_RESIDUAL_DF"):
        fit_first_level(np.array([1., 2.]), x[:2], solver_requested="ar1",
                        solver_config=SolverConfig(prais_winsten_first_row=False, rho_bound=0))
    with pytest.raises(ValueError, match="INSUFFICIENT_EFFECTIVE_WEIGHT"):
        fit_first_level(np.array([1., -1., 1., -1.]), x, solver_requested="ar1",
                        robust=True, huber_c=1e-6,
                        solver_config=SolverConfig(rho_bound=0, minimum_effective_weight=1))
    xt, yt = prais_winsten(x, np.arange(4.0), 0.5, False)
    np.testing.assert_allclose(xt, 0.5)
    np.testing.assert_allclose(yt, [1, 1.5, 2])


def test_degenerate_residual_and_covariance_guards():
    assert _estimate_rho(np.zeros(4), 0.9) == 0
    with pytest.raises(ValueError, match="AR_RHO_NONFINITE"):
        _estimate_rho(np.array([1e-160, 1e200]), 0.9)
    weights, scale = _huber_weights(np.zeros(4), 1)
    np.testing.assert_array_equal(weights, np.ones(4))
    assert scale > 0
    assert _huber_weights(np.array([0., 0., 0., 2.]), 1)[1] == 1
    with pytest.raises(ValueError, match="rank deficient"):
        _covariance_factor(np.ones((3, 2)), np.ones(3), np.ones(3), 1, "model_based", None)
    with pytest.raises(ValueError, match="COVARIANCE_NONFINITE"):
        _check_covariance(np.array([[np.nan]]), SolverConfig())
    bread = np.diag([1., 2.])
    scores = np.arange(6.).reshape(3, 2)
    np.testing.assert_allclose(sandwich_covariance(bread, scores, scores, optimize=False),
                               [[20, 52], [52, 140]])


@pytest.mark.parametrize("change, weights, reason", [
    ({"beta": [1]}, [1], "dimensions"),
    ({"beta": [1, np.inf]}, [1, 0], "NONFINITE_INPUT"),
    ({"df": np.nan}, [1, 0], "INVALID_DF"),
    ({"df": True}, [1, 0], "INVALID_DF"),
    ({"df": 1.2}, [1, 0], "INVALID_DF"),
    ({"df": 0}, [1, 0], "INVALID_DF"),
    ({}, [1], "do not match"),
    ({}, [0, 0], "all zero"),
    ({}, [np.nan, 1], "non-finite"),
    ({"beta": [1e308, 1e308]}, [1, 1], "ESTIMATE_NONFINITE"),
    ({"covariance_factor": np.eye(1)}, [1, 0], "INVALID_COVARIANCE_FACTOR"),
    ({"covariance": [[1, 1], [0, 1]]}, np.eye(2), "ASYMMETRIC"),
    ({"covariance": [[-1, 0], [0, 1]]}, [1, 0], "NOT_PSD"),
    ({"covariance": np.diag([0, 1])}, np.eye(2), "SINGULAR"),
    ({"covariance_factor": np.ones((2, 2))}, np.eye(2), "SINGULAR"),
    ({"covariance": np.ones((2, 2))}, np.eye(2), "SINGULAR"),
    ({"covariance_factor": np.eye(2) * 1e200}, [1, 0], "COVARIANCE_NONFINITE"),
    ({"beta": [1e308, 0], "covariance": np.diag([1e-10, 1])}, [1, 0], "STATISTIC_NONFINITE"),
    ({"beta": [1e200, 0]}, np.eye(2), "STATISTIC_NONFINITE"),
])
def test_invalid_inference_does_not_return_p_values(change, weights, reason):
    fit = {"df": 12, "beta": [1., -1.], "covariance": np.eye(2), **change}
    with pytest.raises(ValueError, match=reason):
        estimate_contrast(fit, np.asarray(weights))


def test_large_finite_covariance_and_joint_statistic():
    fit = {"df": 8, "beta": [1e154, 1e154], "covariance": np.eye(2)}
    assert estimate_contrast(fit, np.eye(2))["statistic"] == pytest.approx(1e308)
    fit["covariance"] = np.array([[1e308, 0.5], [0.5 + 1e-12, 1e308]])
    assert estimate_contrast(fit, np.eye(2))["statistic"] == pytest.approx(1)
    with pytest.raises(ValueError, match="dimensions"):
        contrast_covariance(np.eye(2), np.eye(2), np.eye(3))


def test_hrf_sampling_and_impulses_outside_recording():
    for f, duration in [(0, 10), (10, 0), (np.nan, 1), (1, np.inf)]:
        with pytest.raises(ValueError, match="finite and positive"):
            canonical_hrf(f, "spm", duration)
    with pytest.raises(ValueError, match="Unsupported"):
        canonical_hrf(10, "unknown")
    for model in ("spm", "glover"):
        assert canonical_hrf(10, model).max() == pytest.approx(1)
    t = np.arange(4, dtype=float)
    for onset in (-1, 4):
        np.testing.assert_array_equal(stimulus_mass(t, onset, 0, 1), np.zeros(4))
    with pytest.raises(ValueError, match="INVALID_EVENT_TIMING"):
        stimulus_mass(t[::-1], 0, 1, 1)


@pytest.mark.parametrize("ids", [[[1], [2]], [1, np.inf], ["a ", "a"], ["", "b"], [1, "1"]])
def test_invalid_group_identifiers_do_not_merge_observations(ids):
    with pytest.raises(ValueError):
        checked_groups(ids, 2)


def test_valid_subject_identifiers_retain_their_order():
    np.testing.assert_array_equal(checked_groups(["a", "b"], 2), ["a", "b"])
    np.testing.assert_array_equal(checked_groups([7, 2], 2), [7, 2])
