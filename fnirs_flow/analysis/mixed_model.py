"""Random intercepts for repeated continuous observations in long format."""

from __future__ import annotations

import warnings
from typing import Any

import numpy as np


def fit_mixed_model(
    table: Any, *, outcome: str, group: str, nested: str | None = None,
    factors: tuple[str, ...] = (), covariates: tuple[str, ...] = (),
    interactions: tuple[str, ...] = (), reml: bool = True,
) -> dict[str, Any]:
    """Fit one response/feature, without evaluating user-supplied formula text."""
    import statsmodels.api as sm

    fields = [outcome, group, *factors, *covariates] + ([nested] if nested else [])
    if len(set(fields)) != len(fields) or not set(fields).issubset(table.columns):
        raise ValueError("MIXED_FIELDS: require distinct columns present in the data")
    data = table[fields].copy().reset_index(drop=True)
    if data.isna().any().any() or any((data[c].astype(str).str.strip() == "").any() for c in fields):
        raise ValueError("MIXED_MISSING: explicitly resolve missing observations")
    data.columns = [f"field_{i}" for i in range(len(fields))]
    names = dict(zip(fields, data.columns, strict=True))
    y = data[names[outcome]].astype(float).to_numpy()
    ids = data[names[group]].astype(str)
    if ids.nunique() < 3 or ids.nunique() == len(y):
        raise ValueError("MIXED_GROUPS: need repeated observations and at least three groups")
    if nested:
        subgroups = data.groupby([names[group], names[nested]], observed=True).size()
        if len(subgroups) <= ids.nunique() or len(subgroups) == len(y):
            raise ValueError("MIXED_NESTING: require multiple nested levels and within-level replication")
    terms = {}
    levels = {}
    for factor in factors:
        field = names[factor]
        data[field] = data[field].astype(str)
        levels[factor] = sorted(data[field].unique().tolist())
        if len(levels[factor]) < 2:
            raise ValueError("MIXED_LEVELS: each factor must have at least two levels")
        terms[factor] = f"C({field})"
    for col in covariates:
        field = names[col]
        data[field] = data[field].astype(float)
        if not np.isfinite(data[field]).all():
            raise ValueError("MIXED_RANK: covariates must be finite")
        terms[col] = field
    fixed = list(terms.values())
    for interaction in interactions:
        parts = interaction.split(":")
        if len(parts) < 2 or len(set(parts)) != len(parts) or any(p not in terms for p in parts):
            raise ValueError("MIXED_INTERACTION: specify distinct declared fixed predictors joined by ':'")
        fixed.append(":".join(terms[p] for p in parts))
    # Repeated decimals such as 0.1 can have a tiny nonzero computed std.
    if not np.isfinite(y).all() or np.all(y == y[0]):
        raise ValueError("MIXED_RESPONSE: need a finite, nonconstant response")
    peak = float(np.max(np.abs(y)))
    scale = float(np.std(y / peak)) * peak
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("MIXED_RESPONSE: need a finite, nonconstant response")
    data["response"] = y / scale
    formula = "response ~ 1" + "".join(" + " + term for term in fixed)
    model = sm.MixedLM.from_formula(
        formula, data=data, groups=ids, re_formula="1", missing="raise",
        vc_formula={"nested": f"0 + C({names[nested]})"} if nested else None,
    )
    x = np.asarray(model.exog)
    if not np.isfinite(x).all() or len(y) <= x.shape[1] or np.linalg.matrix_rank(x) != x.shape[1]:
        raise ValueError("MIXED_RANK: fixed effects are not identifiable")
    with warnings.catch_warnings(record=True) as notices:
        warnings.simplefilter("always")
        fit = model.fit(method=["lbfgs", "bfgs", "cg"], reml=reml, disp=False)
        if not fit.converged:
            raise ValueError("MIXED_CONVERGENCE: review design and variance components")
        intervals = fit.conf_int()
        estimates = []
        for term, value in fit.fe_params.items():
            label = term
            for name, alias in sorted(terms.items(), key=lambda item: -len(item[1])):
                label = label.replace(alias, name)
            estimates.append({
                "term": label, "estimate": float(value * scale), "se": float(fit.bse_fe[term] * scale),
                "ci95": (intervals.loc[term] * scale).tolist(), "p_uncorrected": float(fit.pvalues[term]),
            })
    def variance(value: float) -> float:
        result = float(value) * scale * scale
        if not np.isfinite(result) or result < 0:
            raise ValueError("MIXED_UNSTABLE: invalid variance component")
        return result

    variances = {group: variance(fit.cov_re.iloc[0, 0])}
    if nested:
        variances[f"{group}:{nested}"] = variance(fit.vcomp[0])
    if not all(np.isfinite([e["estimate"], e["se"], *e["ci95"], e["p_uncorrected"]]).all() for e in estimates):
        raise ValueError("MIXED_UNSTABLE: non-finite fixed-effect uncertainty")
    return {"method": "MixedLM", "reml": reml, "outcome": outcome, "group": group, "nested": nested,
            "observations": len(data), "groups": int(ids.nunique()), "levels": levels,
            "fixed_effects": estimates, "random_intercept_variances": variances,
            "residual_variance": variance(fit.scale),
            "warnings": sorted({str(w.message) for w in notices})}
