"""Scenario-specific validation rules.

MethodAtom-first: scenario requirements are matched against every identifier an
atom exposes (``atom_type``, ``template_id`` and ``operation``) plus the legacy
scenario aliases in :mod:`fnirs_flow.registry.scenarios`. A scenario requirement
may therefore be written as either a MethodAtom template ID or the canonical
atom type without producing false positives on a correctly generated flow.
"""

from __future__ import annotations

from fnirs_flow.flow.atoms import FlowAtom
from fnirs_flow.flow.models import FlowGraph
from fnirs_flow.registry.scenarios import (
    ScenarioDefinition,
    ScenarioRegistry,
    scenario_atom_aliases,
)
from fnirs_flow.validation.models import RiskItem

# Atom types/operations that identify a trainable ML model. Both the handwritten
# templates (ml_model -> ml_classification, svm_model -> ml_classification) and
# the literature-derived templates (atom_ml_classification -> classification)
# must be covered; matching only atom_type == "ml_model" never triggered.
ML_ATOM_TYPES = frozenset(
    {
        "ml_model",
        "ml_classification",
        "ml_regression",
        "classification",
        "dl_classifier",
    }
)
ML_TEMPLATE_IDS = frozenset(
    {
        "ml_model",
        "svm_model",
        "lda_model",
        "cnn_model",
        "lstm_model",
        "transformer_model",
        "decision_tree_model",
        "atom_ml_classification",
    }
)
ML_OPERATIONS = frozenset(
    {
        "ml_model",
        "ml_classification",
        "classification",
        "svm",
        "lda",
        "cnn",
        "lstm",
        "transformer",
        "decision_tree",
    }
)


def _atom_identifiers(atom: FlowAtom) -> set[str]:
    """Every vocabulary identifier an atom can be matched by."""
    identifiers = {atom.atom_type}
    if atom.template_id:
        identifiers.add(atom.template_id)
    if atom.operation:
        identifiers.add(atom.operation)
    snapshot_id = atom.template_snapshot.get("template_id") if isinstance(atom.template_snapshot, dict) else None
    if snapshot_id:
        identifiers.add(str(snapshot_id))
    return {identifier for identifier in identifiers if identifier}


def is_ml_model_atom(atom: FlowAtom) -> bool:
    """Return True when the atom trains or evaluates a machine-learning model."""
    identifiers = _atom_identifiers(atom)
    if identifiers & (ML_ATOM_TYPES | ML_TEMPLATE_IDS | ML_OPERATIONS):
        return True
    return any(
        identifier.startswith(("ml_", "dl_")) or identifier.endswith(("_classifier", "_classification"))
        for identifier in identifiers
    )


def _prohibited_split_strategies(scenario: ScenarioDefinition) -> set[str]:
    prohibited = {str(value) for value in scenario.constraints.get("prohibited", [])}
    expanded = set(prohibited)
    for value in prohibited:
        if value.endswith("_split"):
            expanded.add(value[: -len("_split")])
        else:
            expanded.add(f"{value}_split")
    return expanded


def validate_scenario_constraints(
    flow: FlowGraph,
    scenario_id: str,
    config: dict[str, str | bool | int | float | list[str]] | None = None,
) -> list[RiskItem]:
    """Validate scenario-specific constraints."""
    risks: list[RiskItem] = []
    registry = ScenarioRegistry()
    scenario = registry.get(scenario_id)

    if scenario is None:
        risks.append(
            RiskItem(
                risk_id=f"scenario-unknown-{scenario_id}",
                severity="fatal",
                domain="design",
                message=f"Unknown scenario: {scenario_id}",
                suggested_action="Choose a valid scenario type",
            )
        )
        return risks

    # Check required atoms against the full MethodAtom identifier vocabulary.
    present_identifiers: set[str] = set()
    for atom in flow.flow_atoms:
        present_identifiers.update(_atom_identifiers(atom))
    required_types = scenario.required_atom_types or scenario.required_node_types
    for required_type in required_types:
        if not (present_identifiers & scenario_atom_aliases(required_type)):
            risks.append(
                RiskItem(
                    risk_id=f"scenario-missing-atom-{scenario_id}-{required_type}",
                    severity="high",
                    domain="design",
                    affected_object=f"atom_type:{required_type}",
                    message=f"Scenario '{scenario_id}' requires atom type '{required_type}'",
                    suggested_action=f"Add a '{required_type}' atom to the flow",
                )
            )

    # Scenario-specific validation
    if scenario_id == "task":
        risks.extend(_validate_task_scenario(flow, scenario, config))
    elif scenario_id == "resting_state":
        risks.extend(_validate_resting_state_scenario(flow, scenario, config))
    elif scenario_id == "real_world":
        risks.extend(_validate_real_world_scenario(flow, scenario, config))
    elif scenario_id == "hyperscanning":
        risks.extend(_validate_hyperscanning_scenario(flow, scenario, config))
    elif scenario_id == "machine_learning":
        risks.extend(_validate_ml_scenario(flow, scenario, config))

    return risks


def _validate_task_scenario(
    flow: FlowGraph,
    scenario: ScenarioDefinition,
    config: dict[str, str | bool | int | float | list[str]] | None,
) -> list[RiskItem]:
    """Validate task-specific constraints."""
    risks: list[RiskItem] = []

    # Contrast atom is already checked via required_atom_types in main loop
    # Additional task-specific checks can be added here

    return risks


def _validate_resting_state_scenario(
    flow: FlowGraph,
    scenario: ScenarioDefinition,
    config: dict[str, str | bool | int | float | list[str]] | None,
) -> list[RiskItem]:
    """Validate resting-state specific constraints."""
    risks: list[RiskItem] = []

    # Connectivity atom is already checked via required_atom_types in main loop
    # Additional resting-state specific checks can be added here

    return risks


def _validate_real_world_scenario(
    flow: FlowGraph,
    scenario: ScenarioDefinition,
    config: dict[str, str | bool | int | float | list[str]] | None,
) -> list[RiskItem]:
    """Validate real-world specific constraints."""
    risks: list[RiskItem] = []

    # Event reconstruction atom is already checked via required_atom_types in main loop
    # Additional real-world specific checks can be added here

    return risks


def _validate_hyperscanning_scenario(
    flow: FlowGraph,
    scenario: ScenarioDefinition,
    config: dict[str, str | bool | int | float | list[str]] | None,
) -> list[RiskItem]:
    """Validate hyperscanning specific constraints."""
    risks: list[RiskItem] = []

    # Connectivity atom is already checked via required_atom_types in main loop
    # Additional hyperscanning specific checks can be added here

    return risks


def _validate_ml_scenario(
    flow: FlowGraph,
    scenario: ScenarioDefinition,
    config: dict[str, str | bool | int | float | list[str]] | None,
) -> list[RiskItem]:
    """Validate ML-specific constraints."""
    risks: list[RiskItem] = []

    # Check for feature extraction and ML model
    has_features = any("feature_extraction" in _atom_identifiers(atom) for atom in flow.flow_atoms)
    has_model = any(is_ml_model_atom(atom) for atom in flow.flow_atoms)

    if not has_features:
        risks.append(
            RiskItem(
                risk_id="ml-no-features",
                severity="high",
                domain="analysis",
                message="ML scenario requires feature extraction",
                suggested_action="Add a feature_extraction atom",
            )
        )

    if not has_model:
        risks.append(
            RiskItem(
                risk_id="ml-no-model",
                severity="high",
                domain="analysis",
                message="ML scenario requires ML model atom",
                suggested_action="Add an ml_model atom",
            )
        )

    # Check for prohibited split strategies on every ML/classification atom.
    prohibited_expanded = _prohibited_split_strategies(scenario)
    for atom in flow.flow_atoms:
        if not is_ml_model_atom(atom):
            continue
        split = str(atom.config.get("split_strategy", "")).strip().casefold()
        if split in prohibited_expanded:
            risks.append(
                RiskItem(
                    risk_id="ml-leakage-risk",
                    severity="fatal",
                    domain="analysis",
                    affected_object=f"atom:{atom.id}",
                    message=(
                        f"Prohibited split strategy: {split}. "
                        "Random or trial/window-level splits leak trials between train and test."
                    ),
                    suggested_action="Change split_strategy to subject_wise or group_wise",
                )
            )

    return risks
