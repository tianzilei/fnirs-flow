"""Independent numerical checks for inference, channel transforms and evaluation."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy import stats

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.operations import create_default_registry


class Backend:
    backend_id = "mne_nirs"


@pytest.fixture(scope="module")
def registry():
    return create_default_registry()


def _run(registry, operation, value=None, **config):
    return registry.execute(operation, OperationContext(Backend(), value, config))


_ARTIFACT = np.array([[0.0, 0.0, 0.0, 8.0, 0.0, 0.0, 0.0, 0.0], [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0]])
_ANOVA = pd.DataFrame(
    {
        "response": [2.0, 4.0, 4.0, 7.0, 1.0, 4.0, 5.0, 9.0],
        "condition": [0, 1] * 4,
        "subject": np.repeat(np.arange(4), 2),
        "site": [0] * 4 + [1] * 4,
    }
)
_SUBJECTS = np.repeat(np.arange(6), 2)
_LABELS = np.repeat([0, 0, 1, 1, 0, 1], 2)
_FEATURES = np.column_stack(
    (
        np.tile([0.0, 0.2], 6) + _LABELS * 2,
        np.tile([0.0, 0.3], 6) + np.where(_SUBJECTS < 4, 0, _LABELS * 1000),
    )
)
_PCA_DATA = np.array([[0.0, 2.0, 4.0, 6.0], [1.01, 0.99, 0.99, 1.01]])
_OPS = (
    "artifact_detection",
    "block_rejection",
    "glm_with_drift",
    "site_covariate_glm",
    "laterality_index",
    "reliability_analysis",
    "mutual_information",
    "rls",
    "mni_registration",
    "roi_analysis",
    "granger",
    "post_hoc_games_howell",
    "post_hoc_tukey",
    "power_analysis",
    "repeated_measures_anova",
    "two_way_anova",
    "feature_selection",
    "pca_denoising",
    "time_series_augmentation",
    "nuisance_glm",
    "linear_mixed_effects_glm",
    "cbsi",
    "cbsi_correction",
    "normality_test",
    "levene_test",
    "kruskal_wallis",
    "friedman_test",
    "event_extraction",
    "precoloring",
    "logistic_regression",
    "site_level_qc",
    "batch_effect_diagnostics",
    "site_metadata_extraction",
)


def _granger_data():
    rng = np.random.default_rng(341)
    x = rng.normal(size=160)
    y = 0.15 * rng.normal(size=x.size)
    y[1:] += 0.7 * x[:-1]
    return [y, x]


def _location_data():
    rng = np.random.default_rng(64)
    subjects = np.repeat(np.arange(12), 8)
    x = np.tile(np.linspace(-1, 1, 8), 12)
    residuals = rng.normal(0, 0.22, len(x))
    y = 2 + 3 * x + rng.normal(0, 0.9, 12)[subjects] + residuals
    return y, x[:, None], subjects


@pytest.mark.parametrize("operation", _OPS)
def test_additional_science_reference(registry, operation):
    assert_science_extended_reference(registry, operation)


def assert_science_extended_reference(registry, operation):
    if operation == "artifact_detection":
        result = _run(registry, operation, _ARTIFACT, threshold=2)
        np.testing.assert_array_equal(result["artifact_mask"][0], np.arange(8) == 3)
        assert result["artifact_mask"][1].all()
    elif operation == "block_rejection":
        result = _run(registry, operation, _ARTIFACT, threshold=2, blocks=[[0, 4], [4, 8]])
        assert result["keep_mask"] == [False, True]
    elif operation == "laterality_index":
        result = _run(registry, operation, left=3.0, right=1.0)
        assert result["laterality_index"] == 0.5
    elif operation == "reliability_analysis":
        result = _run(registry, operation, [[1, 2, 3], [1, 2, 3]])
        assert result["cronbach_alpha"] == 1
    elif operation == "mutual_information":
        result = _run(registry, operation, [[0, 0, 1, 1], [0, 1, 0, 1]], bins=2)
        np.testing.assert_allclose(result, np.eye(2) * np.log(2))
    elif operation == "rls":
        result = _run(registry, operation, [[2.0, 2.0, 2.0, 2.0]], reference=[1.0] * 4, forgetting_factor=1)
        np.testing.assert_allclose(result, [[2, 1, 2 / 3, 0.5]])
    elif operation == "mni_registration":
        result = _run(
            registry,
            operation,
            [[0.0, 1.0, 2.0], [1.0, 2.0, 3.0]],
            affine=np.array([[2, 0, 0, 1], [0, 3, 0, -2], [0, 0, 1, 5], [0, 0, 0, 1]]),
        )
        np.testing.assert_array_equal(result["coordinates"], [[1, 1, 7], [3, 4, 8]])
    elif operation == "roi_analysis":
        result = _run(registry, operation, [[1, 2], [2, 3], [5, 6]], roi_mapping={"roi": [0, 2]})
        np.testing.assert_array_equal(result["roi"], [3, 4])
    elif operation == "granger":
        signals = _granger_data()
        result = _run(registry, operation, signals, max_lag=1)
        reverse = _run(registry, operation, signals[::-1], max_lag=1)
        assert result["lags"][0]["p_value"] < 0.001 and reverse["lags"][0]["p_value"] > 0.05
        assert result["direction"] == "channel_1_to_channel_0"
    elif operation in {"post_hoc_games_howell", "post_hoc_tukey"}:
        a = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
        b = np.array([4.0, 6.0, 8.0, 10.0, 12.0]) if operation.endswith("howell") else a + 6
        result = _run(registry, operation, np.r_[a, b], groups=["a"] * 5 + ["b"] * 5)
        if operation.endswith("howell"):
            comparison = result["comparisons"][0]
            reference = stats.ttest_ind(a, b, equal_var=False)
            assert comparison["p_adjusted"] == pytest.approx(reference.pvalue, rel=1e-8)
            assert comparison["mean_difference"] == 6
        else:
            reference = stats.tukey_hsd(a, b)
            assert result["table"][1][2] == 6
            assert result["table"][1][3] == pytest.approx(reference.pvalue[0, 1], abs=0.00005)
    elif operation == "power_analysis":
        result = _run(registry, operation, effect_size=0.5, alpha=0.05, n_observations=30, design="paired")
        limit = stats.t.ppf(0.975, 29)
        noncentrality = 0.5 * np.sqrt(30)
        assert result["power"] == pytest.approx(
            stats.nct.cdf(-limit, 29, noncentrality) + stats.nct.sf(limit, 29, noncentrality)
        )
    elif operation == "repeated_measures_anova":
        result = _run(
            registry, operation, _ANOVA, value_column="response", factor="condition", subject_column="subject"
        )
        contrasts = _ANOVA.response.to_numpy().reshape(-1, 2)
        paired = stats.ttest_rel(contrasts[:, 0], contrasts[:, 1])
        assert result["anova"]["F Value"]["factor"] == pytest.approx(paired.statistic**2)
    elif operation == "two_way_anova":
        result = _run(registry, operation, _ANOVA, value_column="response", factor="condition", second_factor="site")
        assert set(result["anova"]["F"]) == {"C(factor)", "C(second)", "C(factor):C(second)", "Residual"}
        assert result["anova"]["F"]["C(factor)"] == pytest.approx(18 / (27 / 4))
    elif operation == "feature_selection":
        result = _run(registry, operation, _FEATURES, y=_LABELS, groups=_SUBJECTS, train_groups=[0, 1, 2, 3], k=1)
        assert result["selected_indices"] == [0] and result["train_groups"] == [0, 1, 2, 3]
    elif operation == "pca_denoising":
        result = _run(registry, operation, _PCA_DATA, n_components=1)
        np.testing.assert_allclose(result, [_PCA_DATA[0], np.ones(4)], atol=1e-12)
    elif operation == "time_series_augmentation":
        expected = _PCA_DATA + np.random.default_rng(21).normal(0, 0.1 * _PCA_DATA.std(), _PCA_DATA.shape)
        result = _run(registry, operation, _PCA_DATA, noise_std=0.1, random_state=21)
        np.testing.assert_array_equal(result, expected)
    elif operation == "linear_mixed_effects_glm":
        y, x, subjects = _location_data()
        result = _run(registry, operation, y, X=x, groups=subjects)
        centered_y = y.reshape(-1, 8) - y.reshape(-1, 8).mean(axis=1, keepdims=True)
        slope = np.dot(centered_y.ravel(), x[:, 0]) / np.sum(x**2)
        assert result["params"][1] == pytest.approx(slope)
    elif operation in {"cbsi", "cbsi_correction"}:
        result = _run(registry, operation, [[-1.0, 0.0, 1.0], [2.0, 0.0, -2.0]], chromophores=["hbo", "hbr"])
        np.testing.assert_array_equal(result, [[-1, 0, 1], [2, 0, -2]])
    elif operation == "normality_test":
        assert _run(registry, operation, [-1.0, 0.0, 1.0])["statistic"] == pytest.approx(1)
    elif operation == "levene_test":
        result = _run(registry, operation, [0.0, 1.0, 2.0, 0.0, 3.0, 6.0], groups=[0, 0, 0, 1, 1, 1])
        assert result["statistic"] == pytest.approx(1.6)
    elif operation == "kruskal_wallis":
        result = _run(registry, operation, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0], groups=[0, 0, 0, 1, 1, 1])
        assert result["statistic"] == pytest.approx(27 / 7)
    elif operation == "friedman_test":
        ids = [11, 12, 13, 14, 14, 13, 12, 11, 11, 13, 14, 12]
        labels = np.repeat([0, 1, 2], 4)
        responses = np.asarray(ids) * 10.0 + labels
        result = _run(registry, operation, responses, groups=labels, subject_ids=ids)
        assert result["statistic"] == pytest.approx(8)
    elif operation == "event_extraction":
        value = pd.DataFrame({"onset": ["-0.5", "2"], "duration": ["0", "1.5"], "trial_type": ["a", "b"]})
        assert _run(registry, operation, events=value) == [
            {"onset": -0.5, "duration": 0.0, "trial_type": "a"},
            {"onset": 2.0, "duration": 1.5, "trial_type": "b"},
        ]
    elif operation == "precoloring":
        impulse = np.eye(11)[5]
        weights = np.exp(-(np.arange(-4.0, 5.0) ** 2) / 2)
        expected = np.r_[0.0, weights / weights.sum(), 0.0]
        np.testing.assert_allclose(_run(registry, operation, impulse, sigma=1), expected)
    elif operation == "logistic_regression":
        result = _run(registry, operation, [0, 0, 0, 1, 0, 1, 1, 1], X=np.repeat([-1.0, 1.0], 4)[:, None])
        np.testing.assert_allclose(result["params"], [0.0, np.log(3)], atol=1e-10)
    elif operation in {"site_level_qc", "batch_effect_diagnostics"}:
        result = _run(registry, operation, [[1.0, 2.0, 4.0], [0.0, 4.0, 8.0]], site=["A", "B", "A"])
        assert result == {"A": {"mean": [2.5, 4.0], "n": 2}, "B": {"mean": [2.0, 4.0], "n": 1}}
    elif operation == "site_metadata_extraction":
        result = _run(registry, operation, site=["A", "B", "B"])
        assert result == {"sites": ["A", "B"], "counts": {"A": 1, "B": 2}}
    else:
        x = np.tile([0.0, 1.0], 8)
        drift = np.linspace(-1, 1, len(x))
        site = np.repeat(["A", "B"], 8)
        config = {"X": x[:, None]}
        y = 1 + 2 * x
        if operation == "site_covariate_glm":
            y += (site == "B") * 3
            config["site"] = site
        elif operation == "glm_with_drift":
            y += drift * 3
            config["drift_order"] = 1
        result = _run(registry, operation, y, **config)
        np.testing.assert_allclose(result["params"], [1, 2] if operation == "nuisance_glm" else [1, 2, 3])


@pytest.mark.parametrize("operation", _OPS)
def test_additional_science_rejects(registry, operation):
    invalid = {
        "artifact_detection": (_ARTIFACT, {"threshold": np.inf}),
        "block_rejection": (_ARTIFACT, {"blocks": [[0, 5], [4, 8]]}),
        "laterality_index": (None, {"left": 0, "right": 0}),
        "reliability_analysis": ([[1, 1, 1], [1, 1, 1]], {}),
        "mutual_information": ([[0, 0, 0], [0, 1, 0]], {}),
        "rls": ([[2.0, 2.0, 2.0, 2.0]], {"reference": [1.0, 1.0]}),
        "mni_registration": ([[0.0, 1.0, 2.0]], {"affine": np.ones((4, 4))}),
        "roi_analysis": ([[1.0, 2.0], [2.0, 3.0]], {"roi_mapping": {"roi": [-1]}}),
        "granger": (_granger_data(), {"max_lag": 80}),
        "post_hoc_games_howell": ([1, 2, 3], {"groups": ["a", "a", "b"]}),
        "post_hoc_tukey": ([1, 2, 3], {"groups": ["a", "a"]}),
        "power_analysis": (None, {"effect_size": 0.5, "n_observations": 30, "design": "random"}),
        "repeated_measures_anova": (
            _ANOVA.iloc[:-1],
            {"value_column": "response", "factor": "condition", "subject_column": "subject"},
        ),
        "two_way_anova": (
            _ANOVA[_ANOVA.site == 0],
            {"value_column": "response", "factor": "condition", "second_factor": "site"},
        ),
        "feature_selection": (_FEATURES, {"y": _LABELS, "groups": _SUBJECTS, "train_groups": list(range(6)), "k": 1}),
        "pca_denoising": (_PCA_DATA, {"n_components": 3}),
        "time_series_augmentation": (_PCA_DATA, {"noise_std": -1}),
        "nuisance_glm": (np.arange(6), {"X": np.tile(np.arange(6)[:, None], (1, 2))}),
        "site_covariate_glm": (np.arange(6), {"X": np.arange(6)[:, None], "site": [0] * 6}),
        "glm_with_drift": (np.arange(6), {"X": np.arange(6)[:, None], "drift_order": 4}),
        "linear_mixed_effects_glm": (np.arange(6), {"X": np.arange(6)[:, None], "groups": [0, 1, 2, 3, 4, 5]}),
        "cbsi": ([[-1.0, 0.0, 1.0], [2.0, 0.0, -2.0]], {"chromophores": ["hbr", "hbo"]}),
        "cbsi_correction": ([[-1.0, 0.0, 1.0], [2.0, 0.0, -2.0]], {"chromophores": ["hbo", "hbo"]}),
        "normality_test": ([1.0, 1.0, 1.0], {}),
        "levene_test": ([1.0, 2.0, 3.0], {"groups": [0, 0, 1]}),
        "kruskal_wallis": ([1.0, 2.0, 3.0, 4.0], {"groups": [0, 0, 0, 0]}),
        "friedman_test": (
            [1, 2, 1, 3, 1, 4],
            {"groups": [1, 1, 2, 2, 3, 3], "subject_ids": [1, 2, 1, 2, 3, 3]},
        ),
        "event_extraction": (None, {"events": pd.DataFrame({"onset": [1], "duration": [-1]})}),
        "precoloring": ([0.0, 1.0, 0.0], {"sigma": 0}),
        "logistic_regression": ([0, 1, 2, 1, 0, 2], {"X": np.arange(6)[:, None]}),
        "site_level_qc": ([1.0, 2.0, np.nan], {"site": ["A", "A", "B"]}),
        "batch_effect_diagnostics": ([1.0, 2.0, 3.0], {"site": ["A", "B"]}),
        "site_metadata_extraction": (None, {"site": ["A", ""]}),
    }
    value, params = invalid[operation]
    with pytest.raises(ValueError):
        _run(registry, operation, value, **params)
