from hashlib import sha256
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.acquisition._omm.omm_to_nirs_spm import intensity_to_hb
from fnirs_flow.execution import concurrency
from fnirs_flow.execution import scientific_model_handlers as model
from fnirs_flow.execution.network_inference import network_based_statistic
from fnirs_flow.execution.research_files import load_research_parameters
from fnirs_flow.execution.scientific_signal_handlers import correct_signal
from fnirs_flow.execution.scientific_statistics_handlers import power_analysis
from fnirs_flow.reporting.methods import _format_preprocessing
from tests.test_scientific_signal_integrity import call


def test_reset_between_samples_and_implicit_zero():
    adc = np.array([[0, 10, 10, 10], [0, 100, 10, 10], [0, 10, 1, 10], [0, 10, 10, 10]])[:, None, :]
    values, invalid = intensity_to_hb(adc, np.eye(3), np.array([0, 0, 1, 0]))
    assert not invalid.any()
    np.testing.assert_allclose(values[:, 0], [[0, 0, 0], [-1, 0, 0], [0, 0, 0], [0, -1, 0]], atol=1e-6)


def test_omm_overflow_cannot_be_released():
    with pytest.raises(ValueError, match="range"):
        intensity_to_hb(np.array([[[0, 10, 10, 10]]]), np.eye(3) * 1e40)


def test_serial_cpu_budget(monkeypatch):
    monkeypatch.setattr(concurrency.os, "cpu_count", lambda: 1)
    with pytest.warns(RuntimeWarning, match="exceeds"):
        plan = concurrency.resolve_concurrency(
            concurrency.Settings(job_workers=2, run_workers=1, parallel_backend="process"), run_count=3
        )
    assert plan.run_workers == 1 and plan.fallback_reason == "single_worker_requested"
    assert "reduced" not in plan.warning


def test_monte_carlo_nbs_includes_observation():
    nets = np.array([10, 11, 1, 2])[:, None, None] * np.array([[0, 1], [1, 0]])
    result = network_based_statistic(
        nets, groups=list("AABB"), subject_ids=list("abcd"), n_permutations=15, random_state=4
    )
    assert result["permutation_count"] == 15
    null = [int(set(r) in ({0, 1}, {2, 3})) for r in (np_rng_combinations(15))]
    assert result["null_max_extent"] == null
    assert result["components"][0]["p_value"] == (1 + sum(null)) / 16


def np_rng_combinations(n):
    rng = np.random.default_rng(4)
    return [rng.choice(4, size=2, replace=False) for _ in range(n)]


def test_json_numeric_preservation(tmp_path):
    file = tmp_path / "input.json"
    file.write_text("[0.0, -1.25, 1e-300]")
    ref = dict(array_file=file.name, sha256=sha256(file.read_bytes()).hexdigest())
    assert load_research_parameters(dict(_project_dir=tmp_path, observations=ref))["observations"] == [0, -1.25, 1e-300]


def test_dcm_route_and_site_alias():
    with pytest.raises(ValueError, match="spm_prepared_fisher"):
        model.invert_dcm(call("dcm", method="unknown"))
    received = model.site_diagnostics(call("site_metadata_extraction", [], site=["a", "b", "b"]))
    assert received == {"sites": ["a", "b"], "counts": {"a": 1, "b": 2}}


def test_pairing_preserves_order_and_method_provenance():
    raw = SimpleNamespace(
        ch_names=["S1_D1 hbo", "S1_D1 hbr"],
        get_data=lambda: np.array([[1, -1], [-2, 2]]),
        get_channel_types=lambda: ["hbo", "hbr"],
    )
    np.testing.assert_allclose(correct_signal(call("cbsi", raw)), raw.get_data())
    text = _format_preprocessing({"mbll": True})
    assert "Beer-Lambert" in text and "filtered" not in text


def test_independent_group_power_at_null():
    result = power_analysis(call("power", design="independent", effect_size=0, n_observations=20, ratio=2))
    assert result["power"] == pytest.approx(0.05)
    with pytest.raises(ValueError):
        power_analysis(call("power", design="independent", effect_size=0.2, n_observations=20, ratio=1e-300))
    with pytest.raises(ValueError):
        power_analysis(call("power", design="independent", effect_size=0.2, n_observations=20, ratio=1e308))


def test_invalid_backend_probability_is_rejected(monkeypatch):
    from statsmodels.stats.power import TTestPower

    monkeypatch.setattr(TTestPower, "power", lambda *a, **kw: float("nan"))
    with pytest.raises(ValueError, match="probability"):
        power_analysis(call("power", design="paired", effect_size=0.2, n_observations=4))
