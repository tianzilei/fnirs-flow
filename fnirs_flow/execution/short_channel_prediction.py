"""Supervised short-channel nuisance prediction with explicit held-out targets."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.execution.scientific_inference import positive_count, positive_float32_parameter, random_seed


def fit_short_channel_predictor(x: np.ndarray, holdout: np.ndarray, parameters: dict[str, Any]) -> dict[str, Any]:
    labels = parameters.get("short_channel_labels")
    distances = np.asarray(parameters.get("short_channel_distances_mm"), dtype=float)
    threshold = float(parameters.get("short_channel_threshold_mm", 10.0))
    if (
        not isinstance(labels, (list, tuple)) or len(labels) != x.shape[1]
        or any(not isinstance(name, str) or not name.strip() for name in labels) or len(set(labels)) != len(labels)
        or distances.shape != (x.shape[1],) or not np.isfinite(distances).all()
        or not np.isfinite(threshold) or threshold <= 0 or np.any((distances <= 0) | (distances >= threshold))
    ):
        raise ValueError("Provide ordered short_channel_labels and short_channel_distances_mm below the threshold.")
    target = np.asarray(parameters.get("nuisance_train"), dtype=np.float32)
    target_test = np.asarray(parameters.get("nuisance_holdout"), dtype=np.float32)
    observed_long = np.asarray(parameters.get("long_holdout"), dtype=np.float32)
    if (
        target.ndim != 3
        or target.shape[0] != len(x)
        or target.shape[2] != x.shape[2]
        or not target.shape[1]
        or target_test.shape != (len(holdout), target.shape[1], holdout.shape[2])
        or observed_long.shape != target_test.shape
        or not all(np.isfinite(data).all() for data in (target, target_test, observed_long))
    ):
        raise ValueError("Provide aligned finite nuisance_train, nuisance_holdout and long_holdout targets.")
    if parameters.get("model_type", "cnn") != "cnn":
        raise ValueError("The verified supervised nuisance predictor is an instantaneous CNN.")
    rate = positive_float32_parameter(parameters.get("learning_rate", 0.01), name="learning_rate")
    epochs = positive_count(parameters.get("epochs", 50), name="epochs")
    hidden = positive_count(parameters.get("hidden_size", 8), name="hidden_size")
    batch = positive_count(parameters.get("batch_size", 16), name="batch_size")
    seed = random_seed(parameters.get("random_state", 0))
    try:
        import torch
        from torch import nn
    except ImportError:
        raise ImportError("Deep-learning MethodAtoms require fnirs-flow[deep-learning]") from None
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        model = nn.Sequential(
            nn.Conv1d(x.shape[1], hidden, 1), nn.LeakyReLU(0.1), nn.Conv1d(hidden, target.shape[1], 1)
        )
        training, truth = torch.tensor(x), torch.tensor(target)
        optimizer = torch.optim.Adam(model.parameters(), lr=rate)
        for _ in range(epochs):
            for indices in torch.randperm(len(x)).split(batch):
                loss = nn.functional.mse_loss(model(training[indices]), truth[indices])
                optimizer.zero_grad()
                loss.backward()
                optimizer.step()
        with torch.no_grad():
            predictor = model.eval()(torch.tensor(holdout)).numpy()
    error = float(np.mean((predictor.astype(float) - target_test) ** 2))
    if not np.isfinite(predictor).all() or not np.isfinite(error):
        raise ValueError("Short-channel model fitting produced non-finite predictions.")
    return {
        "corrected_data": observed_long.astype(float) - predictor,
        "predicted_scalp_signal": predictor,
        "holdout_mse": error,
        "prediction_scope": "subject_disjoint_holdout",
        "short_channel_labels": list(labels),
        "short_channel_distances_mm": distances,
        "epochs": epochs,
        "random_state": seed,
    }
