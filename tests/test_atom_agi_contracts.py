"""Product-facing contracts exercised by the Atom AGI rubric."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters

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
    assert candidate["operation_contract"]["execution_route"] == "literature_candidate"
    assert candidate["default_config"] == {}


def test_dag_scheduler_rejects_unscheduled_edge_endpoints():
    from fnirs_flow.execution.dag_scheduler import DAGScheduler

    with pytest.raises(ValueError, match="unscheduled atom"):
        DAGScheduler.normalize_layers([["scheduled"]], [{"source": "absent", "target": "scheduled"}])


@pytest.fixture
def score_atom():
    if not (_ROOT / "tools/audit/evaluate_atom_agi.py").is_file():
        pytest.skip("The internal scoring tool is outside the public release")
    from tools.audit.evaluate_atom_agi import score_atom

    return score_atom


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
