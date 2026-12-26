from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import recording_clusters as clusters
from fnirs_flow.execution import scientific_handlers as routes
from fnirs_flow.execution import scientific_network_handlers as net
from fnirs_flow.execution import scientific_signal_handlers as sig
from fnirs_flow.execution.operation_contracts import OperationContext, resolve_observations
from fnirs_flow.execution.scientific_clusters import tfce
from fnirs_flow.execution.scientific_inference import games_howell, permutation_mean_difference
from fnirs_flow.execution.scientific_inputs import ScientificInputs
from fnirs_flow.execution.scientific_ml import _splits, classification_data, evaluate_classifier
from fnirs_flow.execution.scientific_reporting_handlers import write_report
from tests.test_scientific_scale_contracts import _call


def test_research_route_and_signal_sources(tmp_path):
    with pytest.raises(NotImplementedError):
        routes._execute("missing", OperationContext(None, None, {}))
    with pytest.raises(ValueError, match="observations"):
        routes._execute("causal_morph", OperationContext(None, None, {"_project_dir": tmp_path}))
    with pytest.raises(ValueError, match="AMBIGUOUS"):
        resolve_observations(OperationContext(None, None, dict(observations=1, _inputs=dict(input_data=2))))
    with pytest.raises(ValueError, match="directory"):
        write_report(_call("risk_register"))
    call = ScientificInputs.bind(
        "read", OperationContext(SimpleNamespace(read_run=lambda path: {"source": path}), None, dict(path="run.snirf"))
    )
    assert sig.import_recording(call) == {"source": "run.snirf"}


def test_disjoint_group_split_must_preserve_every_class():
    x = np.arange(12.0).reshape(6, 2)
    y = np.array([0, 1, 1, 2, 2, 0])
    groups = np.repeat([1, 2, 3], 2)
    for labels in [np.ones(6), [0, 1]]:
        with pytest.raises(ValueError):
            classification_data(x, dict(y=labels))
    with pytest.raises(ValueError, match="identifier"):
        evaluate_classifier(None, x, dict(y=y), require_groups=True)
    # Every class appears in two subjects. Every split still leaves
    # the single-subject fold missing one of the three classes.
    with pytest.raises(ValueError, match="every class"):
        _splits(x, y, groups, 2, 0)
    folds = _splits(x, np.tile([0, 1], 3), groups, 3, 1)
    for train, test in folds:
        assert set(groups[train]).isdisjoint(groups[test]) and len(test) == 2


def test_signal_preconditions():
    from fnirs_flow.execution.motion_state_space import filter_random_walk

    with pytest.raises(ValueError, match="finite"):
        filter_random_walk(
            np.array([1.0, np.nan]), initial_mean=0.0, initial_variance=1.0, process_noise=0.1, measurement_noise=0.1
        )
    with pytest.raises(ValueError, match="ALFF"):
        sig.detrend_or_spectrum(_call("alff", np.ones((2, 16)), sfreq=10.0))
    x = np.random.default_rng(0).normal(size=(2, 100))
    with pytest.raises(ValueError, match="indices"):
        sig.denoise_components(_call("ica", x, n_components=1))
    raw = SimpleNamespace(
        ch_names=["S1_D1 hbo", "S2_D1 hbr"], get_data=lambda: x, get_channel_types=lambda: ["hbo", "hbr"]
    )
    with pytest.raises(ValueError, match="matching"):
        sig.correct_signal(_call("cbsi", raw))
    with pytest.raises(ValueError, match="missing-data"):
        sig.detect_artifacts(_call("detect", [[1.0, 2.0, np.nan]]))


def test_network_routes_and_identity():
    for fn, op, params in [
        (net.wavelet_coherence, "wtc", dict(omega0=8)),
        (net.dyad_connectivity, "dyad", dict(method="other")),
        (net.roi_or_laterality, "roi_analysis", {}),
        (net.roi_or_laterality, "laterality", {}),
    ]:
        with pytest.raises(ValueError):
            fn(_call(op, [[1.0, 2.0], [2.0, 1.0]], **params))
    raw = SimpleNamespace(ch_names=["A", "B"], get_data=lambda: np.array([[1.0, 2.0, 3.0], [2.0, 3.0, 4.0]]))
    result = net.correlate(_call("correlation", raw))
    assert "chromophore" not in result
    np.testing.assert_allclose(result["connectivity_matrix"], np.ones((2, 2)))
    x = np.array([[1e16, 1e308], [1.0, 1e308], [-1e16, 1e308]])
    result = net.roi_or_laterality(_call("roi_analysis", x, roi_mapping={"R": [0, 1, 2]}))
    np.testing.assert_allclose(result["R"], [1 / 3, 1e308])


def test_cluster_graph_and_range():
    np.testing.assert_allclose(tfce(np.ones(2), dict(adjacency=[[0, 1], [1, 0]])), tfce(np.ones(2), {}))
    with pytest.raises(ValueError, match="range"):
        permutation_mean_difference(
            [[1.0e308] * 3, [-1.0e308] * 3], design="independent", n_permutations=9, random_state=4
        )
    with pytest.raises(ValueError, match="variance|range"):
        games_howell([1.0e-220, 2.0e-220, 1.0, 1.0], list("aabb"), alpha=0.05)
    with pytest.raises(ValueError, match="range"):
        games_howell([-1.0e308, 1.0e308, -1.0e308, 1.0e308], list("aabb"), alpha=0.05)


def test_invalid_covariance_from_blas_is_rejected(monkeypatch):
    from fnirs_flow.execution.network_topology import edge_connectivity

    x = np.random.default_rng(0).normal(size=(3, 20))
    dot = np.dot
    monkeypatch.setattr(np, "dot", lambda *args: np.full_like(dot(*args), np.nan))
    with pytest.raises(ValueError, match="covariance"):
        edge_connectivity(_call("edges", x))


def test_k_medoids_requires_convergence(monkeypatch):
    x = np.random.default_rng(1).normal(size=(20, 100))
    channels = np.arange(len(x))
    parts = clusters._fixed_k(x, np.isfinite(x), channels, 3)
    assert len(parts) == 3 and sorted(sum(parts, [])) == channels.tolist()
    monkeypatch.setattr(clusters, "_MAX_MEDOID_UPDATES", 1)
    with pytest.raises(ValueError, match="converge"):
        clusters._fixed_k(x, np.isfinite(x), channels, 3)
