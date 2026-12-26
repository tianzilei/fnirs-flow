"""Reports must preserve missingness, identity and actual scientific settings."""

import math

import pytest

from fnirs_flow.domain.artifacts import ProvenanceRecord
from fnirs_flow.domain.paths import normalize_project_relative_path
from fnirs_flow.domain.project_flow import _iter_path_field_values
from fnirs_flow.exporters import reports, reproducibility
from fnirs_flow.exporters.inclusion_audit import InclusionAuditor, SubjectDemographics, write_inclusion_audit_report
from fnirs_flow.flow.atoms import CapabilityManifest, ExecutableTrustLevel
from fnirs_flow.flow.models import FlowNode, NodeCategory
from fnirs_flow.reporting.analysis_methods import MethodStep, render_methods
from fnirs_flow.reporting.methods import generate_methods_section
from fnirs_flow.reporting.processed_methods import processed_methods
from fnirs_flow.security.checks import validate_custom_node_safety
from fnirs_flow.settings import Settings, SettingsValidationError


def test_absent_sci_never_enters_denominator(tmp_path):
    subjects = [
        SubjectDemographics(subject_id=str(i), fields={"age": age, "sex": "X"})
        for i, age in enumerate([None, 20, 20, 20, 20, 20, 20, 20])
    ]
    qc = {str(i): {"sci_mean": k} for i, k in enumerate([0.5, 1.0, 1e-16, -1.0, None, math.nan])}
    qc["6"] = {}
    auditor = InclusionAuditor()
    result = auditor.audit(subjects, qc)
    stats = result.signal_quality_by_group["age_20"]
    assert stats["n_subjects"] == 3
    assert stats["mean_sci"] == 1e-16 / 3
    assert result.signal_quality_by_group["sex_X"]["n_subjects"] == 4
    assert result.subjects_with_missing_fields == 1
    assert "age_None" not in result.signal_quality_by_group
    assert "low mean SCI" in write_inclusion_audit_report(result, tmp_path).read_text()
    empty = auditor.audit([])
    assert empty.risks[0].risk_id == "inclusion-no-subjects"
    assert "Recommendations" not in write_inclusion_audit_report(empty, tmp_path).read_text()
    complete = auditor.audit([subjects[1]])
    assert "## Risks" not in write_inclusion_audit_report(complete, tmp_path).read_text()


@pytest.mark.parametrize("sci", [2.0, True, "missing", float("inf")])
def test_sci_is_a_correlation(sci):
    with pytest.raises(ValueError, match="SCI"):
        InclusionAuditor().audit([SubjectDemographics(subject_id="x", fields={"age": 25})], {"x": {"sci_mean": sci}})


def test_missing_values_and_duplicate_participants():
    subjects = [
        SubjectDemographics(subject_id=str(i), fields={"age": value, "sex": "X"})
        for i, value in enumerate([20, float("nan"), "  "])
    ]
    result = InclusionAuditor().audit(subjects)
    assert result.field_completeness["age"] == 1 / 3 and result.subjects_with_missing_fields == 2
    with pytest.raises(ValueError, match="subject"):
        InclusionAuditor().audit(subjects * 2)


def test_report_paths_and_failures(tmp_path):
    full = dict(subject="01", session="01", run="01", errors=["overflow"], status="failed")
    paths = reports.generate_all_reportlets([full, {}, dict(subject="01")], tmp_path)
    assert len(paths) == 3 and "overflow" in paths[-1].read_text()
    with pytest.raises(ValueError, match="Invalid"):
        reports.generate_subject_reportlet("bad\n", [], tmp_path)
    assert "Failed Runs" not in reports.generate_run_report({}, tmp_path).read_text()
    plan = reports.generate_analysis_plan({"analysis_atoms": [{"atom_id": "contrast"}]}, tmp_path)
    assert "contrast" in plan.read_text()
    runs = [dict(full, task="left"), dict(full, task="right", errors=["different"])]
    paths = reports.generate_all_reportlets(runs, tmp_path)
    assert len(paths) == len(set(paths)) == 4
    assert "overflow" in paths[-2].read_text() and "different" in paths[-1].read_text()
    with pytest.raises(ValueError, match="Duplicate"):
        reports.generate_all_reportlets([full, full], tmp_path)


def test_snapshots_are_immutable_after_capture():
    flow = {"name": "A", "values": [1]}
    plan = {"conditions": ["A"]}
    log = [{"weights": [1]}]
    snapshot = reproducibility.generate_reproducibility_manifest(flow, plan, log)
    record = ProvenanceRecord()
    record.set_design_anchor(commit_id="abc")
    record.log("step", plan)
    flow["values"].clear()
    log[0]["weights"].append(3)
    plan["conditions"].clear()
    assert snapshot["config_snapshot"]["plan"]["conditions"] == ["A"]
    assert snapshot["config_snapshot"]["flow"]["values"] == [1]
    assert snapshot["processing_log"] == [{"weights": [1]}]
    assert record.all()[0]["commit_id"] == "abc" and record.all()[0]["parameters"]["conditions"] == ["A"]


def test_methods_preserve_zero_and_named_parameters():
    report = generate_methods_section(
        {"acquisition": {"device": "example", "source_detector_distance": 30}},
        {"sci_threshold": 0, "n_channels_excluded": 0, "n_subjects_excluded": 0},
        {"filter": {"l_freq": 0.01, "h_freq": 0.3}, "mbll": True, "short_channel_regression": True},
        {"hrf_model": "glover", "contrasts": ["R-L"], "roi_definition": "atlas"},
        ["fixture"],
    )
    for phrase in (
        "30 mm",
        "fixture",
        "Channels excluded: 0",
        "threshold: 0",
        "quality: 0",
        "glover",
        "R-L",
        "0.01-0.3",
        "Short-channel",
    ):
        assert phrase in report
    text = generate_methods_section(
        {"acquisition": {"device": "x"}},
        {"n_subjects_excluded": 1},
        {"motion_correction": "tddr", "filter": "unknown"},
        {"contrasts": "R"},
    )
    assert "bandpass" not in text and "tddr" in text
    assert "not specified" not in generate_methods_section({}, analysis_params={"roi_definition": "atlas"})


def test_no_contrast_terms_for_an_unaligned_design():
    steps = [
        MethodStep(op, op, "mne_nirs", "run", settings, ("doi:10.5555/unknown",), [1])
        for op, settings in [
            ("estimate_contrast", {"contrasts": [{"name": "effect", "conditions": ["A", "B"], "weights": [1]}]}),
            ("hb_stimulus_inference", {"score_mode": "cbsi", "short_regression": "none"}),
            ("build_design_matrix", {"drift_order": 0, "high_pass": 0}),
        ]
    ]
    text = render_methods("summary", steps, 1, [], [])
    for phrase in ("Execution ID", "nearest short", "cosine regressors", "polynomial drift", "× A"):
        assert phrase not in text
    assert "effect" in text and "10.5555/unknown" in text


def test_window_report_counts_distinct_windows():
    rows = {k: [] for k in ("runs", "estimates", "events", "contrasts", "provenance")}
    rows["designs"] = [{"model_id": "glm_conditions_canonical_td_v1"}]
    rows["window_features"] = [dict(window_start_s=i, window_end_s=i + 1, feature_name="mean") for i in [*range(31), 0]]
    text = processed_methods({"fnirs_flow_version": "local"}, rows, {})
    assert "1 more windows" in text and "finite impulse" not in text and "Design-matrix columns" not in text


def test_relative_paths_and_manifest_values(monkeypatch):
    assert normalize_project_relative_path("", allow_empty=True) == ""
    for path in ["", "\\", "\\root", "folder:other"]:
        with pytest.raises(ValueError):
            normalize_project_relative_path(path)
    assert list(_iter_path_field_values(None)) == []
    assert list(_iter_path_field_values({"paths": ["relative", {"file": "child"}]})) == [
        ("$.paths[0]", "relative"),
        ("$.paths[1].file", "child"),
    ]
    node = FlowNode(
        id="input",
        atom_type="test",
        category=NodeCategory.DATA,
        execution_trust_level=ExecutableTrustLevel.PROJECT_CUSTOM,
        capability_manifest=CapabilityManifest(file_access=["data/sample.csv"]),
    )
    assert not any(r.risk_id.startswith("safety-path") for r in validate_custom_node_safety(node))
    monkeypatch.setenv("FNIRS_MEMORY_BUDGET_MB", "512")
    assert Settings.from_env().memory_budget_mb == 512
    monkeypatch.setenv("FNIRS_MEMORY_BUDGET_MB", "0")
    with pytest.raises(SettingsValidationError):
        Settings.from_env()


def test_group_identity_collision_cannot_mix_different_fields():
    subject = SubjectDemographics(subject_id="s", fields={"a_b": "c", "a": "b_c"})
    with pytest.raises(ValueError, match="Ambiguous"):
        InclusionAuditor().audit([subject], {"s": {"sci_mean": 0.0}})


@pytest.mark.parametrize("data", [[0.1] * 3, [1e308, 1e308, -1e308], [1.0, 1e-20, -1.0], [5e-324] * 3, [0.1, 0.2, 0.4]])
def test_mean_rounds_after_division(data):
    from fractions import Fraction

    import numpy as np

    from fnirs_flow.analysis.numerics import finite_mean

    expected = float(sum(map(Fraction.from_float, data)) / len(data))
    assert finite_mean(np.asarray(data)) == expected
