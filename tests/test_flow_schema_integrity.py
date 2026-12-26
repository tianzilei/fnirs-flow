"""Frozen model contracts, historical metadata and typed input links."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from fnirs_flow.flow import checklists, empty_markers, migration, schemas, serialization
from fnirs_flow.flow.migrations import rewrite, schema
from fnirs_flow.flow.migrations.legacy_glm import resolve_legacy_glm_ports
from fnirs_flow.flow.models import FlowGraph, FlowNode, NodePort
from fnirs_flow.flow.port_schemas import resolve_passthrough_schemas
from tests.test_validation_identity_integrity import edge, node


@pytest.fixture
def contract():
    values = {k: {"frozen": True} for k in ("parser", "time_regularization", "solver", "covariance", "qc")}
    values.update(scientific_parameters_frozen=True, design={"fir_0_30_weights": [0.25, 0.5, 0.25], "models": ["fir"]})
    return {"solver": {"confirmatory": True, "requested": "ols", "fallback_policy": "forbid"}, "processed_hb": values}


def errors(c):
    return schemas._validate_processed_hb_contract(c, schemas.PROCESSED_HB_REQUIRED_OPERATIONS)


def test_confirmatory_model_checks(contract):
    assert not errors(contract)
    assert not schemas._missing_values(42)
    assert any("object" in s for s in errors({"processed_hb": None}))
    contract["solver"].update(requested="unknown", fallback_policy="ols")
    c = contract["processed_hb"]
    c["qc"] = None
    c["parser"] = {"nested": {"p": "TBD"}}
    c["design"].update(models=["fir_canonical"], saturated_and_trend_same_model=True)
    text = " ".join(errors(contract))
    for part in ("solver must", "fallback_policy", "non-empty qc", "parser.nested.p", "canonical-HRF", "trend columns"):
        assert part in text
    with pytest.raises(FileNotFoundError):
        schemas._load_schema("not-a-real-schema.json")
    result = schemas.validate_flow_dict({"data_semantics": {"branch": "vendor_processed_hb"}})
    assert any("absolute_unit_verified" in msg for msg in result)


@pytest.mark.parametrize(
    "weights", [[True, 0, 1], [0, 0, 0], [0, 1, float("inf")], [1, float("nan"), 0], [10**500, 0, 1]]
)
def test_nonzero_finite_fir_contrast(contract, weights):
    contract["processed_hb"]["design"]["fir_0_30_weights"] = weights
    assert any("FIR" in e for e in errors(contract))


@pytest.mark.parametrize("value", [None, "   ", "tbd", float("nan"), float("inf")])
def test_nested_placeholders_do_not_count_as_frozen(contract, value):
    contract["processed_hb"]["time_regularization"]["stages"] = [{"step": value}]
    assert any("time_regularization.stages[0].step" in e for e in errors(contract))


def test_roi_mapping_digest_shape(contract):
    ops = schemas.PROCESSED_HB_REQUIRED_OPERATIONS | {"roi_output"}
    roi = {"mapping_id": "m", "version": "1", "sha256": "a" * 64}
    contract["processed_hb"]["roi_mapping"] = roi
    assert not schemas._validate_processed_hb_contract(contract, ops)
    roi["sha256"] = "x"
    assert any("mapping_id" in e for e in schemas._validate_processed_hb_contract(contract, ops))


def test_preserve_legacy_link_identity_and_original():
    source = {"method_atoms": [{"node_type": "old"}, {"atom_type": "new"}]}
    saved = deepcopy(source)
    migrated = migration.migrate_literature_evidence_v0_1_to_v0_2(source)
    assert [x["atom_type"] for x in migrated["method_atoms"]] == ["old", "new"]
    assert source == saved
    assert migration.ensure_atom_fields({"atom_id": "id"}) == {"atom_id": "id"}
    with pytest.raises(ValueError, match="0.3.0"):
        migration.migrate_flow_schema_v0_3_to_v0_4({"schema_version": "0.2.0"})


def test_migrate_evidence_targets_without_overwriting():
    d = {
        "nodes": [{"type": "read", "template_id": "reader"}],
        "evidence_links": [{"target_node_type": "read", "type": "NodeEvidenceLink"}, {"target_atom_type": "glm"}],
    }
    result = rewrite.migrate_flow(d)
    links = result["evidence_links"]
    assert links[0]["type"] == "AtomEvidenceLink" and links[0]["target_atom_type"] == "read"
    assert links[1] == {"target_atom_type": "glm"}
    assert result["flow_atoms"][0]["template_id"] == "reader"
    assert rewrite.migrate_flow(result) == result
    assert schema._parse_version_part("12-rc1") == 12


def test_empty_migration_table(monkeypatch):
    monkeypatch.setattr(schema, "MIGRATION_TABLE", [])
    assert schema.get_latest_version() == "0.1.0"


def test_legacy_metadata_strings_are_single_evidence_ids():
    with pytest.raises(ValidationError):
        FlowNode.model_validate(17)
    atom = FlowNode(
        id="node", atom_type="x", category="data", metadata={"template_id": "t", "evidence_refs": "PMID:12"}
    )
    assert atom.template_id == "t" and atom.evidence_refs == ["PMID:12"]
    old = dict(nodes=[dict(status="quarantined", security_status="blocked"), None])
    legacy = serialization.normalize_flow_payload(old)
    assert legacy["flow_atoms"] == [{"security_status": "blocked"}, None]
    assert empty_markers.remove_unconnected_auto_empty_markers(legacy)["flow_atoms"][-1] is None


def test_empty_marker_coverage_is_idempotent_and_identifiable():
    flow = empty_markers.normalize_empty_markers({"metadata": {"order_policy": {"allow_empty_edges": True}}})
    assert empty_markers.normalize_empty_markers(flow) == flow
    graph = FlowGraph.model_validate(flow)
    assert not checklists.validate_checklist_coverage(graph, "other")
    assert any(
        r.code == "CHECKLIST_STEP_EMPTY_MARKER" for r in checklists.validate_checklist_coverage(graph, "task_glm")
    )


def test_missing_source_does_not_satisfy_checklist():
    step = checklists.FlowChecklistStep(
        "glm", "glm", True, (), (), input_requirements=("HaemoglobinData", "DesignMatrix")
    )
    a, b = node("a"), node("b")
    f = FlowGraph(flow_atoms=[a, b], edges=[edge("a", "b"), edge("absent", "b")])
    f.edges[0].source_handle = "hb_data"
    f.edges[1].source_handle = "design_matrix"
    assert checklists._input_requirement_missing(f, b, step) == ("DesignMatrix",)


@pytest.mark.parametrize("variant", ["two_inputs", "missing", "adapted", "no_port"])
def test_unknown_pass_through_does_not_infer_a_schema(variant):
    a, b = node("a"), node("b")
    b.ports[0].port_schema = "same as input"
    e = edge("a", "b")
    if variant == "two_inputs":
        b.ports.append(NodePort(name="extra", direction="in", schema="C"))
    elif variant == "missing":
        e.source = "other"
    elif variant == "adapted":
        e.adapter_id = "convert"
    else:
        e.source_handle = "absent"
    f = resolve_passthrough_schemas(FlowGraph(flow_atoms=[a, b], edges=[e]))
    assert f.flow_atoms[1].ports[0].port_schema == "same as input"


def test_legacy_glm_cannot_relabel_ambiguous_inputs():
    a, b, c = node("a"), node("b"), node("c", "first_level_glm")
    c.template_id = "atom_first_level_glm"
    c.ports[1].name = "input_data"
    c.ports[1].port_schema = "HaemoglobinData + DesignMatrix"
    f = FlowGraph(flow_atoms=[a, b, c], edges=[edge("a", "c"), edge("b", "c")])
    f.edges[0].target_handle = "input_data"
    resolved, issues = resolve_legacy_glm_ports(f)
    assert issues and resolved.edges[0].target_handle == "input_data"


def test_legacy_reference_collection_checks_types():
    def make(value):
        return FlowNode(id="a", atom_type="custom", category="data", metadata={"evidence_refs": value})

    assert make(["ref1", "ref2"]).evidence_refs == ["ref1", "ref2"]
    with pytest.raises(ValidationError, match="evidence_refs"):
        make([42])
