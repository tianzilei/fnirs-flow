"""Tests for the AI draft flow generator."""

from __future__ import annotations

import pytest

from fnirs_flow.ai.draft_generator import generate_draft_flow
from fnirs_flow.validation.api import validate_flow


class TestDraftGenerator:
    def test_unknown_scenario_raises(self):
        with pytest.raises(ValueError, match="Unknown scenario: nonexistent"):
            generate_draft_flow("nonexistent")

    def test_task_scenario_generates_canonical_atoms(self):
        flow = generate_draft_flow("task")
        assert "nodes" not in flow
        assert len(flow["flow_atoms"]) > 0
        for atom in flow["flow_atoms"]:
            assert "id" in atom
            assert "atom_type" in atom
            assert "type" not in atom
            assert "label" in atom

    def test_task_scenario_uses_executable_default_templates(self):
        flow = generate_draft_flow("task")
        node_ids = {node["id"] for node in flow["flow_atoms"]}
        template_ids = {node["template_id"] for node in flow["flow_atoms"]}
        assert "n_read_run" in node_ids
        assert "tddr_motion_correction" in template_ids
        assert "bandpass_filter" in template_ids
        assert all(node["readiness_status"] != "not_configured" for node in flow["flow_atoms"])

    def test_dataset_discovery_draft_config_has_no_source_kind(self):
        flow = generate_draft_flow("task", data_format="bids-snirf")
        dataset_node = next(node for node in flow["flow_atoms"] if node["template_id"] == "dataset_discovery")
        assert dataset_node["config"] == {"dataset_id": ""}

    def test_required_atoms_connect_only_compatible_ports(self):
        flow = generate_draft_flow("task")
        nodes = {node["id"]: node for node in flow["flow_atoms"]}
        assert flow["edges"]
        for edge in flow["edges"]:
            source_ports = {
                port["name"]: port["schema"]
                for port in nodes[edge["source"]]["ports"]
                if port["direction"] == "out"
            }
            target_ports = {
                port["name"]: port["schema"]
                for port in nodes[edge["target"]]["ports"]
                if port["direction"] == "in"
            }
            assert source_ports[edge["source_handle"]] == target_ports[edge["target_handle"]]

    def test_task_draft_has_no_schema_or_graph_errors(self):
        report = validate_flow(generate_draft_flow("task"))
        assert report.errors == []
        assert report.warnings == []

    def test_task_draft_has_no_fatal_risks_after_human_confirmation(self):
        flow = generate_draft_flow("task")
        ai = flow["metadata"]["ai_generation"]
        ai["confirmed_parameters"] = list(ai["requires_user_confirmation"])
        ai["confirmed_by"] = "reviewer"
        ai["confirmed_at"] = "2026-07-15T00:00:00+00:00"
        ai["not_used_for_execution"] = False
        report = validate_flow(flow)
        assert [risk.message for risk in report.risks if risk.severity == "fatal"] == []

    def test_supported_non_task_scenario_includes_run_reader(self):
        flow = generate_draft_flow("resting_state")
        node_ids = {node["id"] for node in flow["flow_atoms"]}
        assert "n_read_run" in node_ids
        assert "n_optical_density" in node_ids

        report = validate_flow(flow)
        assert report.warnings == []

    def test_missing_required_templates_fail_explicitly(self):
        with pytest.raises(ValueError, match="unavailable required MethodAtom templates"):
            generate_draft_flow("real_world")

    def test_scenarios_with_external_required_inputs_fail_explicitly(self):
        for scenario in ("machine_learning", "multi_site"):
            with pytest.raises(ValueError, match="requires inputs not available"):
                generate_draft_flow(scenario)

    def test_hyperscanning_draft_binds_the_built_in_inputs(self):
        flow = generate_draft_flow("hyperscanning")
        assert flow["flow_atoms"]
        assert flow["edges"]

    def test_high_impact_atoms_marked_for_review(self):
        flow = generate_draft_flow("task")
        high_impact = {"motion_correction", "filtering", "design_matrix", "first_level_glm", "contrast"}
        for atom in flow["flow_atoms"]:
            if atom["atom_type"] in high_impact:
                assert atom.get("requires_review")
                assert atom["readiness_status"] == "needs_attention"

    def test_assumptions_include_format_and_conditions(self):
        flow = generate_draft_flow("task", data_format="bids-snirf", conditions=["left", "right"])
        assumptions = flow["metadata"]["ai_generation"]["assumptions"]
        assert any("bids-snirf" in a for a in assumptions)
        assert any("left" in a and "right" in a for a in assumptions)

    def test_confirmations_for_high_impact_atoms(self):
        flow = generate_draft_flow("task")
        confirmations = flow["metadata"]["ai_generation"]["requires_user_confirmation"]
        assert len(confirmations) > 0
        assert any("motion_correction" in c for c in confirmations)
        assert any("filtering" in c for c in confirmations)

    def test_metadata_ai_generation_block(self):
        flow = generate_draft_flow("task", model_name="test-model")
        ai = flow["metadata"]["ai_generation"]
        assert ai["generated_by"] == "generative_ai"
        assert ai["model"] == "test-model"
        assert ai["created_at"]  # non-empty
        assert ai["not_used_for_execution"]

    def test_flow_id_prefix(self):
        flow = generate_draft_flow("task")
        assert flow["flow_id"].startswith("draft-task-")

    def test_not_used_for_execution_always_true(self):
        flow = generate_draft_flow("task")
        assert flow["metadata"]["ai_generation"]["not_used_for_execution"]
        flow2 = generate_draft_flow("resting_state")
        assert flow2["metadata"]["ai_generation"]["not_used_for_execution"]

    def test_user_confirmations_merged(self):
        flow = generate_draft_flow("task", user_confirmations=["custom check"])
        confirmations = flow["metadata"]["ai_generation"]["requires_user_confirmation"]
        assert "custom check" in confirmations

    def test_custom_assumptions_merged(self):
        flow = generate_draft_flow("task", assumptions=["Special protocol"])
        assumptions = flow["metadata"]["ai_generation"]["assumptions"]
        assert "Special protocol" in assumptions

    def test_study_name_in_flow(self):
        flow = generate_draft_flow("task", study_name="My Study")
        assert flow["name"] == "My Study"
        assert "ai-generated" in flow["metadata"]["tags"]
