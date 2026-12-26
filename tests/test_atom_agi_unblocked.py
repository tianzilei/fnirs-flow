"""Independent references and actual compilation for newly executable Atoms."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.data_paths import DATA_ROOT
from tests.reference_probe import CompiledProbe
from tests.test_atom_agi_learning import Backend, assert_learning_reference

_OPS = ("kalman", "network_based_statistic", "combat_harmonization", "iss_reader", "bayes_factor")
_TEMPLATES = {
    "atom_bayes_factor": "bayes_factor",
    "kalman_filter": "kalman",
    "atom_network_based_statistic": "network_based_statistic",
    "combat_harmonization": "combat_harmonization",
    "atom_combat_harmonization": "combat_harmonization",
    "iss_reader": "iss_reader",
    "atom_cnn_lstm_hybrid": "cnn_lstm_hybrid_classification",
    "atom_cnn_transformer_hybrid": "cnn_transformer_hybrid_classification",
    "atom_eegnet": "eegnet_classification",
    "atom_shallow_convnet": "shallow_convnet_classification",
    "atom_vae": "vae_representation",
}


def _networks():
    edge = np.array([-2.2, -2.0, -1.8, 1.8, 2.0, 2.2])
    network = np.zeros((len(edge), 5, 5))
    for a, b in ((0, 1), (1, 2), (3, 4)):
        network[:, a, b] = network[:, b, a] = edge
    config = {
        "subject_ids": list(range(6)),
        "groups": ["a"] * 3 + ["b"] * 3,
        "threshold": 4.0,
        "n_permutations": 20,
        "exact": True,
    }
    return network, config


def _combat_inputs():
    root = DATA_ROOT / "References/ComBatHarmonization/Testing"
    if not (root / "inputData/testdata.csv").is_file():
        pytest.skip("Official ComBat validation data unavailable.")
    ids = [f"p{i}" for i in range(10)]
    data = np.loadtxt(root / "inputData/testdata.csv", delimiter=",", skiprows=1).T
    metadata = [{"participant_id": pid, "site": str(i // 5), "gender": str(i % 2)} for i, pid in enumerate(ids)]
    config = {
        "metadata": metadata[::-1],
        "subject_ids": ids,
        "categorical_covariates": ["gender"],
        "fit_scope": "descriptive_cohort",
    }
    return data, config, root


def _boxy_inputs():
    root = os.environ.get("FNIRS_BOXY_REFERENCE_DIR")
    if not root or not (Path(root) / "ppod.mat").is_file():
        pytest.skip("Set FNIRS_BOXY_REFERENCE_DIR to the published BOXY and pPOD validation recordings.")
    return Path(root)


def _assert_reference(execute, operation):
    if operation == "kalman":
        data = np.array([[2.0, 3.0, 0.0, 4.0], [0.0, -1.0, 2.0, 0.0]])
        q, r, p0, mean = 0.2, 0.5, 0.8, 1.0
        actual = execute(operation, data, process_noise=q, measurement_noise=r, initial_variance=p0, initial_mean=mean)
        clock = np.arange(data.shape[1])
        prior = p0 + q * np.minimum.outer(clock, clock)
        expected = np.column_stack(
            [
                mean + (data[:, :i] - mean) @ np.linalg.solve(prior[:i, :i] + r * np.eye(i), prior[:i, i - 1])
                for i in range(1, len(clock) + 1)
            ]
        )
        np.testing.assert_allclose(actual, expected, atol=1e-12)
    elif operation == "network_based_statistic":
        data, config = _networks()
        result = execute(operation, data, **config)
        assert [(item["edges"], item["p_value"]) for item in result["components"]] == [
            ([[0, 1], [1, 2]], 0.1),
            ([[3, 4]], 0.1),
        ]
        assert result["null_max_extent"].count(2) == 2
        assert result["permutation_count"] == 20
    elif operation == "combat_harmonization":
        pytest.importorskip("neuroCombat")
        data, config, root = _combat_inputs()
        result = execute(operation, data, **config)
        expected = np.loadtxt(
            root / "outputData/testdata_combat_parametric_adjusted_r.csv", delimiter=",", skiprows=1
        ).T
        np.testing.assert_allclose(result["harmonized_data"], expected, atol=1e-6, rtol=1e-6)
        assert result["subject_ids"] == config["subject_ids"] and result["protected_covariates"] == ["gender"]
    elif operation == "iss_reader":
        from scipy.io import loadmat

        root = _boxy_inputs()
        actual = execute(operation, filepath=str(root / "recording.txt"))
        independently_decoded = loadmat(root / "ppod.mat")
        assert actual.info["sfreq"] == 62.5
        for key, kind in (("ac", "fnirs_fd_ac_amplitude"), ("dc", "fnirs_cw_amplitude"), ("ph", "fnirs_fd_phase")):
            samples = actual.get_data(picks=kind)
            if key == "ph":
                samples = np.rad2deg(samples)
            np.testing.assert_allclose(samples, independently_decoded[key].T, atol=1e-8)
    elif operation == "bayes_factor":
        from scipy.integrate import quad
        from scipy.stats import cauchy, nct, t, ttest_1samp

        samples = np.array([.4, .7, 1.1, .5, .9, .8, .2])
        scale, null_mean = .707106781, .3
        result = execute(operation, samples, prior_scale=scale, null_mean=null_mean)
        statistic = ttest_1samp(samples, null_mean).statistic
        # Independent non-central t mixture over the standardized effect, not the variance mixing density.
        marginal = quad(lambda effect: nct.pdf(statistic, len(samples) - 1, np.sqrt(len(samples)) * effect)
                        * cauchy.pdf(effect, scale=scale), -10, 10, epsabs=1e-11)[0]
        assert result["bayes_factor"] == pytest.approx(marginal / t.pdf(statistic, len(samples) - 1), rel=1e-8)
        assert result["direction"] == "BF10"


@pytest.mark.parametrize("operation", _OPS)
def test_unblocked_runtime_reference(operation):
    registry = create_default_registry()
    _assert_reference(
        lambda op, data=None, **config: registry.execute(op, OperationContext(Backend(), data, config)), operation
    )


@pytest.mark.parametrize("operation", _OPS)
def test_unblocked_runtime_rejects(operation, tmp_path):
    registry = create_default_registry()
    if operation == "kalman":
        raw, config, error = np.arange(4)[None, :], {"process_noise": -1.0, "measurement_noise": 1.0}, "noise variances"
    elif operation == "network_based_statistic":
        raw, config = _networks()
        config["subject_ids"] = [0, 1, 1, 3, 4, 5]
        error = "independent participant"
    elif operation == "combat_harmonization":
        raw, config, unused_root = _combat_inputs()
        for row in config["metadata"]:
            row["gender"] = row["site"]
        error = "independently estimable"
    elif operation == "bayes_factor":
        raw, config, error = [1., 2., 3.], {"prior_scale": 0.}, "positive Cauchy"
    else:
        with pytest.raises(FileNotFoundError):
            registry.execute(operation, OperationContext(Backend(), None, {"filepath": str(tmp_path / "missing.txt")}))
        return
    with pytest.raises(ValueError, match=error):
        registry.execute(operation, OperationContext(Backend(), raw, config))


@pytest.mark.parametrize("template_id", _TEMPLATES)
def test_unblocked_template_execution(template_id, tmp_path, monkeypatch):
    registry = create_default_registry()
    probe = CompiledProbe(template_id, (create_method_atom_library(), registry), tmp_path, monkeypatch)
    operation = _TEMPLATES[template_id]
    if operation in _OPS:
        _assert_reference(
            lambda op, data=None, **config: probe.execute(op, OperationContext(Backend(), data, config)), operation
        )
    else:
        assert_learning_reference(probe, operation)
