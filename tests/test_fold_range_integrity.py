import numpy as np
import pytest

from fnirs_flow.processed_hb.ml import _apply_transform, _fit_transform, nested_grouped_regression
from fnirs_flow.processed_hb.vas import run_continuous_vas_models
from tests.test_vas_paired_inference import inputs


def test_extreme_fold_transform_supports_replay_and_rejects_unrepresentable_scale():
    largest = np.finfo(float).max
    with pytest.raises(ValueError, match="feature scale"):
        _fit_transform(np.array([[largest], [-largest], [0.0]]), np.arange(2), np.array([2]))
    x = np.array([[largest / 2], [largest * 0.75], [largest], [-largest]])
    _, held, p = _fit_transform(x, np.arange(3), np.array([3]))
    np.testing.assert_allclose(held, [[-7.0]])
    np.testing.assert_array_equal(held, _apply_transform(x[3:], p))
    with pytest.raises(ValueError, match="standardized"):
        _apply_transform(np.array([[-largest]]), dict(mean=[largest], scale=[1.0], median=[0.0]))


def test_fold_mean_preserves_small_signal_beside_large_terms():
    x = np.array([[1e16], [1.0], [-1e16], [0.0]])
    _, _, p = _fit_transform(x, np.arange(3), np.array([3]))
    assert p["mean"][0] == pytest.approx(1 / 3)


def test_scale_targets_and_errors_do_not_overflow_inner_aggregate():
    x = np.zeros((4, 1))
    y = np.array([1.0, 1.0, -1.0, -1.0])
    kwargs = dict(groups=list("abcd"), inner_folds=3, alphas=[1.0])
    base = nested_grouped_regression(x, y, **kwargs)
    large = nested_grouped_regression(x, y * 8e307, **kwargs)
    for k in ["mae", "subject_weighted_mae", "predictions"]:
        np.testing.assert_allclose(large[k] / 8e307, base[k])
    with pytest.raises(ValueError, match="validation error"):
        nested_grouped_regression(x, y * 1.4e308, **kwargs)


def test_predictive_physiology_passes_gain_threshold_only_with_paired_evidence():
    data = inputs()
    data.update(
        physiology_features=data["vas"][:, :, None].copy(),
        static_features=np.ones((6, 1)),
        n_permutations=1023,
        gain_alpha=0.15,
        minimum_gain_mae=0.1,
    )
    result = run_continuous_vas_models(**data)
    gain = result["comparisons"]["M3_vs_M0-static"]
    assert gain["permutation"]["observed_delta_mae"] < -0.1
    assert gain["permutation"]["p_value"] < 0.15
    assert gain["conclusion"] == "gain_supported"


def test_representable_mean_even_when_one_error_exceeds_float_range():
    from fnirs_flow.processed_hb.ml import _mae, _ridge_fit

    assert _mae(np.array([1e308, 0.0]), np.array([-1e308, 0.0])) == pytest.approx(1e308)
    with pytest.raises(ValueError, match="coefficients"):
        _ridge_fit(np.array([[1.0, -0.1], [1.0, 0.1]]), np.array([-1e308, 1e308]), 0)
