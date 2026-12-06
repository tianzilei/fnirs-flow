"""Model fixtures with explicit training and subject-disjoint evaluation."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.execution.deep_learning_handlers import DEEP_LEARNING_OPERATIONS
from fnirs_flow.execution.operations import OperationContext, create_default_registry

_OPERATIONS = sorted(DEEP_LEARNING_OPERATIONS - {"dl_short_channel_prediction", "transfer_learning"})
RELEASED_CLASSIFIERS = (
    "cnn_lstm_hybrid_classification", "cnn_transformer_hybrid_classification",
    "eegnet_classification", "shallow_convnet_classification",
)


class Backend:
    backend_id = "mne_nirs"


@pytest.fixture(scope="module")
def registry():
    return create_default_registry()


def _parameters(operation):
    time = np.linspace(0, 2 * np.pi, 16)
    labels = np.repeat(["control", "task"], 4)
    signs = np.where(labels == "control", -1.0, 1.0)
    signal = np.stack([3 * signs[:, None] + 0.1 * np.sin(time), -3 * signs[:, None] + 0.1 * np.cos(time)], axis=1)
    if operation == "2d_cnn_classification":
        signal = np.repeat(signal[:, :, None, :], 3, axis=2)
    settings = {}
    if operation in RELEASED_CLASSIFIERS:
        rng = np.random.default_rng(43)
        time = np.linspace(0, 4 * np.pi, 48)

        def recordings(labels):
            gain = np.where(labels == "control", .3, 4.)
            wave = np.vstack([np.sin(time), np.cos(time)])
            return wave[None, :, :] * gain[:, None, None] + rng.normal(0, .15, (len(labels), 2, len(time)))

        signal = recordings(labels)
        settings = {"X_test": recordings(labels[[0, 1, 4, 5]]), "epochs": 48, "learning_rate": .015,
                    "dropout": 0., "filter_time": 5, "pool_time": 8, "kernel_size": 7}
    return {
        "y": labels.tolist(),
        "groups": list(range(8)),
        "X_test": signal[[0, 1, 4, 5]] + np.random.default_rng(71).normal(0, .03, (4, *signal.shape[1:])),
        "y_test": labels[[0, 1, 4, 5]].tolist(),
        "test_groups": [10, 11, 12, 13],
        "epochs": 12,
        "learning_rate": 0.05,
        "hidden_size": 8,
        "random_state": 4,
        **settings,
    }, signal


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_model_runtime_reference(registry, operation):
    assert_learning_reference(registry, operation)


def assert_learning_reference(registry, operation):
    torch = pytest.importorskip("torch")
    torch.set_num_threads(1)
    config, signal = _parameters(operation)
    out = registry.execute(operation, OperationContext(Backend(), signal, config))
    assert out["prediction_scope"] == "subject_disjoint_holdout"
    if operation == "vae_representation":
        assert out["latent_codes"].shape == (4, 4)
        assert out["reconstructed_data"].shape == config["X_test"].shape
        mu, log_var = out["latent_codes"], out["log_variance"]
        assert out["kl_divergence"] == pytest.approx(
            .5 * np.mean(np.sum(mu**2 + np.exp(log_var) - 1 - log_var, axis=1)), abs=1e-6,
        )
        assert out["reconstruction_loss"] == pytest.approx(
            np.mean((out["reconstructed_data"] - config["X_test"]) ** 2), rel=1e-6,
        )
        assert out["kl_divergence"] > 0
        return
    assert out["holdout_accuracy"] == 1
    assert np.isfinite(out["loss"])
    assert out["predictions"].tolist() == config["y_test"]
    assert out["random_state"] == 4


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_model_runtime_rejects(registry, operation):
    config, signal = _parameters(operation)
    config["test_groups"] = [0, 1, 2, 3]
    with pytest.raises(ValueError, match="disjoint"):
        registry.execute(operation, OperationContext(Backend(), signal, config))


def test_training_receipt_labels_training_accuracy(registry):
    torch = pytest.importorskip("torch")
    torch.set_num_threads(1)
    config, signal = _parameters("cnn")
    train = {key: config[key] for key in ("y", "epochs", "random_state")}
    first = registry.execute("cnn", OperationContext(Backend(), signal, train))
    second = registry.execute("cnn", OperationContext(Backend(), signal, train))
    assert first["prediction_scope"] == "training" and "train_accuracy" in first
    assert "accuracy" not in first and "holdout_accuracy" not in first
    assert first["loss"] == second["loss"]
    np.testing.assert_array_equal(first["predictions"], second["predictions"])


def test_holdout_rejects_copied_observations_with_new_subject_ids(registry):
    config, signals = _parameters("cnn")
    config["X_test"] = signals[[0, 1, 4, 5]].copy()
    with pytest.raises(ValueError, match="identical training observations"):
        registry.execute("cnn", OperationContext(Backend(), signals, config))
