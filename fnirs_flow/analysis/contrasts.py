from __future__ import annotations

from fractions import Fraction

import numpy as np
from scipy import stats


def weighted_estimates(weights: np.ndarray, values: np.ndarray) -> np.ndarray:
    """Return weights @ values.T with one rounding per weighted sum."""
    if weights.ndim != 2 or values.ndim != 2 or weights.shape[1] != values.shape[1]:
        raise ValueError("contrast estimate dimensions do not match")
    try:
        return np.asarray([
            [float(sum(Fraction(float(row[j])) * Fraction(float(value[j])) for j in np.flatnonzero(row)))
             for value in values] for row in weights
        ])
    except OverflowError as exc:
        raise ValueError("CONTRAST_ESTIMATE_NONFINITE") from exc


def contrast_covariance(
    covariance: np.ndarray, left: np.ndarray, right: np.ndarray, *, optimize: bool = False
) -> np.ndarray:
    """Project parameter covariance into two sets of row-wise contrasts."""
    if (left.ndim != 2 or right.ndim != 2 or covariance.ndim < 2
            or covariance.shape[-2:] != (left.shape[1], right.shape[1])):
        raise ValueError("contrast covariance dimensions do not match")
    # Recompute cancellation-prone entries from the original, unrounded products.
    # Summing a projected covariance in two stages can erase a small positive variance.
    with np.errstate(over="ignore", invalid="ignore"):
        result = np.einsum("ij,...jk,lk->...il", left, covariance, right, optimize=optimize)
        absolute = np.einsum("ij,...jk,lk->...il", abs(left), abs(covariance), abs(right), optimize=optimize)
    fragile = (~np.isfinite(result) | ~np.isfinite(absolute)
               | (np.abs(result) <= 1e-6 * absolute) | (np.abs(result) < np.finfo(float).tiny))
    for index in zip(*np.nonzero(fragile), strict=True):
        lhs, rhs, block = left[index[-2]], right[index[-1]], covariance[index[:-2]]
        try:
            result[index] = float(sum(
                Fraction(float(lhs[j])) * Fraction(float(block[j, k])) * Fraction(float(rhs[k]))
                for j in np.flatnonzero(lhs) for k in np.flatnonzero(rhs)
            ))
        except OverflowError as exc:
            raise ValueError("CONTRAST_COVARIANCE_NONFINITE") from exc
    return np.asarray(result)


def estimate_contrast(
    fit: dict[str, object], weights: np.ndarray, *, contrast_id: str = "contrast"
) -> dict[str, object]:
    c = np.asarray(weights, float)
    beta, cov = np.asarray(fit["beta"], float), np.asarray(fit["covariance"], float)
    if beta.ndim != 1 or cov.shape != (beta.size, beta.size):
        raise ValueError("contrast covariance dimensions do not match")
    if not np.isfinite(beta).all() or not np.isfinite(cov).all():
        raise ValueError("CONTRAST_NONFINITE_INPUT")
    raw_df = fit["df"]
    if (isinstance(raw_df, bool) or not isinstance(raw_df, (int, float, np.integer, np.floating))
            or not np.isfinite(raw_df) or raw_df <= 0 or int(raw_df) != raw_df):
        raise ValueError("CONTRAST_INVALID_DF")
    df = int(raw_df)
    if c.ndim == 1:
        c = c[None, :]
    if c.ndim != 2 or c.shape[1] != len(beta) or c.shape[0] < 1:
        raise ValueError("contrast weights do not match design")
    if not np.isfinite(c).all() or not c.any(axis=1).all():
        raise ValueError("contrast is non-finite or all zero")
    # Frozen contrasts are typically sparse. Accumulate their binary64
    # products exactly so cancellation or an overflowing intermediate
    # product cannot turn a finite effect into zero or infinity.
    estimate = weighted_estimates(c, beta[None, :])[:, 0]
    influence = None
    if "covariance_factor" in fit:
        factor = np.asarray(fit["covariance_factor"], float)
        if factor.shape != cov.shape or not np.isfinite(factor).all():
            raise ValueError("CONTRAST_INVALID_COVARIANCE_FACTOR")
        influence = weighted_estimates(c, factor.T)
        projected = np.einsum("ik,jk->ij", influence, influence, optimize=False)
    else:
        projected = contrast_covariance(cov, c, c, optimize=True)
    if not np.isfinite(projected).all():
        raise ValueError("CONTRAST_COVARIANCE_NONFINITE")
    if influence is None and not np.array_equal(projected, projected.T):
        if not np.allclose(projected, projected.T, rtol=1e-8, atol=0):
            raise ValueError("CONTRAST_COVARIANCE_ASYMMETRIC")
        # Avoid doubling a large finite variance or halving a subnormal one.
        upper = np.triu_indices(len(projected), 1)
        a, b = projected[upper], projected.T[upper]
        projected[upper] = projected.T[upper] = a + (b - a) * 0.5
    if c.shape[0] == 1:
        variance = float(projected[0, 0])
        if variance < 0:
            raise ValueError("CONTRAST_COVARIANCE_NOT_PSD")
        se = float(np.sqrt(variance))
        if not np.isfinite(se) or se <= 0:
            raise ValueError("CONTRAST_NOT_ESTIMABLE: non-positive standard error")
        statistic = float(estimate[0]) / se
        if not np.isfinite(statistic):
            raise ValueError("CONTRAST_STATISTIC_NONFINITE")
        p_value = float(2 * stats.t.sf(abs(statistic), df))
        return {
            "contrast_id": contrast_id,
            "contrast_dimension": 1,
            "estimate": float(estimate[0]),
            "standard_error": se,
            "statistic": statistic,
            "statistic_type": "t",
            "df": df,
            "df_numerator": 1,
            "df_denominator": df,
            "p_value": p_value,
            "covariance": variance,
            "covariance_matrix": projected.tolist(),
            "weights": c[0].tolist(),
        }
    dimension = c.shape[0]
    if np.any(np.diag(projected) <= 0):
        raise ValueError("CONTRAST_COVARIANCE_SINGULAR")
    # Normalize each component so a change of units cannot change the
    # rank of the joint test. A negative Wald F is never meaningful.
    scales = np.sqrt(np.diag(projected))
    if influence is not None:
        # Squaring the condition number can erase a valid joint direction.
        whitened, _, rank, _ = np.linalg.lstsq(influence / scales[:, None], estimate / scales, rcond=None)
        if rank != dimension:
            raise ValueError("CONTRAST_COVARIANCE_SINGULAR")
    else:
        correlation = projected / scales[:, None] / scales
        if np.linalg.matrix_rank(correlation) != dimension:
            raise ValueError("CONTRAST_COVARIANCE_SINGULAR")
        try:
            root = np.linalg.cholesky(correlation)
        except np.linalg.LinAlgError as exc:
            raise ValueError("CONTRAST_COVARIANCE_NOT_PSD") from exc
        whitened = np.linalg.solve(root, estimate / scales)
    scaled = whitened / np.sqrt(dimension)
    statistic = float(np.einsum("i,i->", scaled, scaled, optimize=False))
    if not np.isfinite(statistic):
        raise ValueError("CONTRAST_STATISTIC_NONFINITE")
    return {
        "contrast_id": contrast_id,
        "contrast_dimension": dimension,
        "estimate": None,
        "estimate_vector": estimate.tolist(),
        "standard_error": None,
        "statistic": statistic,
        "statistic_type": "F",
        "df": df,
        "df_numerator": dimension,
        "df_denominator": df,
        "p_value": float(stats.f.sf(statistic, dimension, df)),
        "covariance": None,
        "covariance_matrix": projected.tolist(),
        "weights": c.tolist(),
    }
