"""Check mixed-model inputs and verify rejection of unusable backend results."""

import numpy as np
import pytest

from fnirs_flow.analysis.mixed_model import fit_mixed_model

pd = pytest.importorskip("pandas")
sm = pytest.importorskip("statsmodels.api")


@pytest.fixture
def observations():
    rng = np.random.default_rng(456)
    site = np.repeat(np.arange(12), 4)
    time = np.tile(np.arange(4), 12)
    y = rng.normal(0, 2, 12)[site] + time * 0.75 + rng.normal(0, 0.05, len(site))
    return pd.DataFrame(dict(site=site, time=time, y=y))


def test_rejects_unidentifiable_designs(observations):
    def fit(frame, **kwargs):
        return fit_mixed_model(frame, outcome="y", group="site", **kwargs)

    with pytest.raises(ValueError, match="MIXED_FIELDS"):
        fit(observations, factors=("site",))
    with pytest.raises(ValueError, match="MIXED_MISSING"):
        fit(observations.assign(site=" "))
    with pytest.raises(ValueError, match="MIXED_GROUPS"):
        fit(observations.iloc[:8])
    with pytest.raises(ValueError, match="MIXED_LEVELS"):
        fit(observations.assign(task="a"), factors=("task",))
    with pytest.raises(ValueError, match="MIXED_INTERACTION"):
        fit(observations, covariates=("time",), interactions=("time:time",))
    with pytest.raises(ValueError, match="MIXED_RANK"):
        fit(observations.assign(time=np.inf), covariates=("time",))
    with pytest.raises(ValueError, match="MIXED_RANK"):
        fit(observations.assign(copy=observations.time), covariates=("time", "copy"))
    for response in (0.1, np.inf, [5e-324] * (len(observations) - 1) + [0.]):
        with pytest.raises(ValueError, match="MIXED_RESPONSE"):
            fit(observations.assign(y=response))


def test_random_intercept_fit_and_failed_backend_results(observations, monkeypatch):
    def fit():
        return fit_mixed_model(observations, outcome="y", group="site", covariates=("time",))

    original = sm.MixedLM.fit
    results = []

    def record(model, **kwargs):
        results.append(original(model, **kwargs))
        return results[-1]

    monkeypatch.setattr(sm.MixedLM, "fit", record)
    successful = fit()
    assert successful["fixed_effects"][1]["estimate"] == pytest.approx(0.75, abs=0.03)
    assert set(successful["random_intercept_variances"]) == {"site"}
    result = results[0]
    monkeypatch.setattr(sm.MixedLM, "fit", lambda model, **kwargs: result)
    monkeypatch.setattr(result, "converged", False)
    with pytest.raises(ValueError, match="MIXED_CONVERGENCE"):
        fit()
    monkeypatch.setattr(result, "converged", True)
    with monkeypatch.context() as patch:
        patch.setattr(result, "scale", -0.01)
        with pytest.raises(ValueError, match="invalid variance"):
            fit()
    monkeypatch.setattr(result, "bse_fe", result.bse_fe * np.nan)
    with pytest.raises(ValueError, match="non-finite fixed-effect"):
        fit()
