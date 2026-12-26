"""Validated reference operations for scientific MethodAtoms."""

from __future__ import annotations

from typing import Any

import numpy as np
from statsmodels.stats.multitest import multipletests

from fnirs_flow.analysis.group_identity import checked_groups


def common_scale(*samples: np.ndarray) -> float:
    """Choose a finite power of two to preserve units across comparison groups."""
    maximum = max(float(np.max(np.abs(sample))) for sample in samples)
    return float(np.ldexp(1., int(np.frexp(maximum)[1]) - 1)) if maximum else 1.


def adjusted_p_values(
    values: Any, *, method: str, alpha: float = 0.05, nan_policy: str = "raise",
) -> dict[str, Any]:
    p = np.asarray(values, dtype=float)
    if p.ndim != 1 or not p.size or nan_policy not in {"raise", "omit"}:
        raise ValueError("Provide a nonempty p-value vector and a nan_policy of raise or omit.")
    if not np.isfinite(alpha) or not 0 < alpha < 1:
        raise ValueError("alpha must be between zero and one.")
    missing = np.isnan(p)
    valid = p[~missing]
    if not valid.size or not np.isfinite(valid).all() or (valid < 0).any() or (valid > 1).any():
        raise ValueError("The test family must contain finite p-values between zero and one.")
    if missing.any() and nan_policy == "raise":
        raise ValueError("The test family contains NaN p-values; use nan_policy='omit' to exclude them explicitly.")
    rejected, adjusted, _, _ = multipletests(valid, alpha=alpha, method=method)
    keep = np.flatnonzero(~missing)
    result: dict[str, Any] = {
        "p_values": [None if flag else float(value) for flag, value in zip(missing, p, strict=True)],
        "adjusted_p_values": [None] * len(p),
        "reject": [None] * len(p),
        "method": method, "alpha": float(alpha), "n_tests": int(valid.size),
        "excluded_indices": np.flatnonzero(missing).tolist(),
    }
    for index, q, reject in zip(keep, adjusted, rejected, strict=True):
        result["adjusted_p_values"][index] = float(q)
        result["reject"][index] = bool(reject)
    return result


def finite_vector(values: Any, *, name: str, minimum: int = 2) -> np.ndarray:
    data = np.asarray(values, dtype=float)
    if data.ndim != 1 or data.size < minimum or not np.isfinite(data).all():
        raise ValueError(f"{name} requires at least {minimum} finite observations in a vector.")
    return data


def random_seed(value: Any) -> int:
    """Use the same seed domain as the Flow and the supported ML backends."""
    seed = positive_count(value, name="random_state", minimum=0)
    if seed >= 2**32:
        raise ValueError("random_state must be an integer between 0 and 2**32-1.")
    return seed


def positive_float32_parameter(value: Any, *, name: str) -> float:
    """Prevent a positive optimizer parameter from vanishing or overflowing on tensor conversion."""
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        raise ValueError(f"{name} must be a finite positive number.")
    try:
        with np.errstate(over="ignore", under="ignore"):
            scalar = np.float32(value)
    except OverflowError as exc:
        raise ValueError(f"{name} exceeds the float32 range.") from exc
    if not np.isfinite(scalar) or scalar <= 0:
        raise ValueError(f"{name} must be finite and positive in float32.")
    return float(value)


def positive_count(value: Any, *, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < minimum:
        raise ValueError(f"{name} must be an integer greater than or equal to {minimum}.")
    return int(value)


def jzs_one_sample_bayes_factor(values: Any, *, prior_scale: float | None, null_mean: float = 0.) -> dict[str, Any]:
    """Integrate the JZS alternative using the half-normal representation of its mixing prior."""
    from scipy.integrate import quad

    x = finite_vector(values, name="JZS one-sample observations")
    if prior_scale is None or not np.isfinite([prior_scale, null_mean]).all() or prior_scale <= 0:
        raise ValueError("Specify a finite null mean and a positive Cauchy effect-size prior scale.")
    if np.all(x == x[0]):
        raise ValueError("The JZS t test requires at least two independent observations and nonzero variance.")
    scale = common_scale(x)
    x = x / scale
    n = len(x)
    t = (float(x.mean()) - float(null_mean) / scale) / (float(x.std(ddof=1)) / n**0.5)
    relative_t = t * t / (n - 1)
    if not np.isfinite(relative_t):
        raise ValueError("The one-sample t statistic is outside the supported numeric range.")
    log_h0 = -.5 * n * np.log1p(relative_t)

    def integrand(z):
        # g = r²/z² gives the inverse-chi-squared Gaussian scale mixture of a Cauchy.
        log_factor = np.logaddexp(0., np.log(n) + 2 * (np.log(prior_scale) - np.log(z)))
        return float(np.sqrt(2 / np.pi) * np.exp(-.5 * (z**2 + log_factor + n * np.log1p(
            relative_t * np.exp(-log_factor),
        ))))

    marginal, error = quad(integrand, 0, np.inf, epsabs=0., epsrel=1e-9)
    if not np.isfinite(marginal) or marginal <= 0 or error > 1e-7 * marginal:
        raise ValueError("JZS marginal likelihood could not be integrated to the requested tolerance.")
    log_bf = float(np.log(marginal) - log_h0)
    bf10 = float(np.exp(log_bf)) if log_bf < np.log(np.finfo(float).max) else None
    return {"bayes_factor": bf10, "log_bf10": log_bf, "direction": "BF10", "t_statistic": float(t),
            "n": n, "prior_scale": prior_scale, "null_mean": null_mean, "method": "jzs_one_sample_t"}


def permutation_mean_difference(
    groups: Any, *, design: str, n_permutations: int, random_state: int,
) -> dict[str, Any]:
    if not isinstance(groups, (list, tuple)) or len(groups) != 2:
        raise ValueError("Permutation testing requires two groups of independent or paired observation summaries.")
    a = finite_vector(groups[0], name="first group")
    b = finite_vector(groups[1], name="second group")
    if design not in {"independent", "paired"}:
        raise ValueError("Specify permutation design as 'independent' or 'paired'.")
    if design == "paired" and a.shape != b.shape:
        raise ValueError("Paired permutation requires equal-length, aligned groups.")
    n = positive_count(n_permutations, name="n_permutations")
    random_state = random_seed(random_state)
    rng = np.random.default_rng(random_state)
    scale = common_scale(a, b)
    a, b = a / scale, b / scale
    extreme = 0
    if design == "paired":
        difference = a - b
        observed = float(np.mean(difference))
        for _ in range(n):
            shuffled = np.mean(difference * rng.choice([-1, 1], size=a.size))
            extreme += abs(shuffled) >= abs(observed) - 1e-14 * abs(observed)
    else:
        combined = np.r_[a, b]
        # A common offset can overwhelm a small but representable group difference.
        combined -= combined.mean()
        observed = float(combined[:a.size].mean() - combined[a.size:].mean())
        for _ in range(n):
            shuffled = rng.permutation(combined)
            effect = abs(np.mean(shuffled[:a.size]) - np.mean(shuffled[a.size:]))
            extreme += int(effect >= abs(observed) - 1e-14 * abs(observed))
    observed *= scale
    if not np.isfinite(observed):
        raise ValueError("Permutation mean difference is outside the supported numeric range.")
    return {
        "statistic": observed, "p_value": (extreme + 1) / (n + 1),
        "n_permutations": n, "n_extreme": int(extreme), "design": design,
        "alternative": "two-sided", "random_state": random_state,
    }


def bootstrap_mean_ci(
    values: Any, *, n_boot: int = 1000, confidence_level: float = 0.95, random_state: int = 0,
) -> dict[str, Any]:
    x = finite_vector(values, name="bootstrap")
    n = positive_count(n_boot, name="n_boot", minimum=2)
    if not np.isfinite(confidence_level) or not 0 < confidence_level < 1:
        raise ValueError("confidence_level must be between zero and one.")
    random_state = random_seed(random_state)
    rng = np.random.default_rng(random_state)
    scale = common_scale(x)
    x = x / scale
    boot = np.fromiter((rng.choice(x, x.size, replace=True).mean() for _ in range(n)), dtype=float, count=n)
    tail = (1 - confidence_level) / 2
    return {
        "estimate": float(x.mean()) * scale, "ci": (np.quantile(boot, [tail, 1 - tail]) * scale).tolist(),
        "n_boot": n, "confidence_level": confidence_level, "random_state": random_state,
        "method": "percentile_bootstrap_mean",
    }


def games_howell(values: Any, groups: Any, *, alpha: float) -> dict[str, Any]:
    """Per-pair mean differences and Tukey-range adjustment with unequal variance."""
    from itertools import combinations

    from scipy.stats import studentized_range

    y = finite_vector(values, name="values")
    labels = checked_groups(groups, y.size)
    categories = np.unique(labels)
    samples = {label: y[labels == label] for label in categories}
    if not 0 < alpha < 1 or len(categories) < 2 or any(len(sample) < 2 for sample in samples.values()):
        raise ValueError("Games–Howell requires alpha in (0, 1) and at least two observations per group.")
    rows = []
    for first, second in combinations(categories, 2):
        a, b = samples[first], samples[second]
        unit = common_scale(a, b)
        a, b = a / unit, b / unit
        if np.all(a == a[0]) and np.all(b == b[0]):
            raise ValueError("Games–Howell is undefined when both comparison groups have zero variance.")
        a, b = a - a[0], b - a[0]
        va, vb = np.var(a, ddof=1) / len(a), np.var(b, ddof=1) / len(b)
        total = va + vb
        if total == 0:
            raise ValueError("Games–Howell is undefined when both comparison groups have zero variance.")
        df = 1 / ((va / total)**2 / (len(a) - 1) + (vb / total)**2 / (len(b) - 1))
        difference = float(np.mean(b) - np.mean(a))
        scale = np.sqrt(total / 2)
        q = abs(difference) / scale
        adjusted = float(studentized_range.sf(q, len(categories), df))
        half = float(studentized_range.ppf(1 - alpha, len(categories), df) * scale)
        lower, upper = (difference - half) * unit, (difference + half) * unit
        if not np.isfinite([lower, upper, adjusted]).all():
            raise ValueError("Games–Howell comparison is outside the supported numeric range.")
        rows.append({
            "group1": first.item(), "group2": second.item(), "mean_difference": difference * unit,
            "p_adjusted": adjusted, "lower": lower, "upper": upper,
            "degrees_of_freedom": float(df), "reject": adjusted <= alpha,
        })
    return {"method": "games_howell", "alpha": alpha, "comparisons": rows}
