"""Known-result and failure fixtures for frequent and consequential methods."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.execution.operations import OperationContext, create_default_registry


class ScientificHost:
    backend_id = "mne_nirs"


@pytest.fixture(scope="module")
def operations():
    return create_default_registry()


def run(operations, operation, value=None, **config):
    return operations.execute(operation, OperationContext(ScientificHost(), value, config))


_X = np.array([-2.0, -1.0, 0.0, 1.0, 2.0])
_TIME = np.arange(512) / 16
_SIGNAL = np.sin(2 * np.pi * _TIME)
_PHASES = np.array([_SIGNAL, np.cos(2 * np.pi * _TIME)])
_STATS = {
    "descriptive_statistics": ([1.0, 2.0, 3.0], {}, "mean", 2.0),
    "one_sample_ttest": ([1.0, 2.0, 3.0, 4.0], {"popmean": 0}, "statistic", 2.5 / np.sqrt(5 / 12)),
    "independent_ttest": ([1.0, 3.0, 5.0, 7.0], {"groups": [0, 0, 1, 1]}, "statistic", -2 * np.sqrt(2)),
    "welch_ttest": ([1.0, 3.0, 5.0, 7.0], {"groups": [0, 0, 1, 1]}, "statistic", -2 * np.sqrt(2)),
    "paired_ttest": ([2.0, 5.0, 6.0], {"y": [1.0, 3.0, 3.0]}, "statistic", 2 * np.sqrt(3)),
    "one_way_anova": ([1.0, 3.0, 5.0, 7.0], {"groups": [0, 0, 1, 1]}, "statistic", 8.0),
    "mann_whitney_u": ([1.0, 2.0, 3.0, 4.0], {"groups": [0, 0, 1, 1]}, "statistic", 0.0),
    "wilcoxon_signed_rank": ([1.0, 2.0, 3.0], {}, "statistic", 0.0),
    "linear_regression": (_X, {"y": 3 * _X + 2}, "slope", 3.0),
    "point_biserial_correlation": ([0, 0, 1, 1], {"y": [1.0, 1.0, 2.0, 2.0]}, "statistic", 1.0),
    "cohens_d": (None, {"groups": [[1.0, 3.0], [5.0, 7.0]]}, "cohens_d", -2 * np.sqrt(2)),
    "effect_size_calculation": (None, {"groups": [[1.0, 3.0], [5.0, 7.0]]}, "cohens_d", -2 * np.sqrt(2)),
    "eta_squared": (None, {"groups": [[1.0, 3.0], [5.0, 7.0]]}, "eta_squared", 0.8),
    "group_comparison": (None, {"groups": [[1.0, 3.0], [5.0, 7.0]]}, "statistic", -2 * np.sqrt(2)),
    "feature_extraction": ([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], {}, "mean", [2.0, 5.0]),
}
_STATS_BAD = {
    name: (raw, config | ({"y": [1]} if "y" in config else {"groups": [[1]]}))
    for name, (raw, config, _, _) in _STATS.items()
}
for _name in ("descriptive_statistics", "one_sample_ttest", "feature_extraction", "wilcoxon_signed_rank"):
    _STATS_BAD[_name] = ([1.0, np.nan], {})
for _name in ("cohens_d", "effect_size_calculation", "eta_squared"):
    _STATS_BAD[_name] = (None, {"groups": [[1.0, 1.0], [1.0, 1.0]]})

_PLAIN_CONNECTIVITY = [
    "pearson",
    "correlation_analysis",
    "resting_connectivity",
    "plv",
    "coherence",
    "cross_correlation",
]
_CORRECTIONS = {
    "multiple_comparison_correction": [0.02, 0.04],
    "fdr_bh_correction": [0.02, 0.04],
    "fdr_by_correction": [0.03, 0.06],
    "bonferroni_correction": [0.02, 0.08],
}
_ML = [
    "svm",
    "lda",
    "decision_tree",
    "ml_model",
    "classification",
    "cross_validation",
    "subject_wise_cross_validation",
    "hyperparameter_optimization",
    "model_interpretability",
]
_EXTRA = [
    "fisher_z_transform",
    "permutation_test",
    "bootstrap_confidence_interval",
    "peak_spectral_power",
    "cluster_permutation_test",
    "spatiotemporal_cluster_test",
    "tfce_enhancement",
    "alff_falff",
    "detrending",
    "graph_theory",
    "graph_theory_metrics",
    "systemic_physiology_regression",
    "nuisance_regression",
    "dpf_calculation",
]
_OPERATION_IDS = [*_STATS, *_PLAIN_CONNECTIVITY, *_CORRECTIONS, *_ML, *_EXTRA]


def _classes():
    labels = np.repeat([0, 1, 0, 1, 0, 1, 0, 1], 3)
    groups = np.repeat(np.arange(8), 3)
    x = np.column_stack((3 * labels + np.tile([-0.1, 0, 0.1], 8), np.tile([0.1, 0.3, 0.6], 8)))
    return x, labels, groups


def _cluster_sample(spatiotemporal):
    rng = np.random.default_rng(42)
    shape = (12, 2, 5) if spatiotemporal else (12, 5)
    a, b = rng.normal(size=shape), rng.normal(size=shape)
    a[..., 1:3] += 5
    features = shape[1]
    adjacency = np.eye(features, k=1) + np.eye(features, k=-1)
    return [a, b], adjacency


@pytest.mark.parametrize("operation", _OPERATION_IDS)
def test_priority_runtime_reference(operations, operation):
    assert_science_reference(operations, operation)


def assert_science_reference(operations, operation):
    if operation in _STATS:
        value, config, key, expected = _STATS[operation]
        np.testing.assert_allclose(run(operations, operation, value, **config)[key], expected)
    elif operation in _CORRECTIONS:
        out = run(operations, operation, [0.01, 0.04], alpha=0.025)
        np.testing.assert_allclose(out["adjusted_p_values"], _CORRECTIONS[operation])
        assert out["reject"] == [_CORRECTIONS[operation][0] <= 0.025, False]
        assert out["n_tests"] == 2
    elif operation in {"pearson", "correlation_analysis", "resting_connectivity"}:
        out = run(operations, operation, [_X, -_X])
        np.testing.assert_allclose(out, [[1.0, -1.0], [-1.0, 1.0]])
    elif operation == "plv":
        out = run(operations, operation, _PHASES, prefiltered=True)
        np.testing.assert_allclose(out, np.ones((2, 2)))
    elif operation == "coherence":
        out = run(operations, operation, _PHASES, sfreq=16, nperseg=64, noverlap=32)
        freq, squared = out["coherence"]
        assert squared[np.argmin(abs(freq - 1))] == pytest.approx(1)
        assert freq[1] == 0.25 and out["sfreq_hz"] == 16
    elif operation == "cross_correlation":
        out = run(operations, operation, [_X, _X])
        assert out["lags"][out["correlation"].argmax()] == 0
        assert out["correlation"].max() == pytest.approx(1)
    elif operation == "fisher_z_transform":
        result = run(operations, operation, [0.0, 0.5, -0.5])
        np.testing.assert_allclose(result, [0.0, np.log(3) / 2, -np.log(3) / 2])
    elif operation == "permutation_test":
        values = [[1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 6.0, 8.0]]
        result = run(operations, operation, groups=values, design="paired", n_permutations=80, random_state=7)
        g = np.random.default_rng(7)
        b = sum(abs(np.dot(g.choice([-1, 1], size=4), [-1, -2, -3, -4]) / 4) >= 2.5 for _ in range(80))
        assert result["statistic"] == -2.5 and result["p_value"] == (b + 1) / 81
    elif operation == "bootstrap_confidence_interval":
        result = run(operations, operation, [0, 1, 2, 3], n_boot=1000, random_state=5)
        bootstrap = np.random.default_rng(5).choice([0, 1, 2, 3], size=(1000, 4)).mean(axis=1)
        np.testing.assert_allclose(result["ci"], np.quantile(bootstrap, [0.025, 0.975]))
        assert result["estimate"] == 1.5 and result["ci"][0] < result["ci"][1]
    elif operation == "peak_spectral_power":
        result = run(operations, operation, _SIGNAL, sfreq=16, fmin=0.9, fmax=1.1, nperseg=256)
        assert result["frequencies"][np.argmax(result["frequencies"])] == pytest.approx(1.0625)
        assert result["psp"] == pytest.approx(0.5)
        assert result["peak_psd"] == pytest.approx(16 / 3)
        assert result["band_power"] == pytest.approx(0.5)
    elif operation == "alff_falff":
        result = run(operations, operation, _SIGNAL, sfreq=16, fmin=0.9, fmax=1.1)
        assert result["falff"] == pytest.approx(1)
    elif operation in {"cluster_permutation_test", "spatiotemporal_cluster_test"}:
        pytest.importorskip("mne")
        groups, adjacency = _cluster_sample(operation.startswith("spatiotemporal"))
        result = run(operations, operation, groups=groups, adjacency=adjacency, cluster_threshold=3, n_permutations=64)
        significant = [
            coords for coords, p in zip(result["cluster_points"], result["cluster_p_values"], strict=True) if p < 0.05
        ]
        assert any({1, 2} <= {point[-1] for point in cluster} for cluster in significant)
        assert result["feature_axes"] == (["channel", "time"] if groups[0].ndim == 3 else ["feature"])
        assert result["statistic"].shape == groups[0].shape[1:] and result["null_size"] == 64
    elif operation == "tfce_enhancement":
        result = run(operations, operation, [2.0, 2.0, 0.0, 2.0, -2.0], E=1, H=0, step=0.1)
        np.testing.assert_allclose(result, [4.0, 4.0, 0.0, 2.0, -2.0], atol=1e-12)
    elif operation == "detrending":
        np.testing.assert_allclose(run(operations, operation, 4 * _X + 2), np.zeros(_X.size), atol=1e-12)
    elif operation in {"graph_theory", "graph_theory_metrics"}:
        out = run(operations, operation, [[1, 1, 0], [1, 1, 0.8], [0, 0.8, 1]])
        assert out["n_edges"] == 2 and out["density"] == pytest.approx(2 / 3)
    elif operation in {"systemic_physiology_regression", "nuisance_regression"}:
        value = np.array([[1.0, -2.0, 2.0, -2.0, 1.0]])
        out = run(operations, operation, value + 2 * _X + 4, nuisance=[_X])
        np.testing.assert_allclose(out, value, atol=1e-12)
    elif operation == "dpf_calculation":
        low = run(operations, operation, 30, wavelength_nm=690)
        high = run(operations, operation, 30, wavelength_nm=832)
        expected = 223.3 + 0.05624 * 30**0.8493 - 5.723e-7 * 690**3 + 0.001245 * 690**2 - 0.9025 * 690
        assert low["dpf"] == pytest.approx(expected)
        assert not np.isclose(low["dpf"], high["dpf"])
    else:
        x, y, groups = _classes()
        params = {"y": y, "groups": groups, "n_splits": 2}
        if operation == "model_interpretability":
            params.update(y=y[:12], groups=groups[:12], X_test=x[12:], y_test=y[12:], test_groups=groups[12:])
            out = run(operations, operation, x[:12], **params)
            assert out["evaluation"] == "subject_disjoint_holdout"
            assert out["feature_importance_mean"][0] > out["feature_importance_mean"][1]
            return
        result = run(operations, operation, x, **params)
        assert result["mean_score"] == 1 and result["validation_unit"] == "group"
        for fold in result["folds"]:
            assert set(fold["train_groups"]).isdisjoint(fold["test_groups"])
            for inner in fold.get("inner_folds", []):
                assert set(inner["validation_indices"] + inner["train_indices"]).isdisjoint(fold["test_indices"])
        if operation == "hyperparameter_optimization":
            assert all(fold["inner_folds"] for fold in result["folds"])


@pytest.mark.parametrize("operation", _OPERATION_IDS)
def test_priority_runtime_rejects(operations, operation):
    value, params = None, {}
    if operation in _STATS:
        value, params = _STATS_BAD[operation]
    elif operation in _CORRECTIONS:
        value = [-0.001, 0.02]
    elif operation in _PLAIN_CONNECTIVITY:
        value = [[1.0, 1.0, 1.0], [1.0, 2.0, 3.0]]
    elif operation == "fisher_z_transform":
        value = [1.01]
    elif operation == "permutation_test":
        params = {"groups": [[1.0, 2.0], [3.0, 4.0, 5.0]], "design": "paired"}
    elif operation == "bootstrap_confidence_interval":
        value, params = [1.0, 2.0], {"n_boot": 0}
    elif operation in {"peak_spectral_power", "alff_falff"}:
        value, params = _SIGNAL, {"sfreq": 16, "fmin": 0.1, "fmax": 9.0}
    elif operation in {"cluster_permutation_test", "spatiotemporal_cluster_test"}:
        pytest.importorskip("mne")
        groups, _ = _cluster_sample(operation.startswith("spatiotemporal"))
        params = {"groups": groups, "cluster_threshold": 3, "adjacency": np.eye(groups[0].shape[1] + 1)}
    elif operation == "tfce_enhancement":
        value, params = [1.0, 2.0], {"step": 0}
    elif operation == "detrending":
        value = [[1, np.nan, 3]]
    elif operation in {"graph_theory", "graph_theory_metrics"}:
        value = [[0.0, 0.1], [0.9, 0.0]]
    elif operation in {"systemic_physiology_regression", "nuisance_regression"}:
        value, params = [[1.0, 2.0, 3.0]], {"nuisance": [[1.0, 2.0]]}
    elif operation == "dpf_calculation":
        value, params = 30, {"wavelength_nm": 1000}
    elif operation == "model_interpretability":
        x, y, groups = _classes()
        value, params = x, {"y": y, "groups": groups, "X_test": x, "y_test": y, "test_groups": groups}
    else:
        x, y, groups = _classes()
        value, params = x, {"y": y, "groups": np.zeros_like(groups), "n_splits": 2}
    with pytest.raises(ValueError):
        run(operations, operation, value, **params)
