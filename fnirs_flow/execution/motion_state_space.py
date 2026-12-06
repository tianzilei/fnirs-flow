"""Linear Gaussian filtering of independent fNIRS channels."""

from __future__ import annotations

import numpy as np


def filter_random_walk(
    observations: np.ndarray,
    *,
    process_noise: float,
    measurement_noise: float,
    initial_mean: float,
    initial_variance: float,
) -> np.ndarray:
    """Filter x[t] = x[t-1] + w[t] and y[t] = x[t] + v[t], with a prior at t=0."""
    if observations.ndim != 2 or not observations.size or not np.isfinite(observations).all():
        raise ValueError("Kalman filtering requires finite channels by samples.")
    if not np.isfinite([process_noise, measurement_noise, initial_mean, initial_variance]).all() or (
        process_noise < 0 or measurement_noise <= 0 or initial_variance <= 0
    ):
        raise ValueError("Kalman noise variances require Q ≥ 0, R > 0 and a positive prior variance.")
    filtered = np.empty_like(observations, dtype=float)
    mean = np.full(observations.shape[0], initial_mean, dtype=float)
    variance = initial_variance
    for index, observation in enumerate(observations.T):
        if index:
            variance += process_noise
        gain = variance / (variance + measurement_noise)
        mean += gain * (observation - mean)
        variance = (1 - gain) ** 2 * variance + gain**2 * measurement_noise
        filtered[:, index] = mean
    return filtered
