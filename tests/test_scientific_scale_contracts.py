"""Regression checks for unit changes, alignment and inference boundaries."""

from types import SimpleNamespace

import numpy as np
import pytest
from scipy import signal, stats

from fnirs_flow.execution import scientific_clusters as clusters
from fnirs_flow.execution import scientific_connectivity as connectivity
from fnirs_flow.execution import scientific_inference as inference
from fnirs_flow.execution import scientific_network_handlers as net
from fnirs_flow.execution import scientific_statistics_handlers as methods
from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _read_table


def _call(name, data=None, **options):
    return ScientificInputs.bind(name, OperationContext(None, data, options))


@pytest.mark.parametrize("units", [1e-200, 1., 1e200])
def test_signal_measures_are_independent_of_channel_units(units):
    x, y = np.random.default_rng(7).normal(size=(2, 256))
    data = np.array([x * units, y / units])
    np.testing.assert_allclose(net.correlate(_call("pearson", data)), np.corrcoef(x, y))
    result = net.cross_correlation(_call("cross_correlation", data))
    a, b = x - x.mean(), y - y.mean()
    expected = np.correlate(a, b, "full") / (np.linalg.norm(a) * np.linalg.norm(b))
    np.testing.assert_allclose(result["correlation"], expected, atol=1e-14)
    for values in (data, data[0:1].repeat(2, axis=0)):
        out = net.coherence(_call("coherence", values, sfreq=16, nperseg=32, band_hz=(1, 4)))
        freq, expected = signal.coherence(x, y if values is data else x, fs=16, nperseg=32)
        keep = (freq >= 1) & (freq <= 4)
        np.testing.assert_allclose(out["coherence"][1], expected[keep], rtol=1e-12)
        assert out["defined_bins"].all()
    phase = connectivity.phase_locking(data, fs=16, band=(1, 3), prefiltered=False)
    np.testing.assert_allclose(phase, phase.T, atol=1e-13)
    np.testing.assert_allclose(phase.diagonal(), 1.)
    lags = net.granger(_call("granger", data, max_lag=2))["lags"]
    reference = net.granger(_call("granger", np.array([x, y]), max_lag=2))["lags"]
    assert lags[1]["p_value"] == pytest.approx(reference[1]["p_value"])


def test_roi_channels_select_rows_even_for_tuple_indices():
    x = np.arange(15).reshape(3, 5)
    for indices in [[2, 0], (2, 0)]:
        result = net.roi_or_laterality(_call("roi_analysis", x, roi_mapping={"R": indices}))
        np.testing.assert_array_equal(result["R"], [5, 6, 7, 8, 9])
    for indices in [[], [1, 1], [-1], [False], [3]]:
        with pytest.raises(ValueError, match="unique"):
            net.roi_or_laterality(_call("roi_analysis", x, roi_mapping={"R": indices}))
    result = net.roi_or_laterality(_call("laterality", left=1.5e308, right=1e308))
    assert result["laterality_index"] == pytest.approx(.2)


def test_fisher_clip_and_integer_input_preserve_diagonal_policy():
    matrix = np.eye(3, dtype=int)
    result = connectivity.fisher_z(matrix, exclude_diagonal=True)
    assert np.isnan(np.diag(result)).all()
    np.testing.assert_array_equal(matrix, np.eye(3))
    np.testing.assert_allclose(connectivity.fisher_z(matrix, clip=.9), np.eye(3) * np.arctanh(.9))
    with pytest.raises(ValueError, match="square"):
        connectivity.fisher_z(np.ones(2), exclude_diagonal=True)
    for bad in [np.array([]), np.array([1.1]), np.array([np.inf]), np.array([1j]), matrix]:
        with pytest.raises(ValueError, match="Fisher"):
            connectivity.fisher_z(bad)
    for bound in [0., 1., np.nan]:
        with pytest.raises(ValueError, match="clip"):
            connectivity.fisher_z(matrix, clip=bound)


def test_invalid_spectral_and_phase_inputs():
    x = np.arange(48.).reshape(2, 24)
    with pytest.raises(ValueError, match="sampling rate"):
        connectivity.sampling_rate(SimpleNamespace(info={"sfreq": 10}), 9)
    with pytest.raises(ValueError, match="channels-by-time"):
        connectivity.varying_signals(x[0])
    with pytest.raises(ValueError, match="sampling rate"):
        connectivity.phase_locking(x, fs=None, band=(1, 2), prefiltered=False)
    with pytest.raises(ValueError, match="prefiltered"):
        connectivity.phase_locking(x, fs=None, band=None, prefiltered=False)
    with pytest.raises(ValueError, match="vanishing"):
        connectivity.phase_locking(np.array([[1., 0., 1., 0.]] * 2), fs=None, band=None, prefiltered=True)
    with pytest.raises(ValueError, match="exactly two"):
        connectivity.magnitude_squared_coherence(x[:1], fs=4, nperseg=4, noverlap=None)
    with pytest.raises(ValueError, match="Welch segments"):
        connectivity.magnitude_squared_coherence(x, fs=4, nperseg=16, noverlap=0)
    for n in (4, 25):
        with pytest.raises(ValueError, match="Welch"):
            connectivity.peak_spectral_power(x, fs=10, fmin=1., fmax=1.1, nperseg=n)
    with pytest.raises(ValueError, match="frequency bin"):
        net.coherence(_call("coherence", x, sfreq=10, nperseg=4, band_hz=[1., 1.1]))
    with pytest.raises(ValueError, match="two signals"):
        net.cross_correlation(_call("cross_correlation", np.vstack([x, x])))
    with pytest.raises(ValueError, match="identifiable"):
        net.granger(_call("granger", x, max_lag=2))
    with pytest.raises(ValueError, match="perfect"):
        net.granger(_call("granger", np.vstack([x[0], np.sin(x[1])]), max_lag=1))


@pytest.mark.parametrize("factor", [1e-200, 1., 1e200])
def test_group_tests_are_invariant_to_common_scale(factor):
    a, b = np.array([1., 2., 4., 6.]), np.array([3., 4., 8., 10.])
    groups = [a * factor, b * factor]
    result = methods.compare_groups(_call("group_comparison", groups=groups))
    reference = stats.ttest_ind(a, b, equal_var=False)
    assert result["statistic"] == pytest.approx(reference.statistic)
    assert result["p_value"] == pytest.approx(reference.pvalue)
    labels = ["A"] * 4 + ["B"] * 4
    comparison, = inference.games_howell(np.concatenate(groups), labels, alpha=.05)["comparisons"]
    assert comparison["p_adjusted"] == pytest.approx(reference.pvalue)
    assert comparison["mean_difference"] / factor == pytest.approx(b.mean() - a.mean())
    r = methods._stats("linear_regression", a * factor, {"y": b * factor})
    assert r["slope"] == pytest.approx(stats.linregress(a, b).slope)
    assert r["stderr"] == pytest.approx(stats.linregress(a, b).stderr)
    assert methods._stats("paired_ttest", groups[0], {"y": groups[1]})["statistic"] == pytest.approx(
        stats.ttest_rel(a, b).statistic)
    f = stats.f_oneway(a, b).statistic
    eta = methods.effect_size(_call("eta_squared", groups=groups))
    assert eta["eta_squared"] == pytest.approx(f / (f + len(a) + len(b) - 2))
    d = methods.effect_size(_call("cohens_d", groups=groups))
    assert d["cohens_d"] == pytest.approx((a.mean() - b.mean()) / np.sqrt((a.var(ddof=1) + b.var(ddof=1)) / 2))
    expected = 2 * (1 - (a.var() + b.var()) / (a + b).var())
    assert methods.reliability(_call("alpha", groups))["cronbach_alpha"] == pytest.approx(expected)
    result = inference.jzs_one_sample_bayes_factor(groups[0], prior_scale=.707)
    assert result["t_statistic"] == pytest.approx(stats.ttest_1samp(a, 0).statistic)


def test_permutation_subtracts_matched_pairs_before_averaging():
    x, y = [1e16, 1e16], [1e16, 1e16 + 2]
    for design in ("independent", "paired"):
        r = inference.permutation_mean_difference([x, y], design=design, n_permutations=29, random_state=4)
        assert r["statistic"] == -1.
        assert r["n_extreme"] == 29 and r["p_value"] == 1.
    for groups, design in [([x], "paired"), ([x, y], "other"), ([x, y + [0]], "paired")]:
        with pytest.raises(ValueError):
            inference.permutation_mean_difference(groups, design=design, n_permutations=10, random_state=0)
    assert inference.bootstrap_mean_ci([1e308] * 3, n_boot=10)["ci"] == [1e308, 1e308]


def test_invalid_inference_parameters_and_numerical_failures(monkeypatch):
    for p, alpha in [([], .05), ([np.nan], .05), ([.1, np.nan], .05), ([1.1], .05), ([.5], 0)]:
        with pytest.raises(ValueError):
            inference.adjusted_p_values(p, method="fdr_bh", alpha=alpha)
    with pytest.raises(ValueError, match="confidence_level"):
        inference.bootstrap_mean_ci([1, 2], confidence_level=1)
    with pytest.raises(ValueError, match="nonzero variance"):
        inference.jzs_one_sample_bayes_factor([.1] * 12, prior_scale=1.)
    with pytest.raises(ValueError, match="numeric range"):
        inference.jzs_one_sample_bayes_factor([1., 2.], prior_scale=1., null_mean=1e300)
    monkeypatch.setattr("scipy.integrate.quad", lambda *args, **kwargs: (1., 1.))
    with pytest.raises(ValueError, match="integrated"):
        inference.jzs_one_sample_bayes_factor([1., 2.], prior_scale=1.)
    with pytest.raises(ValueError, match="zero variance"):
        inference.games_howell([.1] * 12, [1] * 6 + [2] * 6, alpha=.05)


def test_tfce_integer_input_and_signed_components():
    field = np.array([2, 2, -1])
    result = clusters.tfce(field, {"step": 1, "E": 1, "H": 0})
    np.testing.assert_allclose(result, [4, 4, -1])
    assert clusters.tfce(np.array([1]), {"step": 1, "H": 0}).item() == 1
    for data, params in [(np.array([]), {}), (np.ones((2, 2)), {}), (field, {"step": -1}), (field, {"step": 1e-7})]:
        with pytest.raises(ValueError):
            clusters.tfce(data, params)
    for adjacency in [None, np.eye(3), [[0, 1], [0, 0]], [[0, -1], [-1, 0]]]:
        with pytest.raises(ValueError):
            clusters.checked_adjacency(adjacency, 2)


def test_cluster_test_rejects_bad_shapes_and_undefined_features():
    pytest.importorskip("mne")
    x = np.arange(12.).reshape(4, 3)
    for values, config in [
        ([x, x], {"design": "paired"}), ([x], {}), ([x, x[:, :2]], {}),
        ([x[:, :0]] * 2, {}), ([np.full_like(x, .1)] * 2, {}), ([x, x], {"adjacency": np.eye(3)}),
    ]:
        with pytest.raises(ValueError):
            clusters.cluster_permutation(values, config, spatiotemporal=False)


@pytest.mark.parametrize("handler, op, data, options", [
    (methods.bayes_factor, "bayes", [], dict(test_type="two_sample")),
    (methods.correct_p_values, "fdr_bh_correction", [.5], dict(method="fdr_by")),
    (methods.effect_size, "cohens_d", [.1] * 12, {}),
    (methods.effect_size, "cohens_d", [1, 2], dict(popmean=np.inf)),
    (methods.effect_size, "eta_squared", [], {}),
    (methods.effect_size, "eta_squared", [], dict(groups=[[1, 1], [1, 1]])),
    (methods.effect_size, "cohens_d", [], dict(groups=[[1, 2]] * 3)),
    (methods.effect_size, "cohens_d", [], dict(groups=[[1, 1], [2, 2]])),
    (methods.compare_groups, "group_comparison", [], dict(groups=[[1], [2]])),
    (methods.compare_groups, "group_comparison", [], dict(groups=[[1, 1], [2, 2]])),
    (methods.reliability, "alpha", [[1, 2], [2, 1]], {}),
    (methods.power_analysis, "power", [], {}),
    (methods.power_analysis, "power", [], dict(design="paired", effect_size=-1, n_observations=20)),
    (methods.power_analysis, "power", [], dict(design="independent", ratio=0, effect_size=.5, n_observations=20)),
    (methods.describe_or_test, "one_sample_ttest", [.1] * 10, {}),
    (methods.describe_or_test, "paired_ttest", [1, 2], dict(y=[0, 1])),
    (methods.describe_or_test, "normality_test", [1, 2], {}),
    (methods.describe_or_test, "mixed_anova", [], {}),
    (methods.describe_or_test, "one_way_anova", [1, 2], {}),
])
def test_invalid_statistic_is_not_reported(handler, op, data, options):
    with pytest.raises(ValueError):
        handler(_call(op, data, **options))


def test_anova_requires_complete_identifiable_designs():
    rows = [dict(y=i, a=i % 2, b=i // 2) for i in range(4)]
    p = dict(value_column="y", factor="a", second_factor="b", subject_column="b")
    for observations in [rows, rows[:2], [*rows, dict(y=np.nan, a=1, b=3)]]:
        with pytest.raises(ValueError):
            methods._stats("two_way_anova", observations, p)
    with pytest.raises(ValueError):
        methods._stats("repeated_measures_anova", rows[:-1], p)
    with pytest.raises(ValueError):
        _read_table([1, 2])
    assert methods.power_analysis(_call("power", design="paired", effect_size=.5, n_observations=25))["power"] > .5
