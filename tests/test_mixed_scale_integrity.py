import numpy as np
import pytest

from fnirs_flow.execution.mixed_anova import mixed_anova


@pytest.fixture
def observations():
    pd = pytest.importorskip("pandas")
    return pd.DataFrame(
        dict(id=list("aabbccdd"), arm=list("AAAABBBB"), visit=[1, 2] * 4, y=[1.0, 3.0, 2.0, 6.0, 4.0, 5.0, 3.0, 10.0])
    )


def fit(data, correction="greenhouse_geisser"):
    return mixed_anova(
        data, subject_column="id", between_factor="arm", within_factor="visit", value_column="y", correction=correction
    )


@pytest.mark.parametrize("scale,offset", [(1, 0), (2.0**450, 0), (2.0**-450, 0), (1, 2.0**52)])
def test_balanced_manual_decomposition(observations, scale, offset):
    # Group means 3 and 5.5, within-subject differences 2,4,1,7.
    # The two residual mean squares are 4 and 5 respectively.
    result = fit(observations.assign(y=observations.y * scale + offset).sample(frac=1, random_state=33))
    assert result["epsilon"] == 1 and result["n_subjects"] == 4
    for effect, ss, f in [("between", 12.5, 3.125), ("within", 24.5, 4.9), ("interaction", 0.5, 0.1)]:
        assert result[effect]["sum_sq"] / scale**2 == pytest.approx(ss)
        assert result[effect]["f"] == pytest.approx(f)
        assert result[effect]["tested_df2"] == 2


def test_manual_design_contract_and_no_unused_categories(observations):
    pd = pytest.importorskip("pandas")
    d = observations
    for data, code in [
        (d.drop(columns=["y"]), "distinct"),
        (pd.concat([d, d[["y"]]], axis=1), "distinct"),
        (d.assign(id=" "), "complete"),
        (d.assign(y=np.inf), "finite"),
        (d.iloc[1:], "balanced"),
        (d.assign(y=2.0), "variance"),
        (d.assign(id="a"), "once"),
    ]:
        with pytest.raises(ValueError, match=code):
            fit(data)
    with pytest.raises(ValueError, match="correction"):
        fit(d, "invalid")
    categorical = d.assign(arm=pd.Categorical(d.arm, categories=["A", "B", "unused"]))
    assert fit(categorical, "none") == fit(d, "none")


@pytest.mark.parametrize("scale", [2.0**540, 2.0**-540])
def test_unrepresentable_sum_of_squares_is_not_reported_as_zero_or_infinity(observations, scale):
    with pytest.raises(ValueError, match="sum of squares"):
        fit(observations.assign(y=observations.y * scale))


def test_finite_response_but_unrepresentable_f_statistic(observations):
    y = [0.0, 1e-155, 0.0, -1e-155, 1.0, 1.0, 1.0, 1.0]
    with pytest.raises(ValueError, match="F statistic"):
        fit(observations.assign(y=y))
