"""Regression and adaptation fixtures with known latent signals or transforms."""

import numpy as np
import pytest

from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.reference_probe import CompiledProbe
from tests.test_atom_agi_learning import Backend


def _coral_case():
    source = np.array([[-3.0, -1.0], [-2.0, 1.0], [2.0, 1.0], [3.0, -1.0]])
    return source, {
        "method": "coral",
        "source_labels": [0, 0, 1, 1],
        "source_subject_ids": [0, 1, 2, 3],
        "target_calibration": source * [2.0, 0.5] + [12.0, -20.0],
        "calibration_subject_ids": [4, 5, 6, 7],
        "target_holdout": [[8.1, -20.2], [17.8, -19.7]],
        "holdout_subject_ids": [8, 9],
        "holdout_labels": [0, 1],
        "ridge": 1e-10,
    }


def _nuisance_case():
    rng = np.random.default_rng(58)
    training = rng.normal(size=(10, 2, 20))
    holdout = rng.normal(size=(4, 2, 20))
    nuisance = 1.2 * holdout[:, :1, :] - 0.8 * holdout[:, 1:, :]
    clean = 0.2 * np.sin(np.arange(20) / 4)[None, None, :]
    return training, {
        "X_test": holdout,
        "groups": list(range(len(training))),
        "test_groups": list(range(20, 24)),
        "nuisance_train": 1.2 * training[:, :1, :] - 0.8 * training[:, 1:, :],
        "nuisance_holdout": nuisance,
        "long_holdout": nuisance + clean,
        "short_channel_labels": ["S1_D1", "S2_D2"],
        "short_channel_distances_mm": [7.5, 8.0],
        "epochs": 360,
        "learning_rate": 0.03,
        "random_state": 9,
    }


def _transfer_case():
    rng = np.random.default_rng(82)
    source = rng.normal(size=(40, 1))
    pretrained = np.linalg.lstsq(source, np.column_stack([source[:, 0], -source[:, 0]]), rcond=None)[0].T
    signal_contract = {"sampling_rate_hz": 10, "window_samples": 16, "channel_names": ["S1_D1"], "units": "a.u."}
    model = {
        "architecture": "conv1d_mean_relu",
        "kernel": pretrained[:, :, None].tolist(),
        "bias": [0.0, 0.0],
        "source_subject_ids": [f"pretrain-{i}" for i in range(40)],
        "training_reference": "synthetic source least-squares convolution oracle",
        "signal_contract": signal_contract,
    }
    labels = np.array([0, 0, 1, 1])
    training = (2 * labels - 1)[:, None, None] + rng.normal(0, 0.1, size=(4, 1, 16))
    holdout = (2 * labels - 1)[:, None, None] + rng.normal(0, 0.1, size=(4, 1, 16))
    return training, {
        "source_checkpoint": {"model": model, "sha256": canonical_json_sha256(model)},
        "y": labels,
        "X_test": holdout,
        "y_test": labels,
        "groups": list(range(4)),
        "test_groups": list(range(4, 8)),
        "signal_contract": signal_contract.copy(),
    }


_CASES = {
    "domain_adaptation": _coral_case,
    "dl_short_channel_prediction": _nuisance_case,
    "transfer_learning": _transfer_case,
}
_TEMPLATES = {
    "atom_domain_adaptation": "domain_adaptation",
    "atom_dl_short_channel_regression": "dl_short_channel_prediction",
    "atom_transfer_learning": "transfer_learning",
}


def _reference(registry, operation):
    if operation != "domain_adaptation":
        torch = pytest.importorskip("torch")
        torch.set_num_threads(1)
    raw, p = _CASES[operation]()
    result = registry.execute(operation, OperationContext(Backend(), raw, p))
    if operation == "domain_adaptation":
        np.testing.assert_allclose(result["alignment_matrix"], np.diag([2, 0.5]), atol=1e-9)
        np.testing.assert_allclose(np.cov(result["adapted_features"].T), np.cov(p["target_calibration"].T), atol=1e-8)
        assert result["holdout_accuracy"] == 1.0
    elif operation == "dl_short_channel_prediction":
        prediction = result["predicted_scalp_signal"]
        np.testing.assert_allclose(result["corrected_data"], p["long_holdout"] - prediction, atol=1e-6)
        clean = p["long_holdout"] - p["nuisance_holdout"]
        assert np.mean((result["corrected_data"] - clean) ** 2) < 0.002
        assert result["holdout_mse"] == pytest.approx(np.mean((prediction - p["nuisance_holdout"]) ** 2), rel=1e-5)
        assert result["prediction_scope"] == "subject_disjoint_holdout"
    else:
        expected = (p["X_test"].mean(axis=(1, 2)) > 0).astype(int)
        np.testing.assert_array_equal(result["predictions"], expected)
        assert result["holdout_accuracy"] == 1.0 and result["adaptation_scope"] == "classifier_head_only"
        assert result["checkpoint_sha256"] == p["source_checkpoint"]["sha256"]
        assert result["provenance_status"] == "self_declared"


@pytest.mark.parametrize("operation", _CASES)
def test_adaptation_runtime_reference(operation):
    _reference(create_default_registry(), operation)


@pytest.mark.parametrize("operation", _CASES)
def test_adaptation_runtime_rejects(operation):
    raw, p = _CASES[operation]()
    if operation == "domain_adaptation":
        p["holdout_subject_ids"] = [4, 9]
        expected = "must be disjoint"
    elif operation == "dl_short_channel_prediction":
        p.pop("nuisance_train")
        expected = "nuisance_train"
    else:
        p["source_checkpoint"]["sha256"] = "0" * 64
        expected = "intact"
    with pytest.raises(ValueError, match=expected):
        create_default_registry().execute(operation, OperationContext(Backend(), raw, p))


@pytest.mark.parametrize("template_id", _TEMPLATES)
def test_adaptation_template_execution(template_id, tmp_path, monkeypatch):
    probe = CompiledProbe(template_id, (create_method_atom_library(), create_default_registry()), tmp_path, monkeypatch)
    _reference(probe, _TEMPLATES[template_id])


def test_adaptation_rejects_fractionally_encoded_subject_overlap():
    raw, p = _coral_case()
    p["calibration_subject_ids"] = [float(subject) for subject in p["source_subject_ids"]]
    with pytest.raises(ValueError, match="must be disjoint"):
        create_default_registry().execute("domain_adaptation", OperationContext(Backend(), raw, p))


def test_coral_requires_stable_covariance():
    raw, p = _coral_case()
    p["target_calibration"][:, 0] = 5.0
    with pytest.raises(ValueError, match="ill-conditioned"):
        create_default_registry().execute("domain_adaptation", OperationContext(Backend(), raw, p))


def test_transfer_rejects_a_mismatched_signal_contract():
    raw, p = _transfer_case()
    p["signal_contract"]["sampling_rate_hz"] = 50
    with pytest.raises(ValueError, match="signal contracts must match"):
        create_default_registry().execute("transfer_learning", OperationContext(Backend(), raw, p))


def test_nuisance_predictor_rejects_long_channels():
    raw, p = _nuisance_case()
    p["short_channel_distances_mm"] = [7.5, 30.]
    with pytest.raises(ValueError, match="short_channel_distances_mm"):
        create_default_registry().execute("dl_short_channel_prediction", OperationContext(Backend(), raw, p))
