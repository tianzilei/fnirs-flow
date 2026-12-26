"""Product-facing contracts exercised by the Atom AGI rubric."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.flow.migrations.legacy_glm import resolve_legacy_glm_ports
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters
from fnirs_flow.flow.serialization import load_canonical_flow
from fnirs_flow.registry.atom_templates import create_method_atom_library
from fnirs_flow.validation.api import validate_flow

_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("template_id", "operation", "options"),
    [
        ("short_channel_regression", "short_channel_regression", {"method": ["linear", "joint_ols"]}),
        ("first_level_glm", "first_level_glm", {"hrf_model": ["glover", "spm"], "noise_model": ["ols", "ar1"]}),
        ("atom_cardiac_coupling_report", "cardiac_coupling_report", {}),
        ("atom_short_channel_pca_design", "short_channel_pca_design", {}),
    ],
    ids=[
        "short_channel_regression",
        "first_level_glm",
        "atom_cardiac_coupling_report",
        "atom_short_channel_pca_design",
    ],
)
def test_atom_api_exposes_executable_contract(template_id, operation, options):
    response = TestClient(app).get("/api/atom-templates")
    assert response.status_code == 200
    template = next(row for row in response.json() if row["id"] == template_id)
    assert template["flow_atom_blueprint"]["template_id"] == template_id
    assert template["operation_contract"]["canonical_operation"] == operation
    assert template["operation_contract"]["execution_route"] == "native_adapter"
    assert template["input_ports"] and template["output_ports"]
    for parameter, expected in options.items():
        assert template["parameter_options"][parameter] == expected


def test_short_channel_method_and_normalized_contract():
    actual = resolve_builtin_parameters("short_channel_regression", {"short_channel_distance_mm": 8})
    assert actual == {"short_channel_threshold": 0.008, "method": "linear", "require_short_channels": False}
    joint = resolve_builtin_parameters("short_channel_regression", {"method": "joint_ols"})
    assert joint["method"] == "joint_ols"


def test_short_channel_rejects_unsupported_methods_and_bad_units():
    for config in ({"method": "ols"}, {"method": "combat"}, {"short_channel_threshold": "invalid"}):
        with pytest.raises(ValueError):
            resolve_builtin_parameters("short_channel_regression", config)


def test_glm_rejects_unsupported_scientific_options():
    for operation, parameters in (
        ("first_level_glm", {"noise_model": "ar2"}),
        ("build_design_matrix", {"hrf_model": "fir"}),
        ("build_design_matrix", {"drift_model": "cosine"}),
    ):
        with pytest.raises(ValueError):
            resolve_builtin_parameters(operation, parameters)


def test_design_operations_and_parameters_survive_compilation(tmp_path):
    flow = json.loads((_ROOT / "configs/demo_task_glm_real.json").read_text(encoding="utf-8"))
    design = next(row for row in flow["nodes"] if row["id"] == "design_matrix")
    contrast = next(row for row in flow["nodes"] if row["id"] == "estimate_contrast")
    design["operation"] = "design_matrix"
    design["config"] = {"hrf_model": "canonical"}
    contrast["operation"] = "contrast"
    contrast["config"] = {}
    candidates = [
        compile_flow(flow, tmp_path / "first").execution_dag,
        compile_flow(flow, tmp_path / "second").execution_dag,
    ]
    assert candidates[0].model_dump() == candidates[1].model_dump()
    atoms = candidates[0].atom_map()
    assert atoms["design_matrix"].parameters["excluded_event_conditions"] == ["15.0"]
    assert atoms["design_matrix"].parameters["hrf_model"] == "glover"
    assert atoms["design_matrix"].parameter_sources["drift_order"] == "operation_default"
    assert (
        atoms["estimate_contrast"].parameters["contrasts"][0]["conditions"]
        == atoms["design_matrix"].parameters["conditions"]
    )
    assert atoms["first_level_glm"].parameters["noise_model"] == "ols"


def test_catalogue_inventory_and_ui_contracts():
    response = TestClient(app).get("/api/atom-templates")
    assert response.status_code == 200
    catalogue = response.json()
    assert len({row["id"] for row in catalogue}) == len(catalogue)
    for item in catalogue:
        assert item["flow_atom_blueprint"]["template_id"] == item["id"]
        assert item["operation"]
        for direction in ("input_ports", "output_ports"):
            ports = item[direction]
            assert all(port["name"] and port["schema"] for port in ports)
            assert len({port["name"] for port in ports}) == len(ports)
    candidate = next(item for item in catalogue if item["id"] == "atom_stratified_channel_qc_audit")
    assert candidate["operation_contract"]["execution_route"] == "generic_scientific"
    assert candidate["default_config"] == {"sci_threshold": None, "short_channel_max_mm": None}


def test_catalog_merges_evidence_and_keeps_distinct_variants_selectable():
    client = TestClient(app)
    catalog = {item["id"]: item for item in client.get("/api/atom-templates").json()}
    legacy = {item["id"]: item for item in client.get("/api/atom-templates?include_legacy=true").json()}
    assert len({item["operation"] for item in catalog.values()}) == len(catalog)

    for primary_id, legacy_id in (
        ("first_level_glm", "atom_first_level_glm"),
        ("optical_density", "atom_optical_density"),
        ("short_channel_regression", "atom_short_channel_regression"),
        ("multiple_comparison_correction", "atom_multiple_comparison_correction"),
        ("combat_harmonization", "atom_combat_harmonization"),
        ("beer_lambert_law", "atom_mbll_conversion"),
        ("block_averaging", "atom_block_average"),
    ):
        primary = catalog[primary_id]
        assert legacy_id not in catalog
        assert legacy_id in primary["legacy_template_ids"]
        assert primary["input_ports"] == legacy[primary_id]["input_ports"]
        assert primary["output_ports"] == legacy[primary_id]["output_ports"]
        expected_refs = legacy[primary_id]["evidence_refs"] + legacy[legacy_id]["evidence_refs"]
        assert set(primary["evidence_refs"]) == set(expected_refs)
        assert primary["flow_atom_blueprint"]["evidence_refs"] == primary["evidence_refs"]

    glm = catalog["first_level_glm"]
    assert len(glm["evidence_refs"]) == 9
    assert "REF_REVIEW_B_7" in glm["evidence_refs"]
    assert "EQ_PMC11191237_01" not in glm["evidence_refs"]
    assert [port["name"] for port in glm["input_ports"]] == ["haemoglobin", "design_matrix", "qc_exclusions"]
    assert glm["input_ports"][-1]["schema"] == "QCReport"
    candidate = catalog["hb_stimulus_inference"]
    assert [p["schema"] for p in candidate["output_ports"]] == ["HbStimulusCandidates"]
    assert [port["name"] for port in glm["output_ports"]] == ["glm_results"]
    assert [port["name"] for port in legacy["atom_first_level_glm"]["output_ports"]] == ["output_data"]

    for primary_id, variant_id in (
        ("snirf_reader", "cedalion_snirf_reader"),
        ("optical_density", "cedalion_optical_density"),
        ("beer_lambert_law", "cedalion_beer_lambert"),
        ("bandpass_filter", "atom_bandpass_filter"),
        ("feature_extraction", "atom_ml_feature_extraction"),
    ):
        assert variant_id not in catalog
        variant = next(item for item in catalog[primary_id]["variants"] if item["id"] == variant_id)
        assert variant["flow_atom_blueprint"] == legacy[variant_id]["flow_atom_blueprint"]
    assert catalog.keys() >= {"bandpass_filter", "notch_filter", "atom_hpf_lpf_filter", "read_run"}


@pytest.fixture
def legacy_glm_flow():
    flow = json.loads((_ROOT / "configs/demo_task_glm_real.json").read_text(encoding="utf-8"))
    node_index = next(index for index, node in enumerate(flow["nodes"]) if node["id"] == "first_level_glm")
    legacy = create_method_atom_library().create_atom(
        "atom_first_level_glm", atom_id="first_level_glm", config_override={"hrf_model": "spm", "noise_model": "ar1"},
    )
    assert legacy is not None
    flow["nodes"][node_index] = {
        "type": legacy.atom_type,
        **legacy.model_dump(mode="json", by_alias=True, exclude_none=True),
    }
    contrast = next(node for node in flow["nodes"] if node["id"] == "estimate_contrast")
    port = next(port for port in contrast["ports"] if port["name"] == "glm_results")
    port.update(name="glm_result", schema="GLMResult")
    for edge in flow["edges"]:
        if edge["target"] == legacy.id:
            edge["target_handle"] = "input_data"
        if edge["source"] == legacy.id:
            edge["source_handle"] = "output_data"
            edge["target_handle"] = "glm_result"
    return flow


def test_legacy_glm_preserves_saved_nodes_and_compiles_typed_edges(legacy_glm_flow, tmp_path):
    original = deepcopy(legacy_glm_flow)
    saved = load_canonical_flow(legacy_glm_flow)
    assert [edge.target_handle for edge in saved.edges if edge.target == "first_level_glm"] == ["input_data"] * 2

    report = validate_flow(legacy_glm_flow)
    assert report.is_valid and not report.has_fatal_risks
    assert not any(risk.affected_object == "edge:e-glm-contrast" for risk in report.risks)
    compiled = compile_flow(legacy_glm_flow, tmp_path)
    glm = compiled.execution_dag.atom_map()["first_level_glm"]
    assert glm.template_id == "atom_first_level_glm"
    assert glm.parameters["hrf_model"] == "spm"
    assert glm.parameters["noise_model"] == "ar1"
    edges = compiled.flow_graph.edges
    assert {edge.id: edge.target_handle for edge in edges if edge.target == glm.atom_id} == {
        "e-mbll-glm": "haemoglobin",
        "e-design-glm": "design_matrix",
    }
    assert [(edge.id, edge.source_handle, edge.target_handle) for edge in edges if edge.source == glm.atom_id] == [
        ("e-glm-contrast", "glm_results", "glm_result"),
    ]
    assert resolve_legacy_glm_ports(compiled.flow_graph) == (compiled.flow_graph, [])
    assert legacy_glm_flow == original


def test_bandpass_variant_updates_downstream_port_type_without_changing_saved_flow(tmp_path):
    flow = json.loads((_ROOT / "configs/demo_task_glm_real.json").read_text(encoding="utf-8"))
    variant = create_method_atom_library().create_atom("atom_bandpass_filter", atom_id="hb-bandpass")
    assert variant is not None
    flow["nodes"].append(
        {"type": variant.atom_type, **variant.model_dump(mode="json", by_alias=True, exclude_none=True)}
    )
    edge = next(edge for edge in flow["edges"] if edge["id"] == "e-mbll-glm")
    flow["edges"].append({
        **edge, "id": "e-mbll-hb-bandpass", "target": variant.id, "target_handle": "input_data",
    })
    edge.update(source=variant.id, source_handle="output_data")

    report = validate_flow(flow)
    assert report.is_valid and not report.has_fatal_risks
    result = compile_flow(flow, tmp_path)
    assert any(
        link["id"] == "e-mbll-glm" and link["source_handle"] == "output_data" for link in result.execution_dag.edges
    )
    compiled_variant = next(atom for atom in result.flow_graph.flow_atoms if atom.id == variant.id)
    assert compiled_variant.ports[-1].port_schema == "HaemoglobinData"
    assert flow["nodes"][-1]["ports"][-1]["schema"] == "same as input"


@pytest.mark.parametrize("duplicate", [False, True])
def test_legacy_glm_requires_review_for_missing_or_ambiguous_inputs(legacy_glm_flow, tmp_path, duplicate):
    edges = legacy_glm_flow["edges"]
    if duplicate:
        haemoglobin = next(edge for edge in edges if edge["id"] == "e-mbll-glm")
        edges.append({**haemoglobin, "id": "another-haemoglobin"})
    else:
        edges[:] = [edge for edge in edges if edge["id"] != "e-design-glm"]
    report = validate_flow(legacy_glm_flow)
    assert not report.is_valid
    assert any("legacy First-Level GLM input that needs review" in error for error in report.errors)
    with pytest.raises(ValueError, match="legacy First-Level GLM input that needs review"):
        compile_flow(legacy_glm_flow, tmp_path)


def test_dag_scheduler_rejects_unscheduled_edge_endpoints():
    from fnirs_flow.execution.dag_scheduler import DAGScheduler

    with pytest.raises(ValueError, match="unscheduled atom"):
        DAGScheduler.normalize_layers([["scheduled"]], [{"source": "absent", "target": "scheduled"}])


@pytest.fixture
def score_atom():
    from functools import partial

    from tests.atom_scoring import score_atom as score_evidence

    # The test cohort is explicit and independent of the internal inventory.
    authored = frozenset({"plv_connectivity", "cedalion_optical_density"})
    return partial(score_evidence, baseline=authored)


def test_unmeasured_atom_receives_no_numeric_score(score_atom):
    outcomes = {"test_catalogue_inventory_and_ui_contracts": "passed"}
    report = score_atom("atom_stratified_channel_qc_audit", outcomes, candidate=True)
    assert report["status"] == "evidence_candidate"
    assert report["score"] is None
    assert report["measured_weight"] == 15
    assert report["dimensions"]["reference_result"]["status"] == "unmeasured"


def test_short_channel_score_requires_both_method_receipts(score_atom):
    outcomes = dict.fromkeys([
        "test_catalogue_inventory_and_ui_contracts",
        "test_atom_api_exposes_executable_contract[short_channel_regression]",
        "test_short_channel_method_and_normalized_contract",
        "test_short_channel_rejects_unsupported_methods_and_bad_units",
        "test_existing_short_channel_reference_and_provenance[linear]",
    ], "passed")
    assert score_atom("short_channel_regression", outcomes, candidate=False)["status"] == "partially_measured"
    outcomes["test_existing_short_channel_reference_and_provenance[joint_ols]"] = "passed"
    assert score_atom("short_channel_regression", outcomes, candidate=False)["score"] == 100


def test_operation_proof_cannot_score_an_unexecuted_template(score_atom):
    template = "plv_connectivity"
    operation = "plv"
    outcomes = dict.fromkeys(
        (
            f"test_atom_instance_and_execution_contract[{template}]",
            f"test_atom_manifest_and_template_identity[{template}]",
            f"test_priority_runtime_reference[{operation}]",
            f"test_priority_runtime_rejects[{operation}]",
            "test_catalogue_inventory_and_ui_contracts",
        ),
        "passed",
    )
    result = score_atom(template, outcomes, candidate=False, operation=operation, route="generic_scientific")
    assert result["status"] == "operation_verified"
    assert result["score"] is None
    assert result["dimensions"]["traceability"]["status"] == "unmeasured"
    witness = result["template_execution"]["case"]
    outcomes[witness] = "passed"
    result = score_atom(template, outcomes, candidate=False, operation=operation, route="generic_scientific")
    assert result["status"] == "qualified"
    assert result["score"] == 100


def test_mne_fixture_cannot_qualify_a_cedalion_binding(score_atom):
    outcomes = dict.fromkeys(
        (
            "test_native_runtime_reference[optical_density]",
            "test_native_runtime_rejects[optical_density]",
        ),
        "passed",
    )
    result = score_atom(
        "cedalion_optical_density",
        outcomes,
        candidate=False,
        operation="optical_density",
        route="native_adapter",
        backend="cedalion",
    )
    assert result["dimensions"]["reference_result"]["status"] == "unmeasured"
    assert result["score"] is None
