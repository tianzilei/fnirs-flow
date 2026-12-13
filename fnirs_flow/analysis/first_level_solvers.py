from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import numpy as np
from scipy import stats

from fnirs_flow.analysis.numerics import finite_pinv


def _matrix_vector(matrix: np.ndarray, vector: np.ndarray) -> np.ndarray:
    """Multiply finite operands without unsupported-BLAS warning noise.

    NumPy 1.26 on Python 3.13 can emit spurious ``matmul`` floating-point
    warnings for finite operands. ``einsum`` performs the same contraction
    while explicit finite checks preserve fail-closed numerical behavior.
    """
    if not np.isfinite(matrix).all() or not np.isfinite(vector).all():
        raise ValueError("matrix-vector operands must be finite")
    result = np.einsum("ij,j->i", matrix, vector, optimize=True)
    if not np.isfinite(result).all():
        raise ValueError("matrix-vector result must be finite")
    return cast(np.ndarray, result)


@dataclass(frozen=True)
class SolverConfig:
    rank_rcond: float | None = None
    rho_bound: float = 0.99
    ar_max_iterations: int = 50
    ar_tolerance: float = 1e-8
    prais_winsten_first_row: bool = True
    huber_c: float = 1.345
    irls_max_iterations: int = 50
    irls_beta_tolerance: float = 1e-10
    irls_weight_tolerance: float = 1e-8
    minimum_effective_weight: float = 1e-8
    robust_covariance: str = "HC0_sandwich"
    covariance_symmetry_atol: float = 1e-12
    covariance_symmetry_rtol: float = 1e-8
    covariance_psd_tolerance: float = 1e-10


def least_squares(
    x: np.ndarray, y: np.ndarray, *, weights: np.ndarray | None = None, rcond: float | None = None
) -> np.ndarray:
    """Solve OLS or WLS for one response vector or multiple response columns."""
    if weights is not None:
        root_weights = np.sqrt(weights)
        x = x * root_weights[:, None]
        y = y * (root_weights if y.ndim == 1 else root_weights[:, None])
    return cast(np.ndarray, np.linalg.lstsq(x, y, rcond=rcond)[0])


def _weighted_fit(y: np.ndarray, x: np.ndarray, weights: np.ndarray, rcond: float | None):
    beta = least_squares(x, y, weights=weights, rcond=rcond)
    return beta, y - _matrix_vector(x, beta)


def prais_winsten(
    x: np.ndarray, y: np.ndarray, rho: float, keep_first: bool, *, variance_floor: float = 0.0
) -> tuple[np.ndarray, np.ndarray]:
    """Apply fixed AR(1) whitening to the design and response columns."""
    xt, yt = x[1:] - rho * x[:-1], y[1:] - rho * y[:-1]
    if keep_first:
        scale = np.sqrt(max(1.0 - rho * rho, variance_floor))
        xt = np.concatenate(((scale * x[0])[None, ...], xt))
        yt = np.concatenate(((scale * y[0])[None, ...], yt))
    return xt, yt


def _estimate_rho(residuals: np.ndarray, bound: float) -> float:
    denominator = float(np.einsum("i,i->", residuals[:-1], residuals[:-1], optimize=True))
    if denominator <= 0 or not np.isfinite(denominator):
        return 0.0
    numerator = float(np.einsum("i,i->", residuals[1:], residuals[:-1], optimize=True))
    rho = numerator / denominator
    if not np.isfinite(rho):
        raise ValueError("AR_RHO_NONFINITE")
    return float(np.clip(rho, -bound, bound))


def mad_scale(residuals: np.ndarray) -> float:
    return 1.4826 * float(np.median(np.abs(residuals - np.median(residuals))))


def huber_weights(standardized: np.ndarray, threshold: float) -> np.ndarray:
    weights = np.ones_like(standardized)
    mask = standardized > threshold
    weights[mask] = threshold / standardized[mask]
    return weights


def _huber_weights(residuals: np.ndarray, c: float) -> tuple[np.ndarray, float]:
    scale = mad_scale(residuals)
    if not np.isfinite(scale) or scale <= np.finfo(float).eps:
        scale = float(np.sqrt(np.mean(residuals**2)))
    if not np.isfinite(scale) or scale <= np.finfo(float).eps:
        return np.ones(len(residuals)), max(scale, float(np.finfo(float).eps))
    return huber_weights(np.abs(residuals) / scale, c), scale


def sandwich_covariance(
    bread: np.ndarray, scores_left: np.ndarray, scores_right: np.ndarray, *, optimize: bool
) -> np.ndarray:
    """Combine the inverse Gram matrix with a score cross-product."""
    meat = np.einsum("ni,nj->ij", scores_left, scores_right, optimize=optimize)
    return cast(np.ndarray, np.einsum("ij,jk,kl->il", bread, meat, bread, optimize=optimize))


def _covariance(x, residuals, weights, df, method, rcond):
    sw = np.sqrt(weights)
    xw, ew = x * sw[:, None], residuals * sw
    if method.casefold() in {"hc0_sandwich", "sandwich_hc0"}:
        influence = finite_pinv(xw, rcond=rcond) * ew
    else:
        # The singular values of R equal those of the weighted design. Working
        # from R avoids squaring the condition number in the normal equations.
        _, singular_values, vectors = np.linalg.svd(np.linalg.qr(xw, mode="r"), full_matrices=False)
        cutoff = (rcond if rcond is not None else max(xw.shape) * np.finfo(float).eps) * singular_values[0]
        inverse = np.divide(1.0, singular_values, out=np.zeros_like(singular_values),
                            where=singular_values > cutoff)
        residual_sd = np.linalg.norm(ew) / np.sqrt(df)
        influence = vectors.T * (residual_sd * inverse)
    return np.einsum("ik,jk->ij", influence, influence, optimize=False)


def _check_covariance(covariance: np.ndarray, config: SolverConfig) -> None:
    if not np.isfinite(covariance).all():
        raise ValueError("COVARIANCE_NONFINITE")
    if not np.allclose(
        covariance, covariance.T, atol=config.covariance_symmetry_atol, rtol=config.covariance_symmetry_rtol
    ):
        raise ValueError("COVARIANCE_ASYMMETRIC")
    minimum = float(np.min(np.linalg.eigvalsh((covariance + covariance.T) / 2)))
    scale = max(float(np.max(np.abs(np.diag(covariance)))), 1.0)
    if minimum < -config.covariance_psd_tolerance * scale:
        raise ValueError("COVARIANCE_NOT_PSD")


def fit_first_level(
    y: np.ndarray,
    x: np.ndarray,
    *,
    solver_requested: str = "ols",
    robust: bool = False,
    max_iter: int | None = None,
    huber_c: float | None = None,
    fallback_policy: str = "forbid",
    solver_config: SolverConfig | None = None,
) -> dict[str, object]:
    y, x = np.asarray(y, float), np.asarray(x, float)
    config = solver_config or SolverConfig()
    overrides: dict[str, int | float] = {}
    if max_iter is not None:
        overrides["irls_max_iterations"] = max_iter
    if huber_c is not None:
        overrides["huber_c"] = huber_c
    if overrides:
        config = SolverConfig(**{**config.__dict__, **overrides})
    requested = solver_requested.casefold()
    if robust and requested == "ar1":
        requested = "ar1_irls"
    if requested not in {"ols", "ar1", "ar1_irls"}:
        raise ValueError(f"unsupported solver: {solver_requested}")
    if fallback_policy not in {"forbid", "allow_explicit"}:
        raise ValueError("fallback_policy must be 'forbid' or 'allow_explicit'")
    if y.ndim != 1 or x.ndim != 2 or len(y) != x.shape[0]:
        raise ValueError("y and x dimensions do not match")
    if not np.isfinite(y).all() or not np.isfinite(x).all():
        raise ValueError("NONFINITE_SOLVER_INPUT")
    rank = int(np.linalg.matrix_rank(x, tol=config.rank_rcond))
    if rank < x.shape[1]:
        raise ValueError("design matrix is rank deficient")

    if len(y) <= rank:
        raise ValueError("INSUFFICIENT_RESIDUAL_DF")
    beta, initial_residuals = _weighted_fit(y, x, np.ones(len(y)), config.rank_rcond)
    rho, ar_iterations, ar_converged, fit_x, fit_y = 0.0, 0, True, x, y
    # A perfect fit leaves only round-off in the residuals. Its lag-one
    # correlation and residual variance are not estimable from the data.
    response_scale = float(np.max(np.abs(y)))
    residual_floor = 32 * np.finfo(float).eps * response_scale
    ar_requested = requested.startswith("ar1")
    perfect_ar_fit = ar_requested and float(np.max(np.abs(initial_residuals))) <= residual_floor
    if ar_requested and not perfect_ar_fit:
        ar_converged, previous_beta = False, beta
        for ar_iterations in range(1, config.ar_max_iterations + 1):
            new_rho = _estimate_rho(y - _matrix_vector(x, previous_beta), config.rho_bound)
            fit_x, fit_y = prais_winsten(x, y, new_rho, config.prais_winsten_first_row)
            beta, _ = _weighted_fit(fit_y, fit_x, np.ones(len(fit_y)), config.rank_rcond)
            if (
                abs(new_rho - rho) <= config.ar_tolerance
                and np.max(np.abs(_matrix_vector(x, beta - previous_beta))) <= config.ar_tolerance * response_scale
            ):
                rho, ar_converged = new_rho, True
                break
            rho, previous_beta = new_rho, beta
        if not ar_converged:
            raise ValueError("AR_NOT_CONVERGED")

    weights = np.ones(len(fit_y))
    run_irls = requested == "ar1_irls" and not perfect_ar_fit
    irls_iterations, irls_converged, robust_scale = 0, not run_irls, None
    if run_irls:
        irls_converged = False
        for irls_iterations in range(1, config.irls_max_iterations + 1):
            new_weights, robust_scale = _huber_weights(
                fit_y - _matrix_vector(fit_x, beta), config.huber_c
            )
            if float(np.sum(new_weights >= config.minimum_effective_weight)) <= rank:
                raise ValueError("INSUFFICIENT_EFFECTIVE_WEIGHT")
            beta_new, _ = _weighted_fit(fit_y, fit_x, new_weights, config.rank_rcond)
            beta_delta = float(np.max(np.abs(beta_new - beta)))
            weight_delta = float(np.max(np.abs(new_weights - weights)))
            beta, weights = beta_new, new_weights
            if beta_delta <= config.irls_beta_tolerance and weight_delta <= config.irls_weight_tolerance:
                irls_converged = True
                break
        if not irls_converged:
            raise ValueError("IRLS_NOT_CONVERGED")

    residuals = y - _matrix_vector(x, beta)
    fit_residuals = np.zeros_like(fit_y) if perfect_ar_fit else fit_y - _matrix_vector(fit_x, beta)
    fit_rank = int(np.linalg.matrix_rank(fit_x * np.sqrt(weights)[:, None], tol=config.rank_rcond))
    df = int(np.sum(weights >= config.minimum_effective_weight)) - fit_rank
    if df <= 0:
        raise ValueError("INSUFFICIENT_RESIDUAL_DF")
    robust_method = config.robust_covariance if requested == "ar1_irls" else "model_based"
    covariance = _covariance(fit_x, fit_residuals, weights, df, robust_method, config.rank_rcond)
    _check_covariance(covariance, config)
    covariance_method = (
        "HC0_sandwich_whitened"
        if requested == "ar1_irls"
        else ("model_based_prais_winsten" if requested == "ar1" else "model_based_ols")
    )
    se = np.sqrt(np.maximum(np.diag(covariance), 0.0))
    statistic = np.divide(beta, se, out=np.full_like(beta, np.nan), where=se > 0)
    return {
        "beta": beta,
        "covariance": covariance,
        "standard_error": se,
        "statistic": statistic,
        "p_value": 2 * stats.t.sf(np.abs(statistic), df),
        "df": df,
        "solver_requested": requested,
        "solver_effective": requested,
        "solver_version": "processed_hb_solver_v2",
        "ar1_rho": rho,
        "ar1_rho_estimable": ar_requested and not perfect_ar_fit,
        "ar_iterations": ar_iterations,
        "ar_converged": ar_converged,
        "irls_iterations": irls_iterations,
        "irls_converged": irls_converged,
        "robust_scale": robust_scale,
        "weights": weights,
        "residuals": residuals,
        "whitened_residuals": fit_residuals,
        "covariance_method": covariance_method,
        "calculation_status": "success" if np.isfinite(statistic).all() else "not_estimable",
        "reason_code": "" if np.isfinite(statistic).all() else "COVARIANCE_ZERO_STANDARD_ERROR",
    }
