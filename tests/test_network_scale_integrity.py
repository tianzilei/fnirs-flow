import numpy as np
import pytest

from fnirs_flow.execution.dyad_connectivity import dyad_connectivity
from fnirs_flow.execution.network_inference import network_based_statistic as nbs
from fnirs_flow.execution.wavelet_coherence import wavelet_coherence as wtc


def networks(power=0):
    matrices = np.zeros((4, 3, 3))
    matrices[:, 0, 1] = matrices[:, 1, 0] = np.ldexp([4.0, 5.0, 1.0, 2.0], power)
    matrices[:, 1, 2] = matrices[:, 2, 1] = np.ldexp([1.0, 2.0, 4.0, 5.0], power)
    return matrices


def infer(data, **changes):
    return nbs(
        data,
        **{
            **dict(groups=[1, 1, 2, 2], subject_ids=list("abcd"), threshold=3.0, n_permutations=6, exact=True),
            **changes,
        },
    )


@pytest.mark.parametrize("power", [0, -750, 750])
def test_exact_tail_extent_accounts_for_opposite_edge_in_reversed_assignment(power):
    data = networks(power)
    for tail, edge in [("greater", [0, 1]), ("less", [1, 2])]:
        result = infer(data, alternative=tail)
        assert result["null_max_extent"] == [1, 0, 0, 0, 0, 1]
        (component,) = result["components"]
        assert component["p_value"] == pytest.approx(2 / 6)
        assert component["edges"] == [edge] and component["direction"] == tail
    assert all(c["p_value"] == pytest.approx(2 / 6) for c in infer(data)["components"])


@pytest.mark.parametrize(
    "change",
    [
        dict(n_permutations=5),
        dict(groups=[1, 2, 2, 2]),
        dict(threshold=0.0),
        dict(alternative="both"),
        dict(subject_ids=list("aacd")),
    ],
)
def test_network_input_validation(change):
    with pytest.raises(ValueError):
        infer(networks(), **change)


@pytest.mark.parametrize("power", [0, -800, 800])
def test_asymmetry_guard_is_independent_of_units(power):
    data = networks(power)
    data[0, 0, 1] = 0
    with pytest.raises(ValueError, match="symmetric"):
        infer(data)


def dyad():
    x = np.array([[1.0, 4.0, 2.0, 3.0, 5.0]])
    return dict(
        dyad_id="d", participant_a="a", participant_b="b", a=x, b=-x, time_a=np.arange(5.0), time_b=np.arange(5.0)
    )


def shifts(rows, **changes):
    return dyad_connectivity(rows, **{**dict(surrogate="circular_shift", n_permutations=5, exact=True), **changes})


@pytest.mark.parametrize("power", [0, -800, 800])
def test_cyclic_null_preserves_anticorrelation_across_units(power):
    d = dyad()
    d["a"] = np.ldexp(d["a"], power)
    result = shifts([d])
    np.testing.assert_allclose(result["dyad_correlations"], [[[-1.0]]])
    np.testing.assert_allclose(result["p_fwer"], [[0.2]])


def test_dyad_guards():
    for changes in [dict(surrogate="shuffle"), dict(min_shift_samples=2), dict(n_permutations=4)]:
        with pytest.raises(ValueError):
            shifts([dyad()], **changes)
    d = dyad()
    for rows in [
        [],
        [None],
        [dict(d, participant_a="")],
        [dict(d, time_a=[1, 2, 3])],
        [dict(d, time_b=-d["time_a"])],
        [dict(d, channels_a=[])],
        [dict(d, a=np.vstack([d["a"]] * 2), channels_a=["one", " one "])],
        [dict(d, time_a=[-1e308, 1e308, 1e308, 1e308, 1e308])],
    ]:
        with pytest.raises(ValueError):
            shifts(rows)


def waves():
    t = np.arange(256.0)
    return np.array([np.sin(0.4 * t), np.cos(0.4 * t), np.cos(0.6 * t)])


@pytest.mark.parametrize("power", [0, -850, 850])
def test_wavelet_coherence_and_phase_are_unit_invariant(power):
    x = waves()

    def fit(x):
        return wtc(x, 1.0, pairs=[[0, 1], [1, 2]], band_hz=[0.04, 0.16], voices_per_octave=4)

    ref = fit(x)
    x[0] = np.ldexp(x[0], power)
    actual = fit(x)
    np.testing.assert_allclose(actual["connectivity_matrix"], ref["connectivity_matrix"])
    assert np.isnan(actual["connectivity_matrix"][0, 2])
    assert actual["connectivity_matrix"][0, 1] > 0.8
    np.testing.assert_allclose(
        actual["wtc_spectrum"]["pairs"][0]["phase_rad"], ref["wtc_spectrum"]["pairs"][0]["phase_rad"]
    )


def test_wtc_frequency_and_support_contract():
    x = waves()
    for y, fs, params in [
        (x[:2, :20], 1.0, {}),
        (x, 1.0, {}),
        (x, 1.0, dict(pairs=[[1, 0]])),
        (x, 1.0, dict(band_hz=[0.1])),
        (x, -1.0, {}),
        (x[:2], 1.0, dict(band_hz=[1e-8, 1e-7])),
        (x[:2], 1.0, dict(band_hz=[0.004, 0.006])),
    ]:
        with pytest.raises(ValueError):
            wtc(y, fs, **params)
    nyquist = np.tile([1.0, -1.0], (2, 128))
    with pytest.raises(ValueError, match="no finite"):
        wtc(nyquist, 1.0, band_hz=[0.02, 0.04])


def test_missing_network_dimensions():
    with pytest.raises(ValueError, match="symmetric"):
        infer(np.ones((4, 2, 3)))
