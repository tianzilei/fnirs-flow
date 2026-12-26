"""Train a target classifier on a portable, frozen pretrained temporal convolution."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression

from fnirs_flow.execution.scientific_ml import subject_identity_keys
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256


def transfer_frozen_features(
    x: np.ndarray,
    holdout: np.ndarray,
    labels: np.ndarray,
    evaluation_labels: np.ndarray,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    envelope = parameters.get("source_checkpoint")
    if not isinstance(envelope, dict) or not isinstance(envelope.get("model"), dict):
        raise ValueError("Transfer requires a pretrained source_checkpoint with a model and its SHA-256.")
    checkpoint = envelope["model"]
    checksum = canonical_json_sha256(checkpoint)
    if envelope.get("sha256") != checksum or checkpoint.get("architecture") != "conv1d_mean_relu":
        raise ValueError("Transfer requires an intact conv1d_mean_relu source checkpoint.")
    training_reference = checkpoint.get("training_reference")
    subjects = checkpoint.get("source_subject_ids")
    if (
        not isinstance(training_reference, str)
        or not training_reference.strip()
        or not isinstance(subjects, list)
        or not subjects
    ):
        raise ValueError("The pretrained checkpoint must identify its source training subjects and provenance.")
    source = subject_identity_keys(subjects, len(subjects))
    for key, length in (("groups", len(x)), ("test_groups", len(holdout))):
        if source.intersection(subject_identity_keys(parameters.get(key), length)):
            raise ValueError("Pretraining subjects must be disjoint from target fit and holdout subjects.")
    contract = checkpoint.get("signal_contract")
    if not isinstance(contract, dict) or contract != parameters.get("signal_contract"):
        raise ValueError("The target and checkpoint signal contracts must match.")
    rate, channels, units = (contract.get(key) for key in ("sampling_rate_hz", "channel_names", "units"))
    if (
        (type(rate) is not float and type(rate) is not int) or not np.isfinite(rate) or rate <= 0
        or not isinstance(channels, list) or len(channels) != x.shape[1]
        or any(not isinstance(name, str) or not name.strip() for name in channels)
        or len(set(channels)) != len(channels)
        or not isinstance(units, str) or not units.strip()
        or contract.get("window_samples") != x.shape[2] or holdout.shape[2] != x.shape[2]
    ):
        raise ValueError("Specify matching sampling rate, ordered channels, units and window length.")
    with np.errstate(over="ignore"):
        kernel = np.asarray(checkpoint.get("kernel"), dtype=np.float32)
        bias = np.asarray(checkpoint.get("bias"), dtype=np.float32)
    if (
        kernel.ndim != 3
        or kernel.shape[1] != x.shape[1]
        or not kernel.shape[0]
        or not 1 <= kernel.shape[2] <= x.shape[2]
        or bias.shape != (kernel.shape[0],)
        or not np.isfinite(kernel).all()
        or not np.isfinite(bias).all()
    ):
        raise ValueError("Checkpoint tensors must match the signal channels and valid convolution shape.")
    try:
        import torch
        from torch.nn.functional import conv1d
    except ImportError:
        raise ImportError("Deep-learning MethodAtoms require fnirs-flow[deep-learning]") from None

    def features(observations):
        with torch.no_grad():
            values = conv1d(torch.tensor(observations), torch.tensor(kernel), torch.tensor(bias)).relu().mean(dim=-1)
        return values.numpy()

    target_features, holdout_features = features(x), features(holdout)
    head = LogisticRegression().fit(target_features, labels)
    prediction = head.predict(holdout_features)
    return {
        "predictions": prediction,
        "probabilities": head.predict_proba(holdout_features),
        "holdout_accuracy": float(np.mean(prediction == evaluation_labels)),
        "checkpoint_sha256": checksum,
        "training_reference": training_reference,
        "provenance_status": "self_declared",
        "signal_contract": contract,
        "prediction_scope": "subject_disjoint_holdout",
        "adaptation_scope": "classifier_head_only",
        "classes": head.classes_.tolist(),
    }
