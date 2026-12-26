"""Do not infer a cross-backend conversion or discard an invalid adapter."""

import pytest

from fnirs_flow.flow.atoms import BackendBinding, BoundaryContract
from fnirs_flow.flow.atoms import ReadinessStatus as Ready
from fnirs_flow.flow.atoms import SecurityStatus as Security
from fnirs_flow.flow.models import AdapterDefinition, FlowEdge, FlowGraph, FlowNode, NodePort
from fnirs_flow.validation import adapters, graph, order, state
from fnirs_flow.validation.api import validate_flow


def node(key, op="custom"):
    return FlowNode(
        id=key,
        atom_type=op,
        operation=op,
        category="analysis",
        readiness_status=Ready.CONFIGURED,
        ports=[NodePort(name="x", direction="out", schema="A"), NodePort(name="y", direction="in", schema="B")],
    )


def edge(a, b, **kw):
    return FlowEdge(id=f"{a}-{b}", source=a, target=b, source_handle="x", target_handle="y", **kw)


@pytest.fixture
def pair():
    source, target = node("a"), node("b")
    adapter = AdapterDefinition(adapter_id="convert", name="convert", source_type="A", target_type="B")
    return FlowGraph(
        flow_atoms=[source, target], adapter_registry=[adapter], edges=[edge("a", "b", adapter_id="convert")]
    )


def test_backend_and_schema_are_independent(pair):
    assert not adapters.validate_adapters(pair)
    for atom, backend in zip(pair.flow_atoms, ["mne_nirs", "cedalion"], strict=True):
        atom.backend_binding = BackendBinding(backend_id=backend)
    risks = adapters.validate_adapters(pair)
    assert [r.code for r in risks] == ["BACKEND_BRIDGE_REQUIRED"]
    pair.edges[0].adapter_id = "unknown"
    assert {r.code for r in adapters.validate_adapters(pair)} == {"BACKEND_BRIDGE_REQUIRED", "ADAPTER_NOT_FOUND"}


def test_explicit_adapter_must_match_even_if_ports_match(pair):
    pair.flow_atoms[1].ports[1].port_schema = "A"
    assert any(r.code == "ADAPTER_TYPE_MISMATCH" and r.severity == "fatal" for r in adapters.validate_adapters(pair))
    pair.edges[0].adapter_id = "missing"
    assert any(r.code == "ADAPTER_NOT_FOUND" for r in adapters.validate_adapters(pair))


def test_missing_endpoints_and_ports(pair):
    pair.edges.extend([edge("absent", "a"), edge("a", "absent")])
    pair.edges[0].source_handle = pair.edges[0].target_handle = "other"
    pair.edges[0].adapter_id = "missing"
    assert [r.code for r in adapters.validate_adapters(pair)] == ["ADAPTER_MISSING_PORT"]
    assert not state.validate_adapter_tags(pair)
    assert not state.validate_state_contracts(pair)
    errors, _, _ = graph.validate_graph(pair)
    assert any("source_handle" in e for e in errors) and any("non-existent" in e for e in errors)


def test_boundary_checks_and_valid_readiness_transition(pair):
    source, target = pair.flow_atoms
    source.state_contract.egress = BoundaryContract(blocked_statuses=[Ready.CONFIGURED], required_config_keys=["units"])
    pair.adapter_registry[0].state_contract.post_target_readiness = Ready.READY
    risks = state.validate_state_contracts(pair)
    assert len(risks) == 2 and all(r.severity == "fatal" for r in risks)
    assert any("units" in r.message for r in risks)
    assert not state.validate_adapter_tags(pair)
    assert state.approve_atom_readiness(source).readiness_status == Ready.CONFIGURED
    source.readiness_status = Ready.NEEDS_ATTENTION
    assert state.approve_atom_readiness(source).readiness_status == Ready.READY
    target.security_status = Security.BLOCKED
    assert state.approve_atom_security(target).security_status == Security.NEEDS_REVIEW
    assert state.approve_atom_security(target).security_status == Security.NEEDS_REVIEW


def test_declared_category_must_be_allowed_in_both_directions(pair):
    a, b = pair.flow_atoms
    a.metadata["order_contract"] = {"allowed_downstream_categories": ["design"]}
    b.metadata["order_contract"] = {"allowed_upstream_categories": ["output"]}
    assert len(order.validate_atom_order_contracts(pair)) == 1
    a.metadata["order_contract"] = {"allowed_downstream_categories": "analysis"}
    assert len(order.validate_atom_order_contracts(pair)) == 1


def test_scenario_validation(minimal_flow_dict):
    result = validate_flow(minimal_flow_dict, scenario_id="unregistered")
    assert any(r.risk_id == "scenario-unknown-unregistered" and r.severity == "fatal" for r in result.risks)


def test_decoding_requires_native_feature_group():
    a, b = node("src", "studyset_import"), node("out", "roi_term_decoding")
    a.config = {"release": "1", "studyset_path": "v1"}
    b.config = {"frequency_threshold": 0.1, "min_studies": 3}
    flow = FlowGraph(
        flow_atoms=[a, b],
        edges=[
            FlowEdge(id=k, source="src", target="out", source_handle="x", target_handle=k)
            for k in ("studyset", "selection", "features")
        ],
    )
    assert any("Set feature_group" in e for e in graph.validate_graph(flow)[0])
    flow.edges[-1].source = "missing"
    errors, _, _ = graph.validate_graph(flow)
    assert any("non-existent" in e for e in errors) and not any("Set feature_group" in e for e in errors)


@pytest.mark.parametrize("n", [3, 1100])
def test_cycle_witness_names_only_real_edges(n):
    ids = [str(i) for i in range(n)]
    links = list(zip(ids, ids[1:] + ids[:1], strict=True))
    flow = FlowGraph(flow_atoms=[node(k) for k in ids], edges=[edge(*link) for link in links])
    errors, _, _ = graph.validate_graph(flow)
    cycle = next(e for e in errors if e.startswith("Cycle detected")).split(": ")[1].split(" -> ")
    assert cycle[0] == cycle[-1] and set(zip(cycle[:-1], cycle[1:], strict=True)) == set(links)


def test_scenario_tags_use_canonical_atom_fields(pair):
    from fnirs_flow.flow.atoms import MethodAtomCategory

    assert set(order.CATEGORY_ORDER) == {cat.value for cat in MethodAtomCategory}
    pair.flow_atoms[0].tags = ["task"]
    pair.flow_atoms[1].tags = ["resting_state"]
    assert any(r.risk_id == "tag-scenario-mismatch-a-b" for r in state.validate_adapter_tags(pair))
