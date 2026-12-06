"""Tests for scenario definitions, registry, and validation."""

from __future__ import annotations

from fnirs_flow.ai.draft_generator import generate_draft_flow
from fnirs_flow.flow.models import FlowGraph, FlowNode, NodeCategory
from fnirs_flow.flow.serialization import load_canonical_flow
from fnirs_flow.registry.node_library import create_builtin_library
from fnirs_flow.registry.scenarios import (
    ALL_SCENARIOS,
    MACHINE_LEARNING_SCENARIO,
    MULTI_SITE_SCENARIO,
    RESTING_STATE_SCENARIO,
    SCENARIO_NODE_TEMPLATES,
    TASK_SCENARIO,
    ScenarioRegistry,
    scenario_atom_aliases,
)
from fnirs_flow.registry.validators import validate_scenario_constraints
from fnirs_flow.validation.api import validate_flow


class TestScenarioRegistry:
    def test_builtin_scenarios(self):
        registry = ScenarioRegistry()
        assert len(registry.list_ids()) == 6

    def test_get_scenario(self):
        registry = ScenarioRegistry()
        task = registry.get("task")
        assert task is not None
        assert task.name == "Task-Based fNIRS"

    def test_detect_scenario_task(self):
        registry = ScenarioRegistry()
        config = {"uses_resting_state": False, "is_real_world": False}
        assert registry.detect_scenario(config) == "task"

    def test_detect_scenario_resting(self):
        registry = ScenarioRegistry()
        config = {"uses_resting_state": True}
        assert registry.detect_scenario(config) == "resting_state"

    def test_detect_scenario_ml(self):
        registry = ScenarioRegistry()
        config = {"uses_machine_learning": True}
        assert registry.detect_scenario(config) == "machine_learning"

    def test_detect_scenario_multi_site(self):
        registry = ScenarioRegistry()
        # Multi-site scenario should be detectable
        assert registry.get("multi_site") is not None


class TestScenarioDefinitions:
    def test_task_required_nodes(self):
        assert "dataset_discovery" in TASK_SCENARIO.required_node_types
        assert "first_level_glm" in TASK_SCENARIO.required_node_types

    def test_resting_state_required_nodes(self):
        assert "connectivity_analysis" in RESTING_STATE_SCENARIO.required_node_types

    def test_ml_constraints(self):
        assert "subject_wise" in MACHINE_LEARNING_SCENARIO.constraints["split_strategies"]
        assert "random_trial_split" in MACHINE_LEARNING_SCENARIO.constraints["prohibited"]
        assert "random" in MACHINE_LEARNING_SCENARIO.constraints["prohibited"]
        assert "trial_wise" in MACHINE_LEARNING_SCENARIO.constraints["prohibited"]

    def test_multi_site_required_nodes(self):
        assert "site_metadata_extraction" in MULTI_SITE_SCENARIO.required_node_types
        assert "site_level_qc" in MULTI_SITE_SCENARIO.required_node_types
        assert "combat_harmonization" in MULTI_SITE_SCENARIO.required_node_types

    def test_multi_site_constraints(self):
        assert "combat" in MULTI_SITE_SCENARIO.constraints["harmonization_methods"]
        assert MULTI_SITE_SCENARIO.constraints["min_sites"] == 2


class TestScenarioValidation:
    def _make_flow(self, node_types: list[str]) -> FlowGraph:
        atoms = [
            FlowNode(
                id=f"n{i}",
                atom_type=nt,
                category=NodeCategory.ANALYSIS,
            )
            for i, nt in enumerate(node_types)
        ]
        return FlowGraph(flow_atoms=atoms)

    def test_task_missing_contrast(self):
        flow = self._make_flow(["dataset_discovery", "study_design", "first_level_glm"])
        risks = validate_scenario_constraints(flow, "task")
        assert any("contrast" in r.message.lower() for r in risks)

    def test_task_complete(self):
        flow = self._make_flow(
            [
                "dataset_discovery",
                "study_design",
                "event_extraction",
                "optical_density",
                "motion_correction",
                "filtering",
                "beer_lambert_law",
                "design_matrix",
                "first_level_glm",
                "contrast",
            ]
        )
        risks = validate_scenario_constraints(flow, "task")
        # Should have no high/fatal risks
        serious = [r for r in risks if r.severity in ("high", "fatal")]
        assert len(serious) == 0

    def test_resting_missing_connectivity(self):
        flow = self._make_flow(["dataset_discovery", "optical_density"])
        risks = validate_scenario_constraints(flow, "resting_state")
        assert any("connectivity" in r.message.lower() for r in risks)

    def test_ml_prohibited_split(self):
        flow = self._make_flow(
            [
                "dataset_discovery",
                "optical_density",
                "feature_extraction",
                "ml_model",
            ]
        )
        # Set prohibited split strategy
        for node in flow.flow_atoms:
            if node.atom_type == "ml_model":
                node.config = {"split_strategy": "random_trial"}

        risks = validate_scenario_constraints(flow, "machine_learning")
        assert any("leakage" in r.message.lower() or "prohibited" in r.message.lower() for r in risks)
        assert any(r.severity == "fatal" for r in risks)

    def test_unknown_scenario(self):
        flow = self._make_flow(["dataset_discovery"])
        risks = validate_scenario_constraints(flow, "nonexistent")
        assert any("unknown" in r.message.lower() for r in risks)


class TestScenarioNodeTemplates:
    def test_resting_state_templates(self):
        templates = SCENARIO_NODE_TEMPLATES.get("resting_state", [])
        assert len(templates) > 0
        assert any(t.template_id == "connectivity_analysis" for t in templates)

    def test_ml_templates(self):
        templates = SCENARIO_NODE_TEMPLATES.get("machine_learning", [])
        assert len(templates) == 2
        assert any(t.template_id == "feature_extraction" for t in templates)
        assert any(t.template_id == "ml_model" for t in templates)

    def test_multi_site_templates(self):
        templates = SCENARIO_NODE_TEMPLATES.get("multi_site", [])
        assert len(templates) == 4
        assert any(t.template_id == "site_metadata_extraction" for t in templates)
        assert any(t.template_id == "site_level_qc" for t in templates)
        assert any(t.template_id == "combat_harmonization" for t in templates)
        assert any(t.template_id == "batch_effect_diagnostics" for t in templates)


def _confirm_ai(flow: dict) -> None:
    ai = flow["metadata"]["ai_generation"]
    ai["confirmed_parameters"] = list(ai["requires_user_confirmation"])
    ai["confirmed_by"] = "reviewer"
    ai["confirmed_at"] = "2026-07-15T00:00:00+00:00"
    ai["not_used_for_execution"] = False


class TestAdvertisedScenarioGeneration:
    def test_registry_advertises_every_defined_scenario(self):
        registry = ScenarioRegistry()
        assert registry.list_ids() == sorted(scenario.scenario_id for scenario in ALL_SCENARIOS)

    def test_every_advertised_scenario_generates_a_valid_draft(self):
        """The advertised list must only contain scenarios that generate valid drafts."""
        for scenario_id in ScenarioRegistry().list_ids():
            flow = generate_draft_flow(scenario_id)
            scenario_risks = validate_scenario_constraints(load_canonical_flow(flow), scenario_id)
            serious = [risk for risk in scenario_risks if risk.severity in {"high", "fatal"}]
            assert not serious, (scenario_id, [risk.message for risk in serious])

            _confirm_ai(flow)
            report = validate_flow(flow, scenario_id)
            assert report.errors == [], (scenario_id, report.errors)
            blocking = [risk for risk in report.risks if risk.severity == "fatal" or risk.risk_id == "ml-leakage-risk"]
            assert not blocking, (scenario_id, [(risk.risk_id, risk.message) for risk in blocking])

    def test_every_required_identifier_resolves_in_the_builtin_library(self):
        library = create_builtin_library()
        known: set[str] = set()
        for template in library.all():
            known.update(
                identifier
                for identifier in (template.template_id, template.atom_type, template.operation)
                if identifier
            )
        for scenario in ALL_SCENARIOS:
            for required in scenario.required_atom_types or scenario.required_node_types:
                assert known & scenario_atom_aliases(required), (scenario.scenario_id, required)

    def test_real_template_flow_has_no_scenario_false_positives(self):
        library = create_builtin_library()
        template_ids = [
            "dataset_discovery",
            "study_design",
            "event_extraction",
            "optical_density",
            "tddr_motion_correction",
            "bandpass_filter",
            "beer_lambert_law",
            "design_matrix",
            "first_level_glm",
            "contrast",
        ]
        atoms = [
            library.create_atom(template_id, atom_id=f"n_{index}") for index, template_id in enumerate(template_ids)
        ]
        flow = FlowGraph(flow_atoms=atoms)

        risks = validate_scenario_constraints(flow, "task")

        serious = [risk for risk in risks if risk.severity in {"high", "fatal"}]
        assert serious == [], [risk.message for risk in serious]


class TestMLLeakageValidation:
    @staticmethod
    def _ml_flow(split_strategy: str) -> FlowGraph:
        library = create_builtin_library()
        template_ids = [
            "dataset_discovery",
            "read_run",
            "optical_density",
            "tddr_motion_correction",
            "bandpass_filter",
            "beer_lambert_law",
            "feature_extraction",
            "ml_model",
        ]
        atoms = [
            library.create_atom(template_id, atom_id=f"n_{index}") for index, template_id in enumerate(template_ids)
        ]
        flow = FlowGraph(flow_atoms=atoms)
        model = next(atom for atom in flow.flow_atoms if atom.template_id == "ml_model")
        model.config["split_strategy"] = split_strategy
        return flow

    def test_real_ml_template_leaking_split_is_detected(self):
        # The handwritten template's atom_type is ml_classification, not ml_model.
        for split in ("random_trial_split", "random_window_split", "random", "trial_wise"):
            risks = validate_scenario_constraints(self._ml_flow(split), "machine_learning")

            leakage = [risk for risk in risks if risk.risk_id == "ml-leakage-risk"]
            assert leakage, split
            assert leakage[0].severity == "fatal"

    def test_real_ml_template_subject_wise_split_is_not_flagged(self):
        risks = validate_scenario_constraints(self._ml_flow("subject_wise"), "machine_learning")

        assert not [risk for risk in risks if risk.risk_id == "ml-leakage-risk"]
        assert not [risk for risk in risks if risk.risk_id == "ml-no-model"]
