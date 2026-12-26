"""Finite linear-algebra helpers with explicit numerical contracts."""

from __future__ import annotations

from statistics import mean
from typing import cast

import numpy as np


def finite_mean(values: np.ndarray) -> float:
    """Mean of nonempty finite observations, retaining residuals after cancellation."""
    # statistics.mean accumulates the exact binary ratios and rounds only
    # after division. Rounding the sum first changes even mean([0.1] * 3).
    return mean(map(float, values))


def root_mean_square(values: np.ndarray) -> float:
    """Scale before squaring so the result retains the original units."""
    data = np.asarray(values, dtype=float)
    if not data.size or not np.isfinite(data).all():
        raise ValueError("RMS requires finite, nonempty observations")
    peak = float(np.max(np.abs(data)))
    if not peak:
        return 0.0
    return peak * float(np.sqrt(np.mean((data / peak) ** 2)))


def _svd_scale(matrix: np.ndarray) -> tuple[np.ndarray, int]:
    # A finite matrix can have an unrepresentably large leading singular
    # value. A common power of two preserves the relative rank threshold.
    exponent = int(np.frexp(np.max(np.abs(matrix), initial=0.0))[1])
    return np.ldexp(matrix, -exponent), exponent


def design_rank_and_condition(matrix: np.ndarray) -> tuple[int, float]:
    """Measure design rank and the 2-norm condition number."""
    if matrix.ndim != 2 or not np.isfinite(matrix).all():
        raise ValueError("design must be a finite matrix")
    if not matrix.size:
        return 0, float("inf")
    matrix, _ = _svd_scale(matrix)
    rank = int(np.linalg.matrix_rank(matrix))
    condition = float(np.linalg.cond(matrix))
    return rank, condition


def lag_one_correlation(values: np.ndarray) -> float | None:
    """Return the lag-one Pearson correlation when both lags vary."""
    data = np.asarray(values, dtype=float)
    if data.ndim != 1 or not np.isfinite(data).all():
        raise ValueError("lag-one correlation requires a finite vector")
    if len(data) < 3:
        return None
    # Scale each lag separately before subtracting the baseline. Their
    # largest observations need not be shared (e.g. a terminal outlier).
    lags = np.stack((data[:-1], data[1:]))
    if np.any(np.all(lags == lags[:, :1], axis=1)):
        return None
    scaled = np.ldexp(lags, -np.frexp(np.max(np.abs(lags), axis=1, keepdims=True))[1])
    scaled -= scaled[:, :1]
    return float(np.corrcoef(scaled)[0, 1])


def finite_matmul(left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """Multiply finite one- or two-dimensional operands without ``matmul``."""
    first = np.asarray(left, dtype=float)
    second = np.asarray(right, dtype=float)
    if not np.isfinite(first).all() or not np.isfinite(second).all():
        raise ValueError("matrix product operands must be finite")
    signatures = {
        (1, 1): "i,i->",
        (1, 2): "i,ij->j",
        (2, 1): "ij,j->i",
        (2, 2): "ij,jk->ik",
    }
    signature = signatures.get((first.ndim, second.ndim))
    if signature is None:
        raise ValueError("matrix product operands must be one- or two-dimensional")
    # einsum would broadcast a singleton contraction axis instead of failing.
    if first.shape[-1] != second.shape[0]:
        raise ValueError("matrix product dimensions do not match")
    result = np.asarray(np.einsum(signature, first, second, optimize=False))
    if not np.isfinite(result).all():
        raise ValueError("matrix product result must be finite")
    return cast(np.ndarray, result)


def finite_pinv(matrix: np.ndarray, *, rcond: float | None = None) -> np.ndarray:
    """Return an SVD pseudoinverse while rejecting non-finite inputs/results.

    The reconstruction uses an explicit contraction because unsupported
    NumPy/SciPy combinations can emit false ``matmul`` warnings for finite SVD
    factors. Supported environments produce the same Moore-Penrose inverse.
    """
    values = np.asarray(matrix, dtype=float)
    if values.ndim != 2 or not np.isfinite(values).all():
        raise ValueError("pseudoinverse input must be a finite matrix")
    if rcond is not None and not 0 <= rcond < 1:
        raise ValueError("rcond must be in [0, 1)")
    normalized, exponent = _svd_scale(values)
    u, singular_values, vh = np.linalg.svd(normalized, full_matrices=False)
    if singular_values.size == 0:
        return np.zeros((values.shape[1], values.shape[0]), dtype=float)
    relative_cutoff = rcond if rcond is not None else max(values.shape) * np.finfo(float).eps
    cutoff = float(relative_cutoff) * float(singular_values[0])
    try:
        with np.errstate(over="raise"):
            inverse = np.divide(
                1.0,
                singular_values,
                out=np.zeros_like(singular_values),
                where=singular_values > cutoff,
            )
            normalized_inverse = np.einsum("ik,k,kj->ij", vh.T, inverse, u.T, optimize=False)
            result = np.ldexp(normalized_inverse, -exponent)
    except FloatingPointError as exc:
        raise ValueError("pseudoinverse result must be finite") from exc
    if not np.isfinite(result).all():
        raise ValueError("pseudoinverse result must be finite")
    return cast(np.ndarray, result)
