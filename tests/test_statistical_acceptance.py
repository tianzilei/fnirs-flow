from types import SimpleNamespace

import numpy as np
import pytest
from scipy import stats

from fnirs_flow.execution import scientific_statistics_handlers as s
from tests.test_scientific_scale_contracts import _call


def test_descriptive_and_feature_means_preserve_cancelled_components():
    x = np.array([1.0e16, 1.0, -1.0e16])
    assert s._stats("descriptive_statistics", x, {})["mean"] == pytest.approx(1 / 3)
    data = np.stack([x, [1.0e300, -1.0e300, 0.0]])
    result = s.describe_or_test(_call("feature_extraction", data))
    np.testing.assert_allclose(result["mean"], [1 / 3, 0.0])
    assert result["std"][1] / 1e300 == pytest.approx(np.sqrt(2 / 3))


def test_one_sample_location_and_two_group_comparisons_at_large_offset():
    a = np.array([1.0, 2.0, 4.0])
    b = np.array([2.0, 4.0, 8.0])
    base = 2.0**52
    result = s.effect_size(_call("cohens_d", a + base, popmean=base))
    assert result["cohens_d"] == pytest.approx(a.mean() / a.std(ddof=1))
    result = s._stats("one_sample_ttest", a + base, dict(popmean=base))
    assert result["p_value"] == pytest.approx(stats.ttest_1samp(a, 0.0).pvalue)
    ref = stats.ttest_ind(a, b, equal_var=False)
    groups = [a + base, b + base]
    result = s.compare_groups(_call("group_comparison", groups=groups))
    assert result["p_value"] == pytest.approx(ref.pvalue)
    result = s._stats("welch_ttest", np.concatenate(groups), dict(groups=list("aaabbb")))
    assert result["statistic"] == pytest.approx(ref.statistic)


def test_cannot_report_undefined_statistics():
    with pytest.raises(ValueError, match="distinct"):
        s._factor_anova("two_way_anova", [dict(y=1)], dict(value_column="y", factor="y"))
    for op, data, params in [
        ("paired_ttest", [1, 2], {}),
        ("linear_regression", [100, 101, 102], dict(y=[-1e307, 0.0, 1e307])),
        ("one_sample_ttest", [1.0, 2.0], dict(popmean=np.nan)),
        ("welch_ttest", [1.0, 2.0, 3.0], dict(groups=[0, 1, 1])),
    ]:
        with pytest.raises(ValueError):
            s._stats(op, data, params)
    with pytest.raises(ValueError, match="Tukey"):
        s.tukey_test(_call("tukey", [1, 2, 3], groups=["a"] * 3))
    with pytest.raises(ValueError, match="Cronbach"):
        s.reliability(_call("alpha", [1.0, 2.0]))
    with pytest.raises(ValueError, match="sample-size ratio"):
        s.power_analysis(_call("power", design="independent", effect_size=0.5, n_observations=10, ratio=np.inf))
    with pytest.raises(ValueError, match="finite"):
        s.effect_size(_call("cohens_d", [1.0, 2.0, 4.0], popmean=np.inf))


@pytest.mark.parametrize("invalid", [(float("nan"), 0.5), (1.0, np.nan), (1.0, 1.5)])
def test_statistics_backend_failure_must_not_be_accepted(monkeypatch, invalid):
    monkeypatch.setattr(stats, "ttest_ind", lambda *a, **k: SimpleNamespace(statistic=invalid[0], pvalue=invalid[1]))
    with pytest.raises(ValueError, match="undefined"):
        s.compare_groups(_call("group_comparison", groups=[[1.0, 2.0], [3.0, 4.0]]))
