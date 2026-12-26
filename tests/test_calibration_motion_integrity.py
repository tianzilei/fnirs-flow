from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import domain_adaptation as coral
from fnirs_flow.execution.mara_correction import mara_correct
from fnirs_flow.execution.network_inference_extensions import causal_morph


def adapt(**changes):
    params = dict(
        method="coral",
        source_features=[[-2.0], [-1.0], [1.0], [2.0]],
        source_labels=[0, 0, 1, 1],
        target_calibration=[[-4.0], [-3.0], [3.0], [4.0]],
        target_holdout=[[-6.0], [6.0]],
        source_subject_ids=list("abcd"),
        calibration_subject_ids=list("efgh"),
        holdout_subject_ids=list("ij"),
    )
    return coral.coral_adaptation(None, {**params, **changes})


def test_frozen_partition_labels_do_not_change_alignment_or_predictions():
    result = adapt()
    labeled = adapt(holdout_labels=[0, 1])
    assert "holdout_accuracy" not in result and labeled["holdout_accuracy"] == 1.0
    np.testing.assert_allclose(result["alignment_matrix"], [[np.sqrt((50 / 3 + 1e-6) / (10 / 3 + 1e-6))]])
    np.testing.assert_array_equal(result["predictions"], labeled["predictions"])


@pytest.mark.parametrize(
    "change,code",
    [
        (dict(method="other"), "CORAL"),
        (dict(target_calibration=[[1.0]]), "distinct"),
        (dict(target_holdout=[[10.0, 20.0]]), "distinct"),
        (dict(calibration_labels=[1] * 4), "unlabeled"),
        (dict(ridge=0), "positive"),
        (dict(target_holdout=[[-2.0], [6.0]]), "identical"),
        (dict(holdout_labels=[0, 2]), "Holdout"),
        (dict(holdout_subject_ids=["a", "j"]), "disjoint"),
        (dict(source_features=[[-2.0], [0.0], [1.0], [2.0]], target_holdout=[[-0.0], [6.0]]), "identical"),
        (dict(source_features=[[-1.0e250], [-1.0], [1.0], [2.0]]), "range"),
    ],
)
def test_calibration_exclusions(change, code):
    with pytest.raises(ValueError, match=code):
        adapt(**change)


def test_classifier_iteration_limit_cannot_be_accepted(monkeypatch):
    class Exhausted:
        def __init__(self, max_iter):
            self.max_iter = max_iter

        def fit(self, x, y):
            self.n_iter_ = np.array([self.max_iter])
            return self

    monkeypatch.setattr(coral, "LogisticRegression", Exhausted)
    with pytest.raises(ValueError, match="converge"):
        adapt()


def test_mara_input_guards():
    for x, rate, smooth in [(np.array([[np.nan]]), 1.0, 0.5), (np.ones((1, 8)), 0, 0.5), (np.ones((1, 8)), 1.0, 1.3)]:
        with pytest.raises(ValueError, match="MARA"):
            mara_correct(x, [], rate, smoothing=smooth)


def test_short_mara_anchors_and_clean_series():
    pytest.importorskip("csaps")
    mask = np.array([True, True, False, False, True, True])
    x = np.array([[7.0, 8.0, 2.0, 2.0, 12.0, 14.0], [5.0, 6.0, 9.0, 9.0, 8.0, 7.0]])
    np.testing.assert_allclose(mara_correct(x, mask, 20.0), [[2.0] * 6, [9.0] * 6])
    mixed = mara_correct(x, [mask, np.zeros_like(mask)], 20.0)
    np.testing.assert_array_equal(mixed[1], x[1])
    with pytest.raises(ValueError, match="at least two"):
        mara_correct(x, np.arange(6) == 1, 20.0)
    with pytest.raises(ValueError, match="time"):
        mara_correct(x, mask, 1.0e-310)


def test_causal_morph_near_linear_data_and_degenerate_synthetic_noise():
    x = np.arange(20.0)
    p = dict(
        node_names=["x", "y"],
        independent_samples=True,
        parent_graph=[[0, 0], [1, 0]],
        causal_order=[0, 1],
        random_state=8,
    )

    def morph(y):
        return causal_morph(SimpleNamespace(observations=np.c_[x, y], parameters=p))

    with pytest.raises(ValueError, match="Residual variance"):
        morph(x + 1.0e-10 * np.sin(x))
    y = x + np.sin(x)
    # Construct a parent that spans the seeded candidate residual.
    from scipy.stats import shapiro
    rng = np.random.RandomState(8)
    candidates = [rng.laplace(size=20), rng.uniform(-np.sqrt(3), np.sqrt(3), 20),
                  rng.exponential(size=20) - 1, rng.standard_t(3, size=20)]
    x = min((v - v.mean() for v in candidates), key=lambda v: shapiro(v).pvalue)
    rng.shuffle(x)
    with pytest.raises(ValueError, match="Orthogonalized"):
        morph(y)
