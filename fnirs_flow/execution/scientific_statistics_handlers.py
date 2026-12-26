"""Statistical tests, corrections, and effect size handlers."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.analysis.group_identity import checked_groups
from fnirs_flow.analysis.numerics import finite_mean
from fnirs_flow.execution.scientific_inference import (
    adjusted_p_values,
    bootstrap_mean_ci,
    common_scale,
    finite_vector,
    games_howell,
    permutation_mean_difference,
    positive_count,
    random_seed,
)
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array, _read_table


def _factor_anova(op: str, raw: Any, p: dict[str, Any]) -> dict[str, Any]:
    import statsmodels.api as sm
    import statsmodels.formula.api as smf
    from statsmodels.stats.anova import AnovaRM

    table = _read_table(raw)
    factors = ["value_column", "factor"]
    factors.append("subject_column" if op == "repeated_measures_anova" else "second_factor")
    columns = [p.get(key) for key in factors]
    if len(set(columns)) != 3 or any(column not in table for column in columns):
        raise ValueError(f"Declare three distinct table columns: {', '.join(factors)}.")
    model_data = table[columns].copy()
    model_data.columns = ["response", "factor", "second"]
    if model_data.isna().any().any() or not np.isfinite(model_data["response"].to_numpy(dtype=float)).all():
        raise ValueError("ANOVA requires complete finite responses and explicit factor identities.")
    model_data["response"] = model_data["response"].astype(float)
    if op == "repeated_measures_anova":
        sizes = model_data.groupby(["second", "factor"], observed=True).size()
        if (min(model_data["second"].nunique(), model_data["factor"].nunique()) < 2
                or len(sizes) != model_data["second"].nunique() * model_data["factor"].nunique()
                or not sizes.eq(1).all()):
            raise ValueError("Repeated measures require one response per participant and condition.")
        result = AnovaRM(model_data, depvar="response", subject="second", within=["factor"]).fit()
        return {"anova": result.anova_table.to_dict(), "method": "within_subject_anova"}
    if min(model_data["factor"].nunique(), model_data["second"].nunique()) < 2:
        raise ValueError("Two-way ANOVA requires at least two levels of both factors.")
    model = smf.ols("response ~ C(factor) * C(second)", data=model_data).fit()
    if model.df_resid <= 0 or np.linalg.matrix_rank(model.model.exog) != model.model.exog.shape[1]:
        raise ValueError("Two-way ANOVA requires identifiable factors and residual degrees of freedom.")
    return {"anova": sm.stats.anova_lm(model, typ=2).to_dict(), "method": "two_way_anova_type_2"}


def _stats(op: str, raw: Any, p: dict[str, Any]) -> dict[str, Any]:
    from scipy import stats

    if op == "mixed_anova":
        from fnirs_flow.execution.mixed_anova import mixed_anova

        columns: dict[str, str] = {}
        for field in ("value_column", "within_factor", "between_factor", "subject_column"):
            name = p.get(field)
            if not isinstance(name, str) or not name:
                raise ValueError("Mixed ANOVA requires explicit response, participant, and factor column names.")
            columns[field] = name
        return mixed_anova(_read_table(raw), **columns, correction=p.get("correction", "greenhouse_geisser"))
    if op in {"repeated_measures_anova", "two_way_anova"}:
        return _factor_anova(op, raw, p)
    if op in {"paired_ttest", "wilcoxon_signed_rank", "linear_regression", "point_biserial_correlation"}:
        x = finite_vector(p.get("x", raw), name="x")
        y = finite_vector(p["y"], name="y") if p.get("y") is not None else None
        if (y is None and op != "wilcoxon_signed_rank") or (y is not None and x.shape != y.shape):
            raise ValueError(f"{op} requires matched, equal-length x and y observations.")
        if op == "point_biserial_correlation" and np.unique(x).size != 2:
            raise ValueError("Point-biserial correlation requires exactly two distinct values in x.")
        if op == "linear_regression" and y is not None:
            unit_x, unit_y = common_scale(x), common_scale(y)
            model = stats.linregress(x / unit_x, y / unit_y)
            result = {key: float(getattr(model, key)) for key in ("slope", "intercept", "rvalue", "pvalue", "stderr")}
            result["intercept"] *= unit_y
            shift = int(np.frexp(unit_y)[1]) - int(np.frexp(unit_x)[1])
            for key in ("slope", "stderr"):
                try:
                    with np.errstate(over="raise"):
                        result[key] = float(np.ldexp(result[key], shift))
                except FloatingPointError as exc:
                    raise ValueError("Regression coefficient exceeds the numeric range.") from exc
            if not all(np.isfinite(v) for v in result.values()):
                raise ValueError("Regression is undefined for this design.")
            return result
        if op == "paired_ttest" and y is not None:
            unit = common_scale(x, y)
            x, y = x / unit, y / unit
            diff = x - y
            if np.all(diff == diff[0]):
                raise ValueError("Paired t test requires nonconstant differences.")
        r = (
            stats.ttest_rel(x, y) if op == "paired_ttest" else
            stats.pointbiserialr(x, y) if op == "point_biserial_correlation" else stats.wilcoxon(x, y)
        )
    else:
        x = finite_vector(raw, name=op, minimum=1 if op == "descriptive_statistics" else 2)
        groups = p.get("groups", p.get("group_labels"))
        unit = common_scale(x)
        normalized = x / unit
        vals = [normalized]
        if groups is not None:
            labels = checked_groups(groups, x.size)
            if op in {"independent_ttest", "welch_ttest", "one_way_anova", "levene_test"}:
                normalized = normalized - normalized[0]
            vals = [normalized[labels == group] for group in np.unique(labels)]
        if op == "descriptive_statistics":
            return {
                "n": int(x.size), "mean": finite_mean(x),
                "std": float(np.std(normalized - normalized[0], ddof=1)) * unit if x.size > 1 else None,
                "median": float(np.median(normalized)) * unit, "min": float(np.min(x)), "max": float(np.max(x)),
            }
        if op == "one_sample_ttest":
            if np.all(x == x[0]):
                raise ValueError("One-sample t test requires nonzero variance.")
            null = float(p.get("popmean", 0.0)) / unit
            r = stats.ttest_1samp(normalized - normalized[0], null - normalized[0])
        elif op in {"independent_ttest", "welch_ttest", "mann_whitney_u"}:
            if len(vals) != 2 or any(len(group) < 2 for group in vals):
                raise ValueError(f"{op} requires exactly two groups with at least two observations each.")
            if op == "mann_whitney_u":
                r = stats.mannwhitneyu(*vals, alternative=p.get("alternative", "two-sided"))
            else:
                r = stats.ttest_ind(*vals, equal_var=op == "independent_ttest")
        elif op == "normality_test":
            if not 3 <= len(x) <= 5000 or np.all(x == x[0]):
                raise ValueError("Shapiro-Wilk requires 3 to 5000 varying observations.")
            r = stats.shapiro(normalized)
        else:
            method = {
                "one_way_anova": stats.f_oneway, "kruskal_wallis": stats.kruskal,
                "friedman_test": stats.friedmanchisquare, "levene_test": stats.levene,
            }.get(op)
            needed = 3 if op == "friedman_test" else 2
            if method is None or len(vals) < needed or any(len(group) < 2 for group in vals):
                raise ValueError(f"{op} requires at least {needed} explicit groups with two observations each.")
            if op == "friedman_test":
                subjects = checked_groups(p.get("subject_ids"), len(x))
                repeated = []
                for group in np.unique(labels):
                    mask = labels == group
                    ids = subjects[mask]
                    if not np.array_equal(np.sort(ids), np.unique(subjects)):
                        raise ValueError("Friedman's test needs each subject exactly once per condition.")
                    repeated.append(x[mask][np.argsort(ids)])
                vals = repeated
            r = method(*vals)
    if not np.isfinite([r.statistic, r.pvalue]).all():
        raise ValueError(f"{op} is undefined for the supplied samples.")
    return {"statistic": float(r.statistic), "p_value": float(r.pvalue), "n": int(x.size)}


def bayes_factor(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.scientific_inference import jzs_one_sample_bayes_factor

    if p.get("test_type", "jzs_one_sample_t") != "jzs_one_sample_t":
        raise ValueError("The verified Bayes factor supports the two-sided JZS one-sample t test.")
    return jzs_one_sample_bayes_factor(raw, prior_scale=p.get("prior_scale"), null_mean=p.get("null_mean", 0.))


def correct_p_values(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    fixed_methods = {
        "bonferroni_correction": "bonferroni", "fdr_bh_correction": "fdr_bh", "fdr_by_correction": "fdr_by",
    }
    method = fixed_methods.get(op, p.get("method", p.get("correction", "fdr_bh")))
    if method not in set(fixed_methods.values()) or (op in fixed_methods and p.get("method", method) != method):
        raise ValueError("Select the correction declared by the atom (bonferroni, fdr_bh, or fdr_by).")
    return adjusted_p_values(
        p.get("p_values", raw), method=method, alpha=float(p.get("alpha", 0.05)),
        nan_policy=p.get("nan_policy", "raise"),
    )


def effect_size(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    groups = p.get("groups")
    if groups is None and op != "eta_squared":
        a = finite_vector(raw, name="one-sample effect size")
        unit = common_scale(a)
        a = a / unit
        denominator = float((a - a[0]).std(ddof=1))
        if np.all(a == a[0]) or denominator <= 0:
            raise ValueError("Effect size is undefined for a constant sample.")
        null = float(p.get("popmean", 0)) / unit
        effect = finite_mean(a - null) / denominator
        if not np.isfinite(effect):
            raise ValueError("Cohen's d must be finite.")
        return {"cohens_d": effect, "design": "one_sample"}
    if not isinstance(groups, (tuple, list)) or len(groups) < 2:
        raise ValueError("Supply explicit groups for this effect size.")
    values = [finite_vector(v, name="group") for v in groups]
    unit = common_scale(*values)
    origin = values[0][0] / unit
    values = [v / unit - origin for v in values]
    if op == "eta_squared":
        pooled = np.concatenate(values)
        total = np.sum((pooled - pooled.mean()) ** 2)
        if total <= 0:
            raise ValueError("Eta squared requires nonzero total variation.")
        between = sum(len(group) * (group.mean() - pooled.mean()) ** 2 for group in values)
        return {"eta_squared": float(between / total), "design": "one_way_between_groups"}
    if len(values) != 2:
        raise ValueError("Two-sample Cohen's d requires exactly two groups.")
    a, b = values
    pooled = np.sqrt(((a.size - 1) * a.var(ddof=1) + (b.size - 1) * b.var(ddof=1)) / (a.size + b.size - 2))
    if pooled <= 0 or (np.all(a == a[0]) and np.all(b == b[0])):
        raise ValueError("Cohen's d requires nonzero pooled standard deviation.")
    return {"cohens_d": float((a.mean() - b.mean()) / pooled), "design": "independent"}


def describe_or_test(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    if op == "feature_extraction":
        data = _array(raw)
        if not data.size or data.ndim not in {1, 2} or not np.isfinite(data).all():
            raise ValueError("Feature extraction requires finite channels-by-time data.")
        shift = np.frexp(np.max(np.abs(data), axis=-1, keepdims=True))[1]
        scaled = np.ldexp(data, -shift)
        std = np.std(scaled - scaled[..., :1], axis=-1)
        return {
            "mean": np.apply_along_axis(finite_mean, -1, data).tolist(),
            "std": np.ldexp(std, shift[..., 0]).tolist(),
            "peak": np.max(np.abs(data), axis=-1).tolist(),
        }
    return _stats(op, raw, p)


def permutation_test(call: ScientificInputs) -> Any:
    p = call.parameters
    return permutation_mean_difference(
        p.get("groups"), design=p.get("design", "independent"),
        n_permutations=p.get("n_permutations", 1000), random_state=random_seed(p.get("random_state", 0)),
    )


def compare_groups(call: ScientificInputs) -> Any:
    p = call.parameters
    from scipy import stats

    groups = p.get("groups")
    if groups is None or len(groups) != 2:
        raise ValueError("group_comparison requires two groups.")
    a, b = _array(groups[0]), _array(groups[1])
    if (
        min(a.ndim, b.ndim) < 1 or a.shape[:-1] != b.shape[:-1]
        or not np.isfinite(a).all() or not np.isfinite(b).all() or min(a.shape[-1], b.shape[-1]) < 2
    ):
        raise ValueError("Welch group comparison requires at least two finite observations per group.")
    peak = np.maximum(np.max(np.abs(a), axis=-1, keepdims=True), np.max(np.abs(b), axis=-1, keepdims=True))
    shift = -np.frexp(peak)[1]
    if np.any(np.all(a == a[..., :1], axis=-1) & np.all(b == b[..., :1], axis=-1)):
        raise ValueError("Welch group comparison is undefined for constant groups.")
    origin = np.ldexp(a[..., :1], shift)
    r = stats.ttest_ind(np.ldexp(a, shift) - origin, np.ldexp(b, shift) - origin, axis=-1, equal_var=False)
    if not np.isfinite(r.statistic).all() or not np.all((np.asarray(r.pvalue) >= 0) & (np.asarray(r.pvalue) <= 1)):
        raise ValueError("Welch group comparison is undefined for these group variances.")
    return {"statistic": np.asarray(r.statistic), "p_value": np.asarray(r.pvalue), "method": "welch_t"}


def games_howell_test(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    return games_howell(p.get("values", raw), p.get("groups"), alpha=float(p.get("alpha", .05)))


def tukey_test(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from statsmodels.stats.multicomp import pairwise_tukeyhsd

    tukey_values = finite_vector(p.get("values", raw), name="Tukey values")
    group_labels = checked_groups(p.get("groups"), tukey_values.size)
    alpha = float(p.get("alpha", .05))
    if group_labels.shape != tukey_values.shape or not 0 < alpha < 1 or np.unique(group_labels).size < 2:
        raise ValueError("Tukey HSD requires one label per observation, two groups and alpha in (0, 1).")
    result = pairwise_tukeyhsd(tukey_values, group_labels, alpha=alpha)
    return {"table": result.summary().data, "method": "tukey_hsd", "alpha": alpha}


def reliability(call: ScientificInputs) -> Any:
    raw = call.observations
    data = _array(raw)
    if data.ndim != 2 or min(data.shape) < 2 or not np.isfinite(data).all():
        raise ValueError("Cronbach alpha requires at least two finite items and observations.")
    data = data / common_scale(data)
    data -= data[:, :1].copy()
    item_var = np.var(data, axis=1, ddof=1)
    total_var = np.var(np.sum(data, axis=0), ddof=1)
    k = data.shape[0]
    if total_var <= 0:
        raise ValueError("Cronbach alpha is undefined for a constant total score.")
    return {"cronbach_alpha": float(k / (k - 1) * (1 - item_var.sum() / total_var))}


def power_analysis(call: ScientificInputs) -> Any:
    p = call.parameters
    from statsmodels.stats.power import TTestIndPower, TTestPower

    design = p.get("design")
    if design not in {"one_sample", "paired", "independent"}:
        raise ValueError("Declare a one_sample, paired, or independent t-test design for power analysis.")
    effect = float(p.get("effect_size", np.nan))
    alpha = float(p.get("alpha", 0.05))
    count = positive_count(p.get("n_observations"), name="n_observations", minimum=2)
    if not np.isfinite(effect) or effect < 0 or not 0 < alpha < 1:
        raise ValueError("Power analysis requires a nonnegative effect magnitude and alpha in (0, 1).")
    if design == "independent":
        ratio = float(p.get("ratio", 1.0))
        if not np.isfinite(count * ratio) or count * ratio < 1:
            raise ValueError("The sample-size ratio must imply a finite second group size of at least one.")
        power = TTestIndPower().power(effect, nobs1=count, ratio=ratio, alpha=alpha)
    else:
        power = TTestPower().power(effect, nobs=count, alpha=alpha)
    if not 0 <= power <= 1:
        raise ValueError("Computed power must be a finite probability.")
    return {"power": float(power), "n_observations": count, "design": design, "alpha": alpha}


def bootstrap_ci(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    return bootstrap_mean_ci(
        raw, n_boot=p.get("n_boot", 1000), confidence_level=float(p.get("confidence_level", 0.95)),
        random_state=random_seed(p.get("random_state", 0)),
    )
