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
        from fnirs_flow.registry.atom_templates import create_method_atom_library

        direct = create_method_atom_library().get("atom_first_level_glm")
        refs = set(nodes["n_first_level_glm"]["evidence_refs"])
        assert refs == set(direct.evidence_refs)
        assert refs.isdisjoint(direct.metadata["background_refs"])
        assert {
            edge["target_handle"]
            for edge in flow["edges"] if edge["target"] == "n_first_level_glm"
        } == {"haemoglobin", "design_matrix"}
        assert any(
            edge["source"] == "n_first_level_glm" and edge["source_handle"] == "glm_results"
            for edge in flow["edges"]
        )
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
        atoms = {atom["id"]: atom for atom in flow["flow_atoms"]}
        for atom_id in (
            "n_motion_correction", "n_filtering", "n_design_matrix", "n_first_level_glm", "n_contrast",
            "n_bad_channel_detection", "n_beer_lambert_law", "n_short_channel_regression",
        ):
            assert "requires_review" not in atoms[atom_id]
            assert atoms[atom_id]["readiness_status"] == "needs_attention"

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
        assert set(confirmations) >= {
            "Confirm n_bad_channel_detection.sci_threshold = 0.8",
            "Confirm n_bad_channel_detection.cv_threshold = 0.15",
            "Confirm n_bad_channel_detection.snr_threshold = 2.0",
            "Confirm n_beer_lambert_law.ppf = 6.0",
            "Confirm n_short_channel_regression.short_channel_threshold = 0.01 m",
            'Confirm n_short_channel_regression.method = "joint_ols"',
            "Confirm n_short_channel_regression.require_short_channels = false",
        }

    def test_legacy_project_approval_without_parameter_reviews_requires_renewal(self):
        from fnirs_flow.flow.serialization import load_canonical_flow

        flow = generate_draft_flow("task")
        ai = flow["metadata"]["ai_generation"]
        ai.pop("parameter_review_items")
        ai.update(
            base_flow_version="legacy",
            requires_user_confirmation=["General review"],
            confirmed_parameters=["General review"],
            confirmed_by="Reviewer",
            confirmed_at="2026-12-11T10:00:00Z",
            not_used_for_execution=False,
        )
        ai["confirmed_flow_sha256"] = load_canonical_flow(flow).ai_confirmation_digest()
        assert any(risk.code == "AI_CONFIRMATION_STALE" for risk in validate_flow(flow).risks)

    @pytest.mark.parametrize(("atom_id", "parameters"), [
        ("n_bad_channel_detection", {"snr_threshold": -1}),
        ("n_beer_lambert_law", {"ppf": -1}),
        ("n_beer_lambert_law", {"ppf": [6.0, 0.0]}),
        ("n_short_channel_regression", {"short_channel_threshold": 1.0}),
    ])
    def test_invalid_high_impact_parameters_fail_flow_validation(self, atom_id, parameters):
        flow = generate_draft_flow("task")
        atom = next(atom for atom in flow["flow_atoms"] if atom["id"] == atom_id)
        atom["config"].update(parameters)
        report = validate_flow(flow)
        assert not report.is_valid
        assert any(next(iter(parameters)) in error for error in report.errors)

    def test_metadata_ai_generation_block(self):
        flow = generate_draft_flow("task", model_name="test-model")
        ai = flow["metadata"]["ai_generation"]
        assert ai["generated_by"] == "template_based"
        assert ai["generation_source"] == "template"
        assert ai["model"] == "template_based"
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
        assert "template-draft" in flow["metadata"]["tags"]
