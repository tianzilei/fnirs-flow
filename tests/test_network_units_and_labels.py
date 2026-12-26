"""Scale-independent network estimates and indexed frame validation."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import network_inference_extensions as inference
from fnirs_flow.execution import network_topology as topology
from fnirs_flow.execution.scientific_inputs import ScientificInputs


def inputs(data, **kw):
    return ScientificInputs("test", SimpleNamespace(parameters={}), data, kw, {})


def test_edge_correlation_invariant_to_channel_units():
    data = np.random.default_rng(55).normal(size=(4, 100))
    expected = topology.edge_connectivity(inputs(data))["connectivity_matrix"]
    scaled = data * np.array([1e240, 1e-210, 1.0, 1e200])[:, None]
    measured = topology.edge_connectivity(inputs(scaled))
    np.testing.assert_allclose(measured["connectivity_matrix"], expected, atol=1e-14)
    np.testing.assert_allclose(np.diag(measured["connectivity_matrix"]), 1)


def test_channel_selection_and_limits():
    x = np.arange(30).reshape(3, 10)
    raw = SimpleNamespace(get_data=lambda: x, ch_names=list("abc"), info={}, get_channel_types=lambda: ["hbo"] * 3)
    assert topology._signals(inputs(raw))[1] == list("abc")
    raw.get_channel_types = lambda: ["hbo", "hbr", "hbo"]
    with pytest.raises(ValueError):
        topology._signals(inputs(raw))
    with pytest.raises(ValueError):
        topology._signals(inputs(dict(haemoglobin=x, chromophore="hbo", parcels=["a", "a", "b"], unit="M")))
    with pytest.raises(ValueError):
        topology._signals(inputs(x[0]))
    for fn in (topology.edge_connectivity, topology.cofluctuation):
        with pytest.raises(ValueError):
            fn(inputs(x[:2]))
    with pytest.raises(ValueError):
        topology.edge_connectivity(inputs(np.ones((70, 1)) * np.arange(10)))


@pytest.mark.parametrize(
    "change",
    [
        dict(frame_indices=[]),
        dict(frame_indices=[-1]),
        dict(frame_indices=[0, 0]),
        dict(nodes=["a", "b", "b"]),
        dict(triples=[[1, 2, 0]]),
        dict(weights=[[np.inf]]),
    ],
)
def test_simplex_identities(change):
    sample = dict(nodes=list("abc"), frame_indices=[0], edges=[[1, 2, 3]], weights=[[0.5]], triples=[[0, 1, 2]])
    with pytest.raises(ValueError):
        topology._indexed({**sample, **change})


@pytest.mark.parametrize(
    "loop",
    [
        dict(edge_ids=[0, 0, 1], birth=1, death=0),
        dict(edge_ids=[0, 1, 2], birth=0, death=1),
        dict(edge_ids=[0, 1, 2], birth=np.nan, death=None),
    ],
)
def test_invalid_cycles(loop):
    data = dict(nodes=list("abc"), frame_indices=[1], h1=[[loop]])
    with pytest.raises(ValueError):
        topology._checked_h1(data)
    with pytest.raises(ValueError):
        topology.persistence_summary(inputs(data, thresholds=[]))


def correlations():
    x = np.eye(4)
    x[np.triu_indices(4, 1)] = np.linspace(0.01, 0.2, 6)
    return x + x.T - np.eye(4)


def test_reference_map_unit_and_label_checks():
    x = correlations()
    names = list("abcd")
    model = inference.reference_fc(inputs([x, x], reference_ids=["A", "B"], node_names=names))
    model["mean_z_off_diagonal"] *= 1e-250

    def score(ref, target=x):
        return inference.fc_similarity(inputs(target, node_names=names, reference=ref, subject_id="C"))

    np.testing.assert_allclose(score(model)["similarity"], 1.0, atol=1e-13)
    for ref in (None, dict(model, mean_z_off_diagonal=np.ones((4, 3))), dict(model, mean_z_off_diagonal=[1, 2])):
        with pytest.raises(ValueError):
            score(ref)
    for target in (
        dict(subject_id="other", node_names=names, connectivity_matrix=x),
        dict(node_names=names, connectivity_matrix=x[:3]),
        x[:3],
        x + np.triu(x, 1) * 1e-6,
    ):
        with pytest.raises(ValueError):
            score(model, target)
    for cohort in ([x], [x, np.eye(5)]):
        with pytest.raises(ValueError):
            inference.reference_fc(inputs(cohort, node_names=names, reference_ids=["A", "B"]))


def test_causal_sample_and_size_gates():
    x = np.random.default_rng(764).normal(size=(25, 2))
    kwargs = dict(
        independent_samples=True,
        random_state=0,
        node_names=["a", "b"],
        causal_order=[0, 1],
        parent_graph=[[0, 0], [1, 0]],
    )
    for raw, overrides in ((x, dict(random_state=True)), (x * 0, {}), (x * 1e-6, {})):
        with pytest.raises(ValueError):
            inference.causal_morph(inputs(raw, **{**kwargs, **overrides}))
    with pytest.raises(ValueError, match="too large"):
        inference._linearize(np.ones((20, 60)), np.arange(20))
