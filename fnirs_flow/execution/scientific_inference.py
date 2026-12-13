"""Validated reference operations for scientific MethodAtoms."""

from __future__ import annotations

from typing import Any

import numpy as np
from statsmodels.stats.multitest import multipletests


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
    if x.size < 2 or x.std(ddof=1) == 0:
        raise ValueError("The JZS t test requires at least two independent observations and nonzero variance.")
    n = len(x)
    t = (x.mean() - null_mean) / (x.std(ddof=1) / np.sqrt(n))
    relative_t = t**2 / (n - 1)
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
    rng = np.random.default_rng(random_state)
    observed = float(np.mean(a) - np.mean(b))
    extreme = 0
    if design == "paired":
        difference = a - b
        for _ in range(n):
            shuffled = np.mean(difference * rng.choice([-1, 1], size=a.size))
            extreme += abs(shuffled) >= abs(observed) - 1e-14 * abs(observed)
    else:
        combined = np.r_[a, b]
        for _ in range(n):
            shuffled = rng.permutation(combined)
            effect = abs(np.mean(shuffled[:a.size]) - np.mean(shuffled[a.size:]))
            extreme += int(effect >= abs(observed) - 1e-14 * abs(observed))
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
    rng = np.random.default_rng(random_state)
    boot = np.fromiter((rng.choice(x, x.size, replace=True).mean() for _ in range(n)), dtype=float, count=n)
    tail = (1 - confidence_level) / 2
    return {
        "estimate": float(x.mean()), "ci": np.quantile(boot, [tail, 1 - tail]).tolist(),
        "n_boot": n, "confidence_level": confidence_level, "random_state": random_state,
        "method": "percentile_bootstrap_mean",
    }


def games_howell(values: Any, groups: Any, *, alpha: float) -> dict[str, Any]:
    """Per-pair mean differences and Tukey-range adjustment with unequal variance."""
    from itertools import combinations

    from scipy.stats import studentized_range

    y = finite_vector(values, name="values")
    labels = np.asarray(groups)
    if labels.shape != y.shape or labels.dtype.kind not in "biufUS":
        raise ValueError("Games–Howell requires one group label per observation.")
    if labels.dtype.kind in "iuf" and not np.isfinite(labels).all():
        raise ValueError("Games–Howell group labels must be finite.")
    categories = np.unique(labels)
    samples = {label: y[labels == label] for label in categories}
    if not 0 < alpha < 1 or len(categories) < 2 or any(len(sample) < 2 for sample in samples.values()):
        raise ValueError("Games–Howell requires alpha in (0, 1) and at least two observations per group.")
    rows = []
    for first, second in combinations(categories, 2):
        a, b = samples[first], samples[second]
        va, vb = np.var(a, ddof=1) / len(a), np.var(b, ddof=1) / len(b)
        total = va + vb
        if total == 0:
            raise ValueError("Games–Howell is undefined when both comparison groups have zero variance.")
        df = total**2 / (va**2 / (len(a) - 1) + vb**2 / (len(b) - 1))
        difference = float(np.mean(b) - np.mean(a))
        scale = np.sqrt(total / 2)
        q = abs(difference) / scale
        adjusted = float(studentized_range.sf(q, len(categories), df))
        half = float(studentized_range.ppf(1 - alpha, len(categories), df) * scale)
        rows.append({
            "group1": first.item(), "group2": second.item(), "mean_difference": difference,
            "p_adjusted": adjusted, "lower": difference - half, "upper": difference + half,
            "degrees_of_freedom": float(df), "reject": adjusted <= alpha,
        })
    return {"method": "games_howell", "alpha": alpha, "comparisons": rows}
