import numpy as np
import pytest

from fnirs_flow.execution.short_channel_prediction import fit_short_channel_predictor as predict
from fnirs_flow.execution.temporal_classifiers import spatial_temporal_classifier
from fnirs_flow.execution.transfer_features import transfer_frozen_features
from fnirs_flow.execution.variational_encoder import fit_variational_encoder as vae
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256


def arrays():
    train = np.arange(16, dtype=np.float32).reshape(4, 1, 4)
    return train, train[:2] + 100


@pytest.mark.parametrize("case", ["absent", "reference", "overlap", "channel", "kernel", "huge_kernel"])
def test_transfer_rejects_unverifiable_pretraining(case):
    x, t = arrays()
    contract = dict(sampling_rate_hz=10.0, channel_names=["a"], units="OD", window_samples=4)
    checkpoint = dict(
        architecture="conv1d_mean_relu",
        training_reference="r",
        source_subject_ids=["z"],
        signal_contract=contract,
        kernel=[[[1.0]]],
        bias=[0.0],
    )
    if case == "reference":
        checkpoint["training_reference"] = ""
    if case == "overlap":
        checkpoint["source_subject_ids"] = ["a"]
    if case == "channel":
        contract["channel_names"] = [""]
    if case == "kernel":
        checkpoint["kernel"] = []
    if case == "huge_kernel":
        checkpoint["kernel"] = [[[1.0e100]]]
    envelope = {"model": checkpoint, "sha256": canonical_json_sha256(checkpoint)}
    with pytest.raises(ValueError):
        transfer_frozen_features(
            x,
            t,
            np.array([0, 0, 1, 1]),
            np.array([0, 1]),
            dict(
                source_checkpoint=None if case == "absent" else envelope,
                groups=list("abcd"),
                test_groups=["i", "j"],
                signal_contract=contract,
            ),
        )


def options(x, t):
    return dict(
        short_channel_labels=["S1"],
        short_channel_distances_mm=[5.0],
        nuisance_train=x,
        nuisance_holdout=t,
        long_holdout=t,
        epochs=1,
    )


def test_training_parameters():
    x, t = arrays()
    for p in [dict(model_type="other"), dict(learning_rate=0.0)]:
        with pytest.raises(ValueError):
            predict(x, t, {**options(x, t), **p})
    for p in [dict(beta=-1.0), dict(latent_dim=4)]:
        with pytest.raises(ValueError):
            vae(x, t, p)


def test_temporal_model_parameters():
    torch = pytest.importorskip("torch")
    for op, p, error in [
        ("eegnet_classification", dict(dropout=1.0), "dropout"),
        ("eegnet_classification", {}, "EEGNet"),
        ("shallow_convnet_classification", {}, "ShallowConvNet"),
    ]:
        with pytest.raises(ValueError, match=error):
            spatial_temporal_classifier(op, torch.nn, 1, 8, 2, p)


def test_error_aggregation_and_training_scaling_across_float32_range():
    pytest.importorskip("torch")
    x, t = arrays()
    large = np.float32(2.0**81)
    parameters = options(x, t)
    parameters["nuisance_holdout"] = t * large
    fitted = predict(x, t, parameters)
    reference = np.square(fitted["predicted_scalp_signal"].astype(float) - t * large).mean()
    assert fitted["holdout_mse"] == pytest.approx(reference)
    base = vae(x, t, {"latent_dim": 2})
    scaled = vae(x * large, t * large, {"latent_dim": 2})
    np.testing.assert_allclose(scaled["latent_codes"], base["latent_codes"])
    assert scaled["reconstruction_loss"] / float(large) ** 2 == pytest.approx(base["reconstruction_loss"])


def test_nonfinite_inference_blocks_derivatives(monkeypatch):
    torch = pytest.importorskip("torch")
    original = torch.nn.Sequential.forward

    def corrupted(self, x):
        val = original(self, x)
        return val if torch.is_grad_enabled() else val * float("nan")

    monkeypatch.setattr(torch.nn.Sequential, "forward", corrupted)
    x, t = arrays()
    with pytest.raises(ValueError, match="finite"):
        predict(x, t, options(x, t))
    with pytest.raises(ValueError, match="finite"):
        vae(x, t, {"latent_dim": 2})
