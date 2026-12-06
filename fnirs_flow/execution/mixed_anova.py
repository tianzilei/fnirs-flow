"""Balanced split-plot ANOVA with one repeated and one between-participant factor."""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy.stats import f


def mixed_anova(
    table: Any,
    *,
    value_column: str,
    within_factor: str,
    between_factor: str,
    subject_column: str,
    correction: str = "greenhouse_geisser",
) -> dict[str, Any]:
    columns = [subject_column, between_factor, within_factor, value_column]
    if len(set(columns)) != 4 or any(name not in table for name in columns):
        raise ValueError("Declare distinct response, participant, within-factor, and between-factor columns.")
    rows = table[columns].copy()
    rows.columns = ["subject", "group", "condition", "response"]
    if (
        rows.isna().any().any()
        or not np.isfinite(rows.response.to_numpy(dtype=float)).all()
        or any(rows[key].astype(str).str.strip().eq("").any() for key in ("subject", "group", "condition"))
    ):
        raise ValueError("Mixed ANOVA requires complete finite observations and nonempty factor identities.")
    if rows.duplicated(["subject", "condition"]).any() or rows.groupby("subject").group.nunique().ne(1).any():
        raise ValueError("Each participant must belong to one between-group and contribute once per condition.")
    wide = rows.pivot(index=["group", "subject"], columns="condition", values="response")
    sizes = wide.groupby(level="group").size()
    if len(sizes) < 2 or sizes.nunique() != 1 or sizes.min() < 2 or wide.shape[1] < 2 or wide.isna().any().any():
        raise ValueError("Mixed ANOVA requires balanced groups with complete repeated observations.")
    if correction not in {"none", "greenhouse_geisser"}:
        raise ValueError("Specify correction='none' or 'greenhouse_geisser'.")
    g, n, k = len(sizes), int(sizes.iloc[0]), wide.shape[1]
    y = wide.to_numpy(dtype=float).reshape(g, n, k)
    grand = y.mean()
    cells = y.mean(axis=1)
    group_means = cells.mean(axis=1)
    conditions = cells.mean(axis=0)
    subject_means = y.mean(axis=2)
    interaction = cells - group_means[:, None] - conditions[None, :] + grand
    error = y - subject_means[:, :, None] - cells[:, None, :] + group_means[:, None, None]
    ss_subject = k * np.square(subject_means - group_means[:, None]).sum()
    ss_error = np.square(error).sum()
    if ss_subject <= 0 or ss_error <= 0:
        raise ValueError("Mixed ANOVA requires nonzero variance in both error strata.")
    covariance = error.reshape(g * n, k).T @ error.reshape(g * n, k)
    epsilon = float(np.clip(np.trace(covariance) ** 2 / ((k - 1) * np.square(covariance).sum()), 1 / (k - 1), 1))

    def effect(ss, df1, residual, df2, adjust=False):
        statistic = (ss / df1) / (residual / df2)
        scale = epsilon if adjust and correction == "greenhouse_geisser" else 1.0
        return {
            "sum_sq": float(ss),
            "f": float(statistic),
            "df1": df1,
            "df2": df2,
            "p_value": float(f.sf(statistic, df1 * scale, df2 * scale)),
            "tested_df1": df1 * scale,
            "tested_df2": df2 * scale,
        }

    return {
        "between": effect(k * n * np.square(group_means - grand).sum(), g - 1, ss_subject, g * (n - 1)),
        "within": effect(g * n * np.square(conditions - grand).sum(), k - 1, ss_error, g * (n - 1) * (k - 1), True),
        "interaction": effect(
            n * np.square(interaction).sum(), (g - 1) * (k - 1), ss_error, g * (n - 1) * (k - 1), True
        ),
        "epsilon": epsilon,
        "correction": correction,
        "n_subjects": g * n,
    }
