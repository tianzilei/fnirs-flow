"""Inductive, subject-disjoint CORAL domain adaptation."""

from __future__ import annotations

from hashlib import sha256
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression

from fnirs_flow.execution.scientific_ml import classification_data, subject_identity_keys


def coral_adaptation(raw: Any, parameters: dict[str, Any]) -> dict[str, Any]:
    if parameters.get("method") != "coral":
        raise ValueError("The verified domain adaptation method is CORAL.")
    source, labels = classification_data(
        raw, {"X": parameters.get("source_features", raw), "y": parameters.get("source_labels")}
    )
    target = np.asarray(parameters.get("target_calibration"), dtype=float)
    holdout = np.asarray(parameters.get("target_holdout"), dtype=float)
    if (
        any(
            x.ndim != 2 or x.shape[1] != source.shape[1] or not len(x) or not np.isfinite(x).all()
            for x in (target, holdout)
        )
        or len(target) < 2
    ):
        raise ValueError(
            "CORAL requires distinct finite source, calibration and holdout matrices of the same feature width."
        )
    identities = [
        subject_identity_keys(parameters.get(key), len(x))
        for key, x in (
            ("source_subject_ids", source),
            ("calibration_subject_ids", target),
            ("holdout_subject_ids", holdout),
        )
    ]
    if any(left & right for i, left in enumerate(identities) for right in identities[i + 1 :]):
        raise ValueError("CORAL source, calibration and holdout subjects must be disjoint.")
    signatures = [
        {sha256(np.where(row == 0, 0.0, row).tobytes()).digest() for row in x}
        for x in (source, target, holdout)
    ]
    if any(left & right for i, left in enumerate(signatures) for right in signatures[i + 1 :]):
        raise ValueError("CORAL cannot reuse identical feature rows across partitions.")
    if parameters.get("calibration_labels") is not None:
        raise ValueError("CORAL uses unlabeled target calibration.")
    ridge = float(parameters.get("ridge", 1e-6))
    if not np.isfinite(ridge) or ridge <= 0:
        raise ValueError("CORAL covariance regularization must be finite and positive.")

    def covariance_power(x, power):
        with np.errstate(over="ignore", invalid="ignore"):
            matrix = np.atleast_2d(np.cov(x, rowvar=False)) + ridge * np.eye(x.shape[1])
        if not np.isfinite(matrix).all():
            raise ValueError("CORAL covariance exceeds numeric range. Rescale the declared features.")
        eigenvalues, eigenvectors = np.linalg.eigh(matrix)
        if eigenvalues[0] <= 0 or eigenvalues[-1] / 1e8 > eigenvalues[0]:
            raise ValueError("CORAL covariance is ill-conditioned. Increase ridge for the declared feature scale.")
        return (eigenvectors * eigenvalues**power) @ eigenvectors.T

    transform = covariance_power(source, -0.5) @ covariance_power(target, 0.5)
    aligned = (source - source.mean(axis=0)) @ transform + target.mean(axis=0)
    model = LogisticRegression(max_iter=1000).fit(aligned, labels)
    if np.any(model.n_iter_ >= model.max_iter):
        raise ValueError("The CORAL classifier failed to converge.")
    predicted = model.predict(holdout)
    result = {
        "method": "coral",
        "predictions": predicted,
        "adapted_features": aligned,
        "alignment_matrix": transform,
        "source_subject_ids": sorted(identities[0]),
        "calibration_subject_ids": sorted(identities[1]),
        "holdout_subject_ids": sorted(identities[2]),
        "prediction_scope": "subject_disjoint_target_holdout",
    }
    if parameters.get("holdout_labels") is not None:
        truth = np.asarray(parameters["holdout_labels"])
        if truth.shape != predicted.shape or not np.isin(truth, model.classes_).all():
            raise ValueError("Holdout labels must match observed source classes and target rows.")
        result["holdout_accuracy"] = float((truth == predicted).mean())
    return result
