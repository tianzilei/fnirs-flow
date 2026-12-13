"""Leakage-aware evaluation for tabular classification MethodAtoms."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.base import clone
from sklearn.model_selection import GridSearchCV, StratifiedGroupKFold, StratifiedKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from fnirs_flow.execution.scientific_inference import positive_count


def classification_data(raw: Any, p: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(p.get("X", raw), dtype=float)
    labels = np.asarray(p.get("y"))
    if (
        x.ndim != 2 or not x.shape[1] or not np.isfinite(x).all()
        or labels.ndim != 1 or labels.size != len(x)
    ):
        raise ValueError("Classification requires a finite observations-by-features matrix and one label per row.")
    if labels.dtype.kind not in "biufUS" or (labels.dtype.kind in "iuf" and not np.isfinite(labels).all()):
        raise ValueError("Classification labels must be finite numbers or strings.")
    if labels.dtype.kind in "US" and np.any(np.char.strip(labels) == ""):
        raise ValueError("Classification labels cannot be empty.")
    if np.unique(labels).size < 2:
        raise ValueError("Classification requires at least two classes.")
    return x, labels


def checked_groups(value: Any, n: int) -> np.ndarray:
    groups = np.asarray(value)
    if groups.ndim != 1 or len(groups) != n or groups.dtype.kind not in "biufUS":
        raise ValueError("Provide one subject/group identifier per observation.")
    if groups.dtype.kind in "iuf" and not np.isfinite(groups).all():
        raise ValueError("Group identifiers must be finite.")
    if groups.dtype.kind in "US" and np.any(np.char.strip(groups) == ""):
        raise ValueError("Group identifiers cannot be empty.")
    return groups


def subject_identity_keys(value: Any, count: int) -> set[str]:
    checked_groups(value, count)
    return {
        str(int(item)) if isinstance(item, float) and item.is_integer() else str(item).strip()
        for item in np.asarray(value, dtype=object).tolist()
    }


def _splits(
    x: np.ndarray, y: np.ndarray, groups: np.ndarray | None, n_splits: int | None, seed: int,
) -> list[tuple[np.ndarray, np.ndarray]]:
    classes, counts = np.unique(y, return_counts=True)
    maximum = (
        int(counts.min()) if groups is None else min(len(np.unique(groups[y == label])) for label in classes)
    )
    n = min(5, maximum) if n_splits is None else positive_count(n_splits, name="n_splits", minimum=2)
    if not 2 <= n <= maximum:
        raise ValueError("Cross-validation requires enough independent units from every class in each split.")
    stratified = StratifiedKFold(n_splits=n, shuffle=True, random_state=seed)
    if groups is None:
        folds = list(stratified.split(x, y))
    else:
        units, first, row_units = np.unique(groups, return_index=True, return_inverse=True)
        unit_labels = y[first]
        if np.array_equal(y, unit_labels[row_units]):
            # Stratify independent subjects directly when each has one class label.
            folds = [
                (np.flatnonzero(np.isin(row_units, train)), np.flatnonzero(np.isin(row_units, test)))
                for train, test in stratified.split(units, unit_labels)
            ]
        else:
            cv = StratifiedGroupKFold(n_splits=n, shuffle=True, random_state=seed)
            folds = list(cv.split(x, y, groups))
    for train, test in folds:
        if (classes.size != np.unique(y[train]).size or classes.size != np.unique(y[test]).size
                or (groups is not None and np.intersect1d(groups[train], groups[test]).size)):
            raise ValueError("This split cannot preserve every class and keep subjects disjoint.")
    return folds


def evaluate_classifier(
    model: Any, raw: Any, p: dict[str, Any], *, require_groups: bool = False, nested: bool = False,
) -> dict[str, Any]:
    x, y = classification_data(raw, p)
    groups = checked_groups(p["groups"], len(y)) if p.get("groups") is not None else None
    if require_groups and groups is None:
        raise ValueError("Subject-wise validation requires one subject/group identifier per observation.")
    seed = int(p.get("random_state", 0))
    folds = _splits(x, y, groups, p.get("n_splits"), seed)
    scores = []
    receipts = []
    for train, test in folds:
        estimator = make_pipeline(StandardScaler(), clone(model))
        receipt: dict[str, Any] = {
            "train_indices": train.tolist(), "test_indices": test.tolist(),
        }
        if groups is not None:
            receipt.update(train_groups=np.unique(groups[train]).tolist(), test_groups=np.unique(groups[test]).tolist())
        if nested:
            inner_groups = groups[train] if groups is not None else None
            inner = _splits(x[train], y[train], inner_groups, p.get("inner_n_splits"), seed)
            parameters = p.get("param_grid", {"C": [0.1, 1.0], "gamma": ["scale", "auto"]})
            grid = {f"svc__{key}": value for key, value in parameters.items()}
            estimator = GridSearchCV(estimator, grid, cv=inner, error_score="raise")
            receipt["inner_folds"] = [
                {"train_indices": train[i].tolist(), "validation_indices": train[j].tolist()} for i, j in inner
            ]
        estimator.fit(x[train], y[train])
        if nested:
            receipt["best_params"] = {key.removeprefix("svc__"): value for key, value in estimator.best_params_.items()}
        scores.append(float(estimator.score(x[test], y[test])))
        receipts.append(receipt)
    return {
        "scores": scores, "mean_score": float(np.mean(scores)), "model": type(model).__name__,
        "validation_unit": "group" if groups is not None else "observation",
        "validation": "nested" if nested else "cross_validation", "folds": receipts, "random_state": seed,
    }
