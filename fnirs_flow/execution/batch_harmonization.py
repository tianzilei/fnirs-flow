"""Cohort-level neuroCombat with explicitly protected biological covariates."""

from __future__ import annotations

from importlib.metadata import version
from typing import Any

import numpy as np

from fnirs_flow.execution.scientific_ml import checked_groups


def _level(value: Any) -> str:
    if value is None or (isinstance(value, (float, np.floating)) and not np.isfinite(value)):
        return ""
    return str(value).strip()


def _indexed_rows(value: Any) -> dict[str, dict[str, Any]]:
    rows = value.get("rows") if isinstance(value, dict) else value
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("ComBat metadata must contain participant-keyed rows.")
    index = {_level(row.get("participant_id")): row for row in rows}
    if "" in index or len(index) != len(rows):
        raise ValueError("ComBat metadata requires one nonempty unique identifier per participant.")
    return index


def harmonize_cohort(
    observations: Any,
    metadata: Any,
    covariates: Any = None,
    *,
    subject_ids: Any = None,
    fit_scope: str | None = None,
    categorical_covariates: tuple[str, ...] = (),
    continuous_covariates: tuple[str, ...] = (),
    eb: bool = True,
    parametric: bool = True,
    mean_only: bool = False,
    ref_batch: str | None = None,
) -> dict[str, Any]:
    if fit_scope != "descriptive_cohort":
        raise ValueError("Empirical-Bayes ComBat requires fit_scope='descriptive_cohort'.")
    if not all(type(value) is bool for value in (eb, parametric, mean_only)):
        raise ValueError("eb, parametric, and mean_only must be Boolean.")
    if isinstance(observations, dict):
        subject_ids = observations.get("subject_ids", subject_ids)
        observations = observations.get("feature_matrix")
    data = np.asarray(observations, dtype=float)
    if data.ndim != 2 or data.shape[1] < 2 or not np.isfinite(data).all():
        raise ValueError("ComBat requires finite participants by features, with at least two features.")
    ids = checked_groups(subject_ids, len(data)).astype(str)
    if len(np.unique(ids)) != len(ids):
        raise ValueError("ComBat requires one observation per independent participant.")
    rows = _indexed_rows(metadata)
    protected = _indexed_rows(covariates) if covariates is not None else rows
    if set(rows) != set(ids) or set(protected) != set(ids):
        raise ValueError("ComBat metadata must match the feature matrix participant identities.")
    sites = np.asarray([_level(rows[pid].get("site")) for pid in ids])
    levels, counts = np.unique(sites, return_counts=True)
    if "" in levels or len(levels) < 2 or np.any(counts < 2):
        raise ValueError("ComBat requires at least two sites and two participants per site.")
    if ref_batch is not None and str(ref_batch) not in levels:
        raise ValueError("The ComBat reference site is absent from the cohort.")
    if any(not isinstance(names, (list, tuple)) for names in (categorical_covariates, continuous_covariates)):
        raise ValueError("Specify protected covariates by column name.")
    columns = [*categorical_covariates, *continuous_covariates]
    if any(not isinstance(name, str) or not name or name == "site" for name in columns) or len(set(columns)) != len(
        columns
    ):
        raise ValueError("Protected covariate names must be nonempty, distinct, and cannot include site.")
    values = {"site": sites}
    regressors = [sites[:, None] == levels]
    for name in columns:
        column = [protected[pid].get(name) for pid in ids]
        if any(not _level(value) for value in column):
            raise ValueError(f"Protected covariate {name!r} has missing values.")
        if name in categorical_covariates:
            values[name] = np.asarray([_level(value) for value in column])
            dummies = values[name][:, None] == np.unique(values[name])[1:]
            if dummies.shape[1] == 0:
                raise ValueError(f"Protected covariate {name!r} has no variation.")
            regressors.append(dummies)
        else:
            numeric = np.asarray(column, dtype=float)
            if not np.isfinite(numeric).all():
                raise ValueError(f"Protected covariate {name!r} has non-finite values.")
            # neuroCombat builds numeric regressors in float32. Remove the
            # baseline in float64 first, and validate the actual design.
            scaled = np.ldexp(numeric, -np.frexp(np.max(np.abs(numeric)))[1])
            scaled -= scaled[0]
            scaled -= scaled.mean()
            normalized = scaled / (float(np.max(np.abs(scaled))) or 1.0)
            values[name] = normalized.astype(np.float32).astype(float)
            if len(np.unique(values[name])) != len(np.unique(numeric)):
                raise ValueError(f"Protected covariate {name!r} loses distinct levels in neuroCombat.")
            regressors.append(values[name][:, None])
    design = np.column_stack(regressors)
    if np.linalg.matrix_rank(design) != design.shape[1] or len(data) <= design.shape[1]:
        raise ValueError("ComBat site effects and protected covariates must be independently estimable.")
    # The backend solves the normal equations. Reject a singular Gram
    # matrix even when the un-squared design still appears to have full rank.
    if np.linalg.matrix_rank(design.T @ design) < design.shape[1]:
        raise ValueError("ComBat protected covariates are numerically confounded.")
    # Positive per-feature scaling and a shared offset cancel in the
    # standardization step. Restore the original units after harmonization.
    powers = np.frexp(np.max(np.abs(data), axis=0))[1]
    scaled_data = np.ldexp(data, -powers)
    baseline = scaled_data[0].copy()
    scaled_data -= baseline
    residual = scaled_data - design @ np.linalg.lstsq(design, scaled_data, rcond=None)[0]
    tol = max(design.shape) * np.finfo(float).eps
    if np.any(np.linalg.norm(residual, axis=0) <= tol * np.linalg.norm(scaled_data, axis=0)):
        raise ValueError("ComBat cannot harmonize features with zero within-design residual variance.")
    try:
        import pandas as pd
        from neuroCombat import neuroCombat  # type: ignore[import-not-found, import-untyped]
    except ImportError:
        raise ImportError("ComBat requires fnirs-flow[harmonization].") from None

    if ref_batch is not None:
        raise ValueError("The pinned neuroCombat route supports unanchored site harmonization.")
    result = neuroCombat(
        dat=scaled_data.T.copy(),
        covars=pd.DataFrame(values),
        batch_col="site",
        categorical_cols=list(categorical_covariates),
        continuous_cols=list(continuous_covariates),
        eb=eb,
        parametric=parametric,
        mean_only=mean_only,
    )
    adjusted = np.asarray(result["data"], dtype=float).T
    if adjusted.shape != data.shape:
        raise ValueError("neuroCombat changed the number of participants or features.")
    with np.errstate(over="ignore"):
        adjusted = np.ldexp(adjusted + baseline, powers)
    if not np.isfinite(adjusted).all():
        raise ValueError("neuroCombat returned non-finite harmonized values.")
    return {
        "harmonized_data": adjusted,
        "subject_ids": ids.tolist(),
        "site": sites.tolist(),
        "protected_covariates": columns,
        "fit_scope": fit_scope,
        "backend": f"neuroCombat {version('neuroCombat')}",
    }
