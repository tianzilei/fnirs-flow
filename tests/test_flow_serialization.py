import json
from pathlib import Path

import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.flow.serialization import load_canonical_flow, normalize_flow_payload, serialize_flow_payload

CONFIGS = Path(__file__).resolve().parents[1] / "configs"


def test_legacy_flow_normalizes_to_canonical_fields():
    flow = load_canonical_flow({"schema_version": "0.1.0", "flow_id": "legacy", "nodes": [], "edges": []})
    payload = serialize_flow_payload(flow)
    assert "flow_atoms" in payload
    assert "nodes" not in payload
    assert serialize_flow_payload(flow, schema_version="0.1.0")["nodes"] == []


def test_legacy_atom_type_is_converted_at_boundary():
    payload = normalize_flow_payload(
        {
            "schema_version": "0.1.0",
            "flow_id": "legacy",
            "nodes": [
                {
                    "id": "n",
                    "type": "read_run",
                    "category": "data",
                    "position": {"x": 0, "y": 0},
                }
            ],
            "edges": [],
        }
    )
    assert payload["flow_atoms"][0]["atom_type"] == "read_run"
    assert "type" not in payload["flow_atoms"][0]


@pytest.mark.parametrize(
    ("legacy", "readiness", "execution", "security"),
    [
        ("warning", "needs_attention", "not_run", "trusted"),
        ("executed", "configured", "executed", "trusted"),
        ("failed", "configured", "failed", "trusted"),
        ("quarantined", "not_configured", "not_run", "quarantined"),
    ],
)
def test_legacy_status_preserves_its_meaning(legacy, readiness, execution, security):
    flow = {
        "schema_version": "0.1.0",
        "nodes": [{"id": "read", "type": "read_run", "category": "data", "status": legacy}],
    }
    normalized = normalize_flow_payload(flow)
    assert normalize_flow_payload(normalized) == normalized
    assert flow["nodes"][0]["status"] == legacy
    atom = load_canonical_flow(normalized).flow_atoms[0]
    assert (atom.readiness_status, atom.execution_status, atom.security_status) == (readiness, execution, security)


@pytest.mark.parametrize("legacy_label", ["ar1", " AR1 "])
def test_legacy_task_glm_compiles_with_ols_and_records_the_original_label(tmp_path, legacy_label):
    flow = json.loads((CONFIGS / "demo_task_glm_real.json").read_text(encoding="utf-8"))
    flow["schema_version"] = "0.2.0"
    original = next(atom for atom in flow["nodes"] if atom["id"] == "first_level_glm")
    original["config"]["noise_model"] = legacy_label

    compiled = compile_flow(flow, tmp_path)

    glm = compiled.execution_dag.atom_map()["first_level_glm"]
    assert glm.parameters["noise_model"] == "ols"
    assert glm.parameter_sources["noise_model"] == "legacy_mne_ar1_label"
    assert original["config"]["noise_model"] == legacy_label


@pytest.mark.parametrize(
    ("version", "flow_fields", "atom_fields"),
    [
        ("0.3.0", {}, {}),
        ("0.4.0", {}, {}),
        ("0.2.0", {"solver": {"requested": "ar1"}}, {}),
        ("0.2.0", {"solver": {"requested": "ols", "confirmatory": True}}, {}),
        ("0.2.0", {"data_semantics": {"branch": "vendor_processed_hb"}}, {}),
        ("0.2.0", {}, {"origin": "project_custom"}),
        ("0.2.0", {}, {"backend_binding": {"backend_id": "cedalion", "operation": "first_level_glm"}}),
    ],
)
def test_legacy_ols_migration_excludes_other_solver_contracts(version, flow_fields, atom_fields):
    flow = {
        "schema_version": version,
        "nodes": [{"type": "first_level_glm", "config": {"noise_model": "ar1"}, **atom_fields}],
        **flow_fields,
    }
    glm = normalize_flow_payload(flow)["flow_atoms"][0]
    assert glm["config"]["noise_model"] == "ar1"
    assert "legacy_noise_model" not in glm.get("metadata", {})


def test_explicit_task_ar1_is_preserved_in_the_execution_dag(tmp_path):
    flow = json.loads((CONFIGS / "demo_task_glm_real.json").read_text(encoding="utf-8"))
    flow["schema_version"] = "0.4.0"
    glm = next(atom for atom in flow["nodes"] if atom["id"] == "first_level_glm")
    glm["config"]["noise_model"] = "ar1"

    compiled = compile_flow(flow, tmp_path)

    step = compiled.execution_dag.atom_map()["first_level_glm"]
    assert step.parameters["noise_model"] == "ar1"
    assert step.parameter_sources["noise_model"] == "flow_config"


def test_legacy_connectivity_compiles_with_only_the_effective_pearson_parameters(tmp_path):
    flow = json.loads((CONFIGS / "demo_resting_state_flow.json").read_text(encoding="utf-8"))
    dag = compile_flow(flow, tmp_path).execution_dag
    connectivity = dag.atom_map()["connectivity_analysis"]
    assert connectivity.parameters == {}
    assert any(edge["target"] == "connectivity_analysis" and edge["target_handle"] == "hb_data" for edge in dag.edges)

    node = next(atom for atom in flow["nodes"] if atom["id"] == "connectivity_analysis")
    node["config"]["metric"] = "coherence"
    with pytest.raises(ValueError, match="supports Pearson correlation"):
        compile_flow(flow, tmp_path)


def test_legacy_multisite_placeholder_reports_the_replacement_input_contract(tmp_path):
    flow = json.loads((CONFIGS / "demo_task_flow_v0_2_method_atoms.json").read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="multiple incoming edges"):
        compile_flow(flow, tmp_path)
    # Isolate the legacy migration diagnostic from the independently invalid fan-in.
    flow["edges"] = [edge for edge in flow["edges"] if edge["id"] not in {"e-mixed-contrast", "e-site-cov-contrast"}]
    with pytest.raises(ValueError, match=r"multi_site_harmonization.*combat_harmonization.*participant-level features"):
        compile_flow(flow, tmp_path)
