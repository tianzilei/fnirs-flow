"""Conservation of both chromophores and scale invariance of nuisance estimates."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters.mne_nirs_preprocessing import short_channel_regression
from fnirs_flow.execution.haemoglobin_separation import _histogram_information, separate_haemoglobin


@pytest.mark.parametrize("power", [-900, 0, 900])
def test_legacy_slope_does_not_depend_on_short_channel_unit(power):
    x = np.array([1.0, -1.0, 1.0, -1.0])
    values = np.stack([np.ldexp(x, power), 2 + x])
    cleaned = short_channel_regression(values, [True, False])
    np.testing.assert_allclose(cleaned[1], 2 - x / 3)
    np.testing.assert_array_equal(cleaned[0], values[0])


def recording(names, types, data=None):
    return SimpleNamespace(ch_names=names, get_channel_types=lambda: types, get_data=lambda picks: data[picks])


def test_interleaved_and_reversed_pairs():
    values = np.array([[5.0, 3.0, 4.0, 0.0], [0.0, 3.0, 1.0, 1.0]])
    oxy, deoxy = values
    raw = recording(
        ["B hbr", "A hbo", "aux", "B hbo", "A hbr"],
        ["hbr", "hbo", "misc", "hbo", "hbr"],
        np.stack([deoxy, 2 * oxy, np.ones(4), oxy, 2 * deoxy]),
    )
    result = separate_haemoglobin(raw, ks=0.25, kf=-0.5)
    assert result["channels"] == ["B", "A"]
    for kind, expected in zip(("hbo", "hbr"), values, strict=True):
        actual = np.array(result["functional"][kind]) + result["systemic"][kind]
        ref = expected - expected[0]
        np.testing.assert_allclose(actual, [ref, 2 * ref], atol=1e-14)


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        recording(["A hbo"], ["hbo"]),
        recording(["A o", "A x"], ["hbo", "hbo"]),
        {"hbo": [[1, 2]], "hbr": [[1]]},
        {"hbo": [[1, 2, 3, 4]], "hbr": [[1, 2, 3, np.nan]]},
        {"hbo": [[1, 2, 3, 4]], "hbr": [[1, 2, 3, 4]]},
    ],
)
def test_reject_unusable_pairs(invalid):
    with pytest.raises(ValueError):
        separate_haemoglobin(invalid)


@pytest.mark.parametrize("options", [{"kf": True}, {"ks": 2}, {"step": 0.0001}, {"kf": -5e-324, "ks": 0}])
def test_reject_invalid_or_unrepresentable_solution(options):
    with pytest.raises(ValueError):
        separate_haemoglobin({"hbo": [[0.0, 2.0, 1.0, 4.0]], "hbr": [[0.0, 1.0, 2.0, 1.0]]}, **options)


def test_uninformative_histogram():
    assert np.isinf(_histogram_information(np.ones(5), np.arange(5)))
    assert np.isinf(_histogram_information(np.arange(4), np.array([2.0, 3.0, 0.0, 1.0])))
    with pytest.raises(ValueError, match="Mutual information"):
        separate_haemoglobin({"hbo": [[0.0, 2.0, 5.0, 5.0]], "hbr": [[0.0, -0.5, -1.0, -1.5]]}, step=1, kf=-0.5)


def test_both_components_fit_float_even_when_total_change_does_not():
    # The sum of the two changes exceeds DBL_MAX but each component is representable.
    unit = 2.0**1023
    data = {"hbo": unit * np.array([[-1.25, 1.25, 0.25, 0.5]]), "hbr": unit * np.array([[0.0, 0.0, 0.25, -0.125]])}
    result = separate_haemoglobin(data, ks=0.5, kf=-0.5)
    np.testing.assert_allclose(np.array(result["functional"]["hbo"]) / unit, [[0.0, 1.25, 0.5, 1.0]])
    np.testing.assert_allclose(np.array(result["systemic"]["hbo"]) / unit, [[0.0, 1.25, 1.0, 0.75]])


def test_grid_search_uses_same_solution_after_unit_change():
    rng = np.random.default_rng(11)
    f, s = rng.normal(size=(2, 1, 80))
    inputs = {"hbo": f + s, "hbr": -0.5 * f + 0.25 * s}
    result = separate_haemoglobin(inputs, kf=-0.5)
    for exponent in [-800, 800]:
        other = separate_haemoglobin({k: np.ldexp(v, exponent) for k, v in inputs.items()}, kf=-0.5)
        assert result["ks"] == other["ks"]
        for component in ("functional", "systemic"):
            np.testing.assert_allclose(np.ldexp(other[component]["hbo"], -exponent), result[component]["hbo"])


def test_nonfinite_and_flat_traces_are_not_nuisance_regressors():
    values = np.array([[float("nan"), 1.0, 2.0], [0.1, 0.1, 0.1], [3.0, 1.0, 2.0], [1.0, np.nan, 0.0]])
    np.testing.assert_equal(short_channel_regression(values, [True, True, False, False]), values)


@pytest.mark.parametrize(
    "method,short,target",
    [
        ("linear", [1.0, 1.0, 2.0], [-1.0, -1.0, 1.0]),
        ("joint_ols", [1.0, 1.0, -2.0], [1.0, -1.0, 1.0]),
    ],
)
def test_reject_out_of_range_cleaned_signal(method, short, target):
    values = np.stack([short, np.array(target) * np.finfo(float).max])
    with pytest.raises(ValueError, match="numeric range"):
        short_channel_regression(values, [True, False], method)
