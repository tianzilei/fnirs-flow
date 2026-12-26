from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import scientific_model_handlers as m
from tests.test_scientific_scale_contracts import _call


@pytest.mark.parametrize(
    "options", [dict(model_type="svm"), dict(split_strategy="random"), dict(split_strategy="stratified", groups=[1, 2])]
)
def test_classifier_policy(options):
    with pytest.raises(ValueError, match="classifier|stratified|subject_wise"):
        m.classify(_call("lda", **options))


def test_inversion_requires_spatial_evidence():
    with pytest.raises(ValueError, match="spatial_priors"):
        m.invert_dcm(_call("dcm", method="spm_deterministic"))


def select(scale=1.0, **changes):
    x = np.array([[1.0, 0.0], [2.0, 1.0], [1.0, 3.0], [2.0, 4.0], [0.0, 100.0]]) * scale
    params = dict(y=[0, 0, 1, 1, 1], groups=list("abcde"), train_groups=list("abcd"), k=1)
    return m.select_features(_call("select", x, **{**params, **changes}))


@pytest.mark.parametrize(
    "change,code",
    [(dict(method="custom"), "ANOVA"), (dict(k=3), "varying"), (dict(train_groups=["a", "c"]), "residual")],
)
def test_selection_guards(change, code):
    with pytest.raises(ValueError, match=code):
        select(**change)


@pytest.mark.parametrize("scale", [2.0**700, 2.0**-700, 1.0])
def test_exact_anova_feature_ranking_is_unit_independent(scale):
    result = select(scale)
    assert result["selected_indices"] == [1]
    np.testing.assert_allclose(result["scores"], [0.0, 18.0])
    assert result["perfect_separation_indices"] == []


def test_site_identity_and_cancellation():
    with pytest.raises(ValueError, match="at least one"):
        m.site_diagnostics(_call("site_metadata_extraction"))
    with pytest.raises(ValueError, match="batch/site"):
        m.site_diagnostics(_call("site", [[1.0, 2.0]]))
    assert m.site_diagnostics(_call("site_metadata_extraction", site=list("abb")))["counts"] == dict(a=1, b=2)
    result = m.site_diagnostics(_call("site", [1e16, 1.0, -1e16], site=["a"] * 3))
    assert result["a"]["mean"] == pytest.approx([1 / 3])


def test_mixed_design_and_convergence_contract(monkeypatch):
    import statsmodels.api as sm

    def fit(x):
        return m.fit_glm(
            _call(
                "linear_mixed_effects_glm",
                [1.0, 2.0, 3.0, 2.0, 4.0, 5.0],
                X=x,
                groups=list("aabbcc"),
                random_slope=True,
                random_intercept=False,
            )
        )

    with pytest.raises(ValueError, match="aligned"):
        fit([[1.0]])
    with pytest.raises(ValueError, match="varying"):
        fit(np.array([[1.0, 2.0], [1.0, 0.0], [2.0, 1.0], [1.0, 4.0], [3.0, 4.0], [4.0, 6.0]]))
    monkeypatch.setattr(sm.MixedLM, "fit", lambda self, **kw: SimpleNamespace(converged=False))
    with pytest.raises(ValueError, match="converge"):
        fit(np.arange(6.0)[:, None])


def test_permutation_importance_refuses_unseen_classes():
    with pytest.raises(ValueError, match="classes"):
        m.interpret_model(
            _call(
                "interpret",
                [[1.0], [2.0]],
                y=[1, 2],
                groups=["a", "b"],
                X_test=[[3.0], [4.0]],
                test_groups=["c", "d"],
                y_test=[1, 3],
            )
        )
