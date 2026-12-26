"""Training and explicit subject-disjoint evaluation for PyTorch MethodAtoms."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from fnirs_flow.execution.operation_contracts import (
    CallableOperationHandler,
    OperationContext,
    OperationSpec,
    resolve_observations,
)
from fnirs_flow.execution.scientific_handlers import (
    DEEP_LEARNING_OPERATIONS as DEEP_LEARNING_OPERATIONS,
)
from fnirs_flow.execution.scientific_inference import positive_count, positive_float32_parameter, random_seed


def _features(value: Any, op: str) -> np.ndarray:
    with np.errstate(over="ignore"):
        x = np.asarray(value, dtype=np.float32)
    if x.ndim == 2 and op != "2d_cnn_classification":
        x = x[:, None, :]
    dimensions = 4 if op == "2d_cnn_classification" else 3
    if x.ndim != dimensions or not x.size or not np.isfinite(x).all():
        axes = "observations × channels × height × width" if dimensions == 4 else "observations × channels × time"
        raise ValueError(f"{op} requires a finite tensor shaped {axes}.")
    return x


def _labels(value: Any, count: int) -> np.ndarray:
    labels = np.asarray(value)
    if labels.ndim != 1 or len(labels) != count or labels.dtype.kind not in "biufUS":
        raise ValueError("Provide one class label per observation.")
    if (labels.dtype.kind in "iuf" and not np.isfinite(labels).all()) or (
        labels.dtype.kind in "US" and np.any(np.char.strip(labels) == "")
    ):
        raise ValueError("Class labels must be finite or nonempty.")
    from fnirs_flow.analysis.group_identity import checked_groups

    return checked_groups(value, count)


def _classifier(
    op: str,
    torch: Any,
    nn: Any,
    channels: int,
    hidden: int,
    classes: int,
    heads: int,
    samples: int,
    parameters: dict[str, Any],
) -> Any:
    if op in {"eegnet_classification", "shallow_convnet_classification"}:
        from fnirs_flow.execution.temporal_classifiers import spatial_temporal_classifier

        return spatial_temporal_classifier(op, nn, channels, samples, classes, parameters)
    front = nn.Identity()
    if op in {"cnn_lstm_hybrid_classification", "cnn_transformer_hybrid_classification"}:
        filters = positive_count(parameters.get("cnn_filters", hidden), name="cnn_filters")
        kernel = positive_count(parameters.get("cnn_kernel", 3), name="cnn_kernel")
        if kernel % 2 == 0:
            raise ValueError("cnn_kernel must be odd to preserve the observation time axis.")
        front = nn.Sequential(nn.Conv1d(channels, filters, kernel, padding=kernel // 2), nn.ReLU())
        channels = filters
    if op in {
        "lstm",
        "lstm_classification",
        "gru_classification",
        "bidirectional_lstm_classification",
        "cnn_lstm_hybrid_classification",
    }:
        directional = op == "bidirectional_lstm_classification"

        class RecurrentClassifier(nn.Module):
            def __init__(self) -> None:
                super().__init__()
                recurrent = nn.GRU if "gru" in op else nn.LSTM
                self.front = front
                self.rnn = recurrent(channels, hidden, batch_first=True, bidirectional=directional)
                self.fc = nn.Linear(hidden * (2 if directional else 1), classes)

            def forward(self, batch: Any) -> Any:
                _, state = self.rnn(self.front(batch).transpose(1, 2))
                if isinstance(state, tuple):
                    state = state[0]
                embedding = torch.cat([state[-2], state[-1]], dim=-1) if directional else state[-1]
                return self.fc(embedding)

        return RecurrentClassifier()
    if op in {
        "transformer",
        "transformer_classification",
        "temporal_transformer_classification",
        "cnn_transformer_hybrid_classification",
    }:
        if channels % heads:
            raise ValueError("The number of heads must divide the number of input channels.")

        class TransformerClassifier(nn.Module):
            def __init__(self) -> None:
                super().__init__()
                self.front = front
                self.enc = nn.TransformerEncoderLayer(channels, heads, hidden, batch_first=True)
                self.fc = nn.Linear(channels, classes)

            def forward(self, batch: Any) -> Any:
                transposed = self.front(batch).transpose(1, 2)
                steps = torch.arange(transposed.shape[1], dtype=batch.dtype, device=batch.device)
                rates = torch.exp(
                    torch.arange(0, channels, 2, dtype=batch.dtype, device=batch.device)
                    * (-math.log(10000.0) / channels)
                )
                angle = steps[:, None] * rates[None, :]
                encoding = torch.empty((len(steps), channels), dtype=batch.dtype, device=batch.device)
                encoding[:, 0::2] = torch.sin(angle)
                encoding[:, 1::2] = torch.cos(angle[:, : channels // 2])
                return self.fc(self.enc(transposed + encoding).mean(1))

        return TransformerClassifier()
    if op == "2d_cnn_classification":
        return nn.Sequential(
            nn.Conv2d(channels, hidden, kernel_size=3, padding=1),
            nn.ReLU(),
            nn.AdaptiveAvgPool2d(1),
            nn.Flatten(),
            nn.Linear(hidden, classes),
        )
    if op in {"cnn", "1d_cnn_classification"}:
        return nn.Sequential(
            nn.Conv1d(channels, hidden, kernel_size=3, padding=1),
            nn.ReLU(),
            nn.AdaptiveAvgPool1d(1),
            nn.Flatten(),
            nn.Linear(hidden, classes),
        )
    raise ValueError(f"No verified classifier architecture is available for {op}.")


def _execute(operation: str, context: OperationContext) -> dict[str, Any]:
    p = {key: value for key, value in context.parameters.items() if not key.startswith("_")}
    inputs = context.parameters.get("_inputs", {})
    x = _features(inputs.get("features", p.get("X", resolve_observations(context))), operation)
    evaluation: np.ndarray | None
    if operation == "dl_short_channel_prediction":
        from fnirs_flow.execution.short_channel_prediction import fit_short_channel_predictor

        evaluation = _features(p.get("X_test"), operation)
        _validate_holdout(x, evaluation, p)
        return fit_short_channel_predictor(x, evaluation, p)
    if operation == "vae_representation":
        from fnirs_flow.execution.variational_encoder import fit_variational_encoder

        if "test_groups" in p and "X_test" not in p:
            raise ValueError("VAE evaluation requires both holdout features and subject identities.")
        evaluation = _features(p["X_test"], operation) if "X_test" in p else None
        if evaluation is not None:
            _validate_holdout(x, evaluation, p)
        return fit_variational_encoder(x, evaluation, p)
    y = _labels(inputs.get("labels", p.get("y")), len(x))
    classes, encoded = np.unique(y, return_inverse=True)
    if len(classes) < 2:
        raise ValueError("Training requires at least two classes.")
    if operation == "transfer_learning":
        from fnirs_flow.execution.transfer_features import transfer_frozen_features

        evaluation = _features(p.get("X_test"), operation)
        actual = _labels(p.get("y_test"), len(evaluation))
        _validate_holdout(x, evaluation, p)
        if not np.isin(actual, classes).all():
            raise ValueError("The holdout classes must match the target training labels.")
        return transfer_frozen_features(x, evaluation, y, actual, p)
    epochs = positive_count(p.get("epochs", 1), name="epochs")
    hidden = positive_count(p.get("hidden_size", 16), name="hidden_size")
    heads = positive_count(p.get("n_heads", 1), name="n_heads")
    batch_size = positive_count(p.get("batch_size", 16), name="batch_size")
    seed = random_seed(p.get("random_state", 0))
    learning_rate = positive_float32_parameter(p.get("learning_rate", 1e-3), name="learning_rate")

    evaluate = any(key in p for key in ("X_test", "y_test", "test_groups"))
    evaluation_x, evaluation_y = x, y
    if evaluate:
        evaluation_x = _features(p.get("X_test"), operation)
        evaluation_y = _labels(p.get("y_test"), len(evaluation_x))
        _validate_holdout(x, evaluation_x, p)
        if not np.isin(evaluation_y, classes).all():
            raise ValueError("Evaluation input and classes must match the training contract.")

    try:
        import torch
        from torch import nn
        from torch.utils.data import DataLoader, TensorDataset
    except ImportError:
        raise ImportError("Deep-learning MethodAtoms require fnirs-flow[deep-learning]") from None

    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        model = _classifier(operation, torch, nn, x.shape[1], hidden, len(classes), heads, x.shape[-1], p)
        dataset = TensorDataset(torch.tensor(x), torch.tensor(encoded, dtype=torch.long))
        loader = DataLoader(dataset, batch_size=batch_size, shuffle=True, generator=torch.Generator().manual_seed(seed))
        optimizer = torch.optim.Adam(model.parameters(), lr=learning_rate)
        model.train()
        for _ in range(epochs):
            epoch_loss = 0.0
            for bx, by in loader:
                optimizer.zero_grad()
                loss = nn.functional.cross_entropy(model(bx), by)
                if not torch.isfinite(loss):
                    raise ValueError("Training loss must be finite.")
                loss.backward()
                optimizer.step()
                epoch_loss += float(loss.detach()) * len(bx)
        model.eval()
        with torch.no_grad():
            probabilities = model(torch.tensor(evaluation_x)).softmax(dim=1).numpy()
            if not np.isfinite(probabilities).all():
                raise ValueError("Evaluation probabilities must be finite.")
            predictions = classes[probabilities.argmax(axis=1)]

    metric = float(np.mean(predictions == evaluation_y))
    return {
        "model": operation,
        "loss": epoch_loss / len(x),
        "predictions": predictions,
        "probabilities": probabilities,
        "prediction_scope": "subject_disjoint_holdout" if evaluate else "training",
        "holdout_accuracy" if evaluate else "train_accuracy": metric,
        "classes": classes.tolist(),
        "random_state": seed,
        "epochs": epochs,
    }


def _validate_holdout(training: np.ndarray, evaluation: np.ndarray, parameters: dict[str, Any]) -> None:
    from hashlib import sha256

    from fnirs_flow.execution.scientific_ml import subject_identity_keys

    train_groups = subject_identity_keys(parameters.get("groups"), len(training))
    test_groups = subject_identity_keys(parameters.get("test_groups"), len(evaluation))
    if train_groups & test_groups:
        raise ValueError("Model evaluation requires disjoint train and test subjects.")
    if evaluation.shape[1:] != training.shape[1:]:
        raise ValueError("Evaluation tensor dimensions must match the training contract.")
    def signature(sample: np.ndarray) -> bytes:
        return sha256(np.where(sample == 0, 0, sample).tobytes()).digest()

    train_digests = {signature(sample) for sample in training}
    if any(signature(sample) in train_digests for sample in evaluation):
        raise ValueError("Model evaluation cannot reuse identical training observations.")


def deep_learning_handler_factory(spec: OperationSpec) -> CallableOperationHandler:
    return CallableOperationHandler(spec, lambda context: _execute(spec.operation_id, context))
