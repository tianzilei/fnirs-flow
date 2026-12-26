import pytest

from fnirs_flow.flow.models import FlowGraph, FlowNode, NodeCategory
from fnirs_flow.registry.combat_diagnostics import validate_combat_preflight
from fnirs_flow.registry.evidence_config import (
    AcquisitionConfig,
    AnalysisConfig,
    ConfigManager,
    MLConfig,
    PreprocessingConfig,
    QCConfig,
)
from fnirs_flow.registry.evidence_store import EvidenceStore
from fnirs_flow.registry.scenarios import ScenarioDefinition, ScenarioRegistry
from fnirs_flow.registry.validators import validate_scenario_constraints


@pytest.mark.parametrize(
    "runs",
    [
        {},
        [],
        [None],
        [{"site": "A"}],
        [{"site": float("nan"), "subject": "1"}],
        [{"site": "A", "subject": "1", "age": float("inf")}],
    ],
)
def test_preflight_does_not_count_invalid_rows_or_unknown_participants(runs):
    result = validate_combat_preflight(
        dict(subject_session_runs=runs),
        biological_covariates=["age"]
        if runs and isinstance(runs, list) and isinstance(runs[0], dict) and "age" in runs[0]
        else [],
    )
    assert not result.ready and any(r.severity == "fatal" for r in result.risks)
    if runs == [{"site": "A"}]:
        assert result.site_summary["total_subjects"] == 0


def test_subjects_not_runs_and_group_confounding():
    runs = [dict(site=site, subject=f"{site}{group}", group=group) for site in "AB" for group in "xy"]
    result = validate_combat_preflight(dict(subject_session_runs=runs * 3), min_samples_per_site=2)
    assert result.ready and result.site_summary["total_subjects"] == 4
    assert result.site_summary["site_counts"] == {"A": 2, "B": 2}
    assert not any(r.risk_id == "combat-site-confounded" for r in result.risks)
    for minimum in [True, 0, 1.5]:
        with pytest.raises(ValueError):
            validate_combat_preflight(dict(subject_session_runs=runs), min_samples_per_site=minimum)


@pytest.mark.parametrize(
    "model,values",
    [
        (AcquisitionConfig, dict(sampling_rate_hz=float("nan"))),
        (AcquisitionConfig, dict(sampling_rate_hz=0)),
        (QCConfig, dict(sci_threshold=2)),
        (QCConfig, dict(sd_distance_min_mm=30, sd_distance_max_mm=20)),
        (PreprocessingConfig, dict(filter_l_freq=0.4, filter_h_freq=0.2)),
        (PreprocessingConfig, dict(filter_h_freq=float("inf"))),
        (MLConfig, dict(cv_folds=1)),
        (AnalysisConfig, dict(multiple_comparison_alpha=1.1)),
    ],
)
def test_invalid_units_and_thresholds(model, values):
    with pytest.raises(ValueError):
        model(**values)


def test_missing_presets_never_synthesize_scientific_defaults():
    mgr = ConfigManager()
    for operation in [
        mgr.get_preprocessing_config,
        mgr.get_acquisition_config,
        mgr.get_analysis_config,
        mgr.get_qc_config,
    ]:
        with pytest.raises(ValueError):
            operation("undefined")
    mgr._presets = {}
    with pytest.raises(ValueError, match="missing"):
        mgr.get_ml_config()
    mgr._presets = {key: {"other": {}} for key in ("ml", "preprocessing", "analysis")}
    for op in [mgr.get_ml_config, mgr.get_preprocessing_config, mgr.get_analysis_config]:
        with pytest.raises(ValueError):
            op()
    mgr._presets["preprocessing"]["standard_task_pipeline"] = {"sequence": []}
    with pytest.raises(ValueError, match="sequence"):
        mgr.get_preprocessing_config()


def test_csv_reader_groups_report_items_and_filters_indirect(tmp_path):
    store = EvidenceStore()
    path = tmp_path / "papers.csv"
    assert store.load_from_csv(path) == 0
    path.write_text("record_id,item_id,method_domain,confidence\np,i1,qc,direct\np,i2,qc,weak\nq,i3,ml,direct\n")
    assert store.load_from_csv(path) == 3
    assert [i.item_id for i in store.direct_items()] == ["i1", "i3"]
    assert len(store.by_domain("qc")[0].items) == 2


def test_scenario_requirements_and_leakage_validation():
    custom = ScenarioDefinition(scenario_id="s", name="S", required_atom_types=["a"], optional_atom_types=["b"])
    assert custom.required_atom_types == ["a"] and custom.optional_atom_types == ["b"]
    registry = ScenarioRegistry()
    assert registry.detect_scenario({"uses_machine_learning": "false", "uses_hyperscanning": True}) == "hyperscanning"
    assert registry.detect_scenario({"is_real_world": True}) == "real_world"
    empty = FlowGraph(flow_atoms=[])
    for name in ["real_world", "hyperscanning", "multi_site"]:
        assert validate_scenario_constraints(empty, name)
    assert {"ml-no-features", "ml-no-model"} <= {
        r.risk_id for r in validate_scenario_constraints(empty, "machine_learning")
    }
    node = FlowNode(
        id="candidate",
        atom_type="analysis",
        category=NodeCategory.ANALYSIS,
        template_id="ml_model",
        operation="svm_classifier",
        template_snapshot={"template_id": "classifier"},
        config={"split_strategy": "subject_wise"},
    )
    graph = FlowGraph(flow_atoms=[node])

    def codes():
        return {r.risk_id for r in validate_scenario_constraints(graph, "machine_learning")}

    assert not ({"ml-no-model", "ml-leakage-risk"} & codes())
    graph.flow_atoms[0].config["split_strategy"] = " Random_Trial_Split "
    assert "ml-leakage-risk" in codes()


def test_presets_are_usable_for_valid_defaults():
    assert AnalysisConfig().frequency_band == [0.01, 0.1]
    with pytest.raises(ValueError):
        AnalysisConfig(frequency_band=[0.2, 0.01])
    assert QCConfig().sd_distance_min_mm == 10
    assert PreprocessingConfig().filter_l_freq == 0.01
    assert validate_combat_preflight(
        {
            "subject_session_runs": [
                {"subject_id": 0, "site": "A", "value": False},
                {"participant_id": "b", "site": "B", "value": 1.25},
            ]
        },
        biological_covariates=["value"],
    ).ready
