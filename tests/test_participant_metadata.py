from __future__ import annotations

import csv
import json

import numpy as np
import pytest

from fnirs_flow.data.group_analysis import (
    GroupContrastSpec,
    GroupDesignResult,
    build_group_design_matrix,
    compile_contrast_expression,
    compile_group_contrasts,
    fit_group_glm,
    summarize_cluster_inference,
    validate_site_group_confound,
    validate_subject_split_no_leakage,
)
from fnirs_flow.data.manifest import DataManifest, SubjectSessionRun
from fnirs_flow.data.participant_tables import (
    join_participant_metadata,
    project_combat_manifest,
    project_dpf_inputs,
    project_label_vector,
    project_outcome_vector,
    project_site_metadata,
    read_participant_table,
    validate_participant_table,
    write_participant_table_artifacts,
)


def _write_participants(path):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["participant_id", "include", "group", "age", "site"])
        writer.writerow(["sub-01", "1", "control", "24", "site_A"])
        writer.writerow(["sub-02", "1", "patient", "31", "site_B"])
        writer.writerow(["sub-03", "0", "patient", "35", "site_B"])


def test_participant_table_read_validate_and_artifacts(tmp_path):
    table_path = tmp_path / "participants.tsv"
    _write_participants(table_path)
    manifest = DataManifest(
        subject_session_runs=[
            SubjectSessionRun(subject="01", path="a.snirf"),
            SubjectSessionRun(subject="02", path="b.snirf"),
            SubjectSessionRun(subject="04", path="c.snirf"),
        ]
    )

    table = read_participant_table(table_path)
    report = validate_participant_table(table, manifest)
    bundle = write_participant_table_artifacts(table, tmp_path / "compiled", manifest=manifest)

    assert table.source.size_bytes > 0
    assert table.source.modified_at
    assert report.join_preview.matched_subjects == ["sub-01", "sub-02"]
    assert report.join_preview.unmatched_results == ["sub-04"]
    assert report.join_preview.excluded_subjects == ["sub-03"]
    assert bundle.validation_report.warnings
    assert (tmp_path / "compiled" / "participant_join_audit.csv").exists()


def test_participant_table_rejects_unsupported_suffix(tmp_path):
    table_path = tmp_path / "participants.json"
    table_path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="Participant table must be one of"):
        read_participant_table(table_path)


def test_participant_table_rejects_too_many_rows(tmp_path):
    table_path = tmp_path / "participants.tsv"
    table_path.write_text(
        "participant_id\tinclude\nsub-01\t1\nsub-02\t1\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="too many rows"):
        read_participant_table(table_path, max_rows=1)


def test_join_and_projection_helpers(tmp_path):
    table_path = tmp_path / "participants.tsv"
    _write_participants(table_path)
    table = read_participant_table(table_path)

    joined = join_participant_metadata([{"subject": "01", "beta": 1.0}, {"subject": "03", "beta": 9.0}], table)
    labels = project_label_vector(table)
    sites = project_site_metadata(table)

    assert joined["matched_subjects"] == ["sub-01", "sub-03"]
    assert joined["excluded_subjects"] == ["sub-03"]
    assert labels["labels"] == [
        {"participant_id": "sub-01", "label": "control"},
        {"participant_id": "sub-02", "label": "patient"},
    ]
    assert sites["rows"][1]["site"] == "site_B"


def test_dpf_outcome_and_combat_projection_helpers(tmp_path):
    table_path = tmp_path / "participants.tsv"
    table_path.write_text(
        (
            "participant_id\tinclude\tgroup\tage\tsite\tclinical_score\n"
            "sub-01\t1\tcontrol\t24\tsite_A\t8.5\n"
            "sub-02\t1\tpatient\t31\tsite_B\t18.0\n"
            "sub-03\t0\tpatient\t35\tsite_B\t20.0\n"
        ),
        encoding="utf-8",
    )
    table = read_participant_table(table_path)

    dpf = project_dpf_inputs(table)
    outcome = project_outcome_vector(table, "clinical_score", outcome_kind="clinical")
    combat = project_combat_manifest(table, biological_covariates=["age", "group"])

    assert dpf["type"] == "DPFInput"
    assert dpf["rows"] == [
        {"participant_id": "sub-01", "age_years": 24.0},
        {"participant_id": "sub-02", "age_years": 31.0},
    ]
    assert outcome["rows"][1]["value"] == 18.0
    assert combat["subject_session_runs"][0]["site"] == "site_A"
    assert combat["biological_covariates"] == ["age", "group"]


def test_group_design_matrix_two_sample():
    rows = [
        {"participant_id": "sub-01", "group": "control", "beta": 1.0, "roi": "motor"},
        {"participant_id": "sub-02", "group": "patient", "beta": 2.0, "roi": "motor"},
        {"participant_id": "sub-03", "group": "control", "beta": 1.5, "roi": "motor"},
        {"participant_id": "sub-04", "group": "patient", "beta": 2.5, "roi": "motor"},
    ]
    design = build_group_design_matrix(
        rows,
        design_type="two_sample_t",
    )

    assert design.column_names == ["group[control]", "group[patient]"]
    assert design.rank == 2
    assert design.design_matrix[:2] == [
        {"group[control]": 1.0, "group[patient]": 0.0},
        {"group[control]": 0.0, "group[patient]": 1.0},
    ]
    glm = fit_group_glm(design)
    assert glm.contrasts
    assert glm.corrected[0]["correction_method"] == "fdr_bh"


def test_group_design_matrix_paired_t_and_named_contrasts():
    rows = [
        {"participant_id": "sub-01", "condition": "pre", "beta": 1.0, "roi": "motor"},
        {"participant_id": "sub-01", "condition": "post", "beta": 2.0, "roi": "motor"},
        {"participant_id": "sub-02", "condition": "pre", "beta": 1.5, "roi": "motor"},
        {"participant_id": "sub-02", "condition": "post", "beta": 2.5, "roi": "motor"},
        {"participant_id": "sub-03", "condition": "pre", "beta": 2.0, "roi": "motor"},
        {"participant_id": "sub-03", "condition": "post", "beta": 4.0, "roi": "motor"},
    ]
    design = build_group_design_matrix(rows, design_type="paired_t", condition_column="condition")
    assert design.column_names == ["intercept"]
    assert [row["beta"] for row in design.analysis_table] == [1.0, 1.0, 2.0]

    glm = fit_group_glm(
        design,
        contrasts=compile_group_contrasts(
            [{"name": "post > pre", "type": "T", "expression": "intercept"}],
            design.column_names,
        ),
    )
    assert glm.contrasts[0]["contrast_name"] == "post > pre"
    assert glm.contrasts[0]["contrast_type"] == "T"


def test_compile_t_and_f_contrasts():
    columns = ["group[control]", "group[patient]", "age_centered"]
    assert compile_contrast_expression("group[patient] - group[control]", columns) == [-1.0, 1.0, 0.0]
    compiled = compile_group_contrasts(
        [
            {"name": "Patient > Control", "type": "T", "expression": "group[patient] - group[control]"},
            {"name": "Group omnibus", "type": "F", "terms": ["group"]},
        ],
        columns,
    )
    assert compiled[0].weights == [-1.0, 1.0, 0.0]
    assert compiled[1].contrast_type == "F"
    assert compiled[1].weight_matrix == [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]


def test_fit_group_glm_f_contrast():
    rows = [
        {"participant_id": "sub-01", "group": "control", "beta": 1.0, "roi": "motor"},
        {"participant_id": "sub-02", "group": "control", "beta": 1.2, "roi": "motor"},
        {"participant_id": "sub-03", "group": "control", "beta": 0.8, "roi": "motor"},
        {"participant_id": "sub-04", "group": "patient", "beta": 2.0, "roi": "motor"},
        {"participant_id": "sub-05", "group": "patient", "beta": 2.2, "roi": "motor"},
        {"participant_id": "sub-06", "group": "patient", "beta": 1.8, "roi": "motor"},
    ]
    design = build_group_design_matrix(rows, design_type="two_sample_t")
    glm = fit_group_glm(
        design,
        contrasts=compile_group_contrasts(
            [{"name": "Group omnibus", "type": "F", "terms": ["group"]}],
            design.column_names,
        ),
    )
    assert glm.contrasts[0]["contrast_type"] == "F"
    assert glm.contrasts[0]["f_value"] == pytest.approx(187.5)
    assert glm.effect_sizes[0]["effect_size_metric"] == "partial_eta_squared"


def test_group_metadata_risk_validators():
    confounded_rows = [
        {"participant_id": "sub-01", "group": "control", "site": "site_A"},
        {"participant_id": "sub-02", "group": "patient", "site": "site_B"},
    ]
    balanced_rows = [
        {"participant_id": "sub-01", "group": "control", "site": "site_A"},
        {"participant_id": "sub-02", "group": "patient", "site": "site_A"},
        {"participant_id": "sub-03", "group": "control", "site": "site_B"},
        {"participant_id": "sub-04", "group": "patient", "site": "site_B"},
    ]
    assert validate_site_group_confound(confounded_rows)
    assert not validate_site_group_confound(balanced_rows)

    validate_subject_split_no_leakage(["sub-01"], ["sub-02"])
    try:
        validate_subject_split_no_leakage(["sub-01", "sub-02"], ["sub-02"])
    except ValueError as exc:
        assert "ML_SUBJECT_LEAKAGE" in str(exc)
    else:
        raise AssertionError("Expected leakage validation to fail")


def test_full_factorial_design_matrix_includes_interactions():
    rows = [
        {"participant_id": "sub-01", "group": "control", "sex": "F", "beta": 1.0},
        {"participant_id": "sub-02", "group": "control", "sex": "M", "beta": 1.2},
        {"participant_id": "sub-03", "group": "patient", "sex": "F", "beta": 2.0},
        {"participant_id": "sub-04", "group": "patient", "sex": "M", "beta": 2.2},
    ]
    design = build_group_design_matrix(rows, design_type="full_factorial", factors=["group", "sex"])

    assert "intercept" in design.column_names
    assert "group[patient]" in design.column_names
    assert "sex[M]" in design.column_names
    assert "group[patient]:sex[M]" in design.column_names
    assert design.rank == 4


def test_repeated_mixed_design_adds_subject_proxy_columns():
    rows = [
        {"participant_id": "sub-01", "group": "control", "timepoint": "pre", "beta": 1.0},
        {"participant_id": "sub-01", "group": "control", "timepoint": "post", "beta": 1.5},
        {"participant_id": "sub-02", "group": "patient", "timepoint": "pre", "beta": 2.0},
        {"participant_id": "sub-02", "group": "patient", "timepoint": "post", "beta": 2.5},
        {"participant_id": "sub-03", "group": "control", "timepoint": "pre", "beta": 1.1},
        {"participant_id": "sub-03", "group": "control", "timepoint": "post", "beta": 1.4},
        {"participant_id": "sub-04", "group": "patient", "timepoint": "pre", "beta": 2.2},
        {"participant_id": "sub-04", "group": "patient", "timepoint": "post", "beta": 2.7},
    ]
    design = build_group_design_matrix(
        rows,
        design_type="mixed_effects",
        factors=["group"],
        within_subject_factors=["timepoint"],
        random_effects=["participant_id"],
    )

    assert "intercept" in design.column_names
    assert "timepoint[post]" in design.column_names
    assert any(column.startswith("participant_id[") for column in design.column_names)
    assert design.rank == len(design.column_names)


def test_fit_group_glm_robust_permutation_and_sensitivity():
    rows = [
        {"participant_id": "sub-01", "group": "control", "site": "A", "beta": 1.0, "roi": "motor"},
        {"participant_id": "sub-02", "group": "control", "site": "A", "beta": 1.1, "roi": "motor"},
        {"participant_id": "sub-03", "group": "control", "site": "B", "beta": 0.9, "roi": "motor"},
        {"participant_id": "sub-04", "group": "patient", "site": "B", "beta": 2.0, "roi": "motor"},
        {"participant_id": "sub-05", "group": "patient", "site": "A", "beta": 2.1, "roi": "motor"},
        {"participant_id": "sub-06", "group": "patient", "site": "B", "beta": 1.9, "roi": "motor"},
    ]
    design = build_group_design_matrix(rows, design_type="two_sample_t")
    contrasts = compile_group_contrasts(
        [{"name": "Patient > Control", "type": "T", "expression": "group[patient] - group[control]"}],
        design.column_names,
    )
    robust = fit_group_glm(design, contrasts=contrasts, covariance="hc0")
    assert robust.contrasts[0]["covariance"] == "hc0"
    with pytest.raises(ValueError, match="requires OLS covariance"):
        fit_group_glm(design, contrasts=contrasts, covariance="hc0", permutation_count=9)
    glm = fit_group_glm(
        design, contrasts=contrasts,
        permutation_count=9,
        random_seed=7,
        sensitivity_branches=[{"name": "site A only", "filter": {"site": "A"}}],
    )

    assert glm.contrasts[0]["covariance"] == "ols"
    assert 0.0 < float(glm.contrasts[0]["permutation_p_value"]) <= 1.0
    assert glm.corrected[0]["permutation_count"] == 9
    assert glm.contrasts[0]["permutation_seed"] == 7
    assert glm.contrasts[0]["permutation_chunk_size"] == 256
    assert glm.contrasts[0]["permutation_executed"] == 9
    assert glm.sensitivity and glm.sensitivity[0]["branch_name"] == "site A only"


@pytest.mark.parametrize("covariance", ["ols", "hc0", "cluster"])
@pytest.mark.parametrize("unit", [1e-9, 1e9])
def test_group_t_and_joint_f_match_reference_across_units(covariance, unit):
    from statsmodels.api import OLS

    t = np.linspace(-1, 1, 60)
    z = t**2 - np.mean(t**2)
    y = 0.1 + 0.1 * t - 0.2 * z + np.sin(np.arange(len(t))) * 0.15
    sites = np.arange(len(t)) // 4
    rows = [dict(participant_id=f"p{i}", beta=v, site=sites[i], x=t[i] * unit, z=z[i]) for i, v in enumerate(y)]
    design = build_group_design_matrix(rows, design_type="multiple_regression", covariates=["x", "z"])
    tests = [
        GroupContrastSpec(name="x", weights=[0, 1, 0]),
        GroupContrastSpec(name="joint", contrast_type="F", weight_matrix=[[0, 1, 0], [0, 0, 1]]),
    ]
    slope, joint = fit_group_glm(design, contrasts=tests, covariance=covariance, cluster_column="site").contrasts
    reference = OLS(y, np.c_[np.ones_like(t), t, z]).fit()
    if covariance == "hc0":
        reference = reference.get_robustcov_results(cov_type="HC0")
    elif covariance == "cluster":
        reference = reference.get_robustcov_results(cov_type="cluster", groups=sites, use_correction=False)
    assert slope["estimate"] * unit == pytest.approx(reference.params[1], rel=1e-10)
    assert slope["standard_error"] * unit == pytest.approx(reference.bse[1], rel=1e-10)
    assert slope["t_value"] == pytest.approx(reference.tvalues[1], rel=1e-10)
    assert joint["f_value"] == pytest.approx(reference.f_test(np.eye(3)[1:]).fvalue, rel=1e-10)


def test_group_permutation_preserves_scaled_joint_null_and_redundant_rows():
    rng = np.random.default_rng(271)
    x, z, y = rng.normal(size=(3, 32))
    results = []
    for scale in (1, 1e-10, 1e10):
        rows = [dict(participant_id=f"p{i}", beta=v, x=x[i] * scale, z=z[i]) for i, v in enumerate(y)]
        design = build_group_design_matrix(rows, design_type="multiple_regression", covariates=["x", "z"])
        contrast = GroupContrastSpec(name="joint", contrast_type="F",
                                     weight_matrix=[[0, 1, 0], [0, 0, 1], [0, 2, 0]])
        row = fit_group_glm(design, contrasts=[contrast], permutation_count=99, random_seed=42).contrasts[0]
        assert row["numerator_degrees_of_freedom"] == 2
        results.append((row["f_value"], row["permutation_p_value"]))
    np.testing.assert_allclose(results[1:], [results[0]] * 2, rtol=1e-12)


def test_exact_group_fit_does_not_enter_correction_family():
    rows = [dict(participant_id=f"p{i}", roi=roi, beta=1 if roi == "flat" else i)
            for i in range(7) for roi in ("flat", "varying")]
    fit = fit_group_glm(build_group_design_matrix(rows, design_type="one_sample_t"))
    assert [row["roi"] for row in fit.corrected] == ["varying"]
    assert fit.corrected[0]["adjusted_p_value"] == fit.corrected[0]["p_value"]
    assert fit.excluded_features[0]["reason"] == "zero_residual_variance"


def test_group_glm_rejects_feature_specific_rank_deficiency():
    rows = [
        {"participant_id": f"sub-{index}", "group": "a" if index < 4 else "b", "beta": float(index)}
        for index in range(8)
    ]
    design = build_group_design_matrix(rows, design_type="two_sample_t")
    for row in design.analysis_table:
        row["roi"] = "group-specific" if row["group"] == "a" else "other"
    with pytest.raises(ValueError, match="GROUP_GLM_RANK_DEFICIENT"):
        fit_group_glm(design)


def test_blocked_group_fit_is_reported_as_a_failed_atom(tmp_path):
    from fnirs_flow.execution.group_executor import finalize_group_model_atoms
    from fnirs_flow.execution.models import AtomExecutionResult

    group = tmp_path / "derivatives" / "group"
    group.mkdir(parents=True)
    (group / "group_glm_validation.json").write_text(json.dumps({
        "status": "blocked", "error": "GROUP_GLM_RANK_DEFICIENT: motor",
    }), encoding="utf-8")
    result = AtomExecutionResult(
        atom_id="glm", status="completed", output_handles={"status": "deferred_to_group_summary"},
        provenance={"operation": "group_level_glm"},
    )
    finalize_group_model_atoms([result], tmp_path)
    assert result.status == "failed" and result.error == "GROUP_GLM_RANK_DEFICIENT: motor"


def test_group_glm_permutation_uses_reduced_fit_with_nuisance_covariate():
    from statsmodels.api import OLS

    nuisance = np.linspace(-2, 2, 10)
    predictor = np.tile([0, 1], 5)
    data = np.column_stack([np.ones(len(predictor)), nuisance, predictor])
    response = 4 + 25 * nuisance + predictor * .3 + np.array([0, 1, -1, 2, 0, 1, 1, -1, 0, -1]) / 5
    columns = ["intercept", "nuisance", "target"]
    design = GroupDesignResult(
        analysis_table=[{"participant_id": f"p{i}", "beta": response[i]} for i in range(len(predictor))],
        design_matrix=[dict(zip(columns, row, strict=True)) for row in data],
        column_names=columns, rank=3, condition_number=float(np.linalg.cond(data)),
    )
    contrast = GroupContrastSpec(name="target", weights=[0, 0, 1])
    count, seed = 41, 11
    actual = fit_group_glm(design, contrasts=[contrast], permutation_count=count, random_seed=seed).contrasts[0]
    reduced = OLS(response, data[:, :2]).fit()
    observed = abs(OLS(response, data).fit().tvalues[-1])
    rng = np.random.default_rng(np.random.SeedSequence(seed).spawn(1)[0])
    extreme = sum(
        abs(OLS(reduced.fittedvalues + rng.permutation(reduced.resid), data).fit().tvalues[-1]) >= observed - 1e-10
        for _ in range(count)
    )
    assert actual["permutation_p_value"] == (extreme + 1) / (count + 1)
    assert actual["permutation_method"] == "freedman_lane_ols"


def test_group_glm_rejects_row_permutation_of_a_one_sample_mean():
    rows = [{"participant_id": f"p{i}", "beta": float(i)} for i in range(1, 7)]
    design = build_group_design_matrix(rows, design_type="one_sample_t")
    with pytest.raises(ValueError, match="retain the intercept"):
        fit_group_glm(design, permutation_count=11)


def test_group_permutation_can_cancel_at_chunk_boundary():
    rows = [
        {"participant_id": f"sub-{index:02d}", "group": "a" if index < 4 else "b", "beta": float(index)}
        for index in range(8)
    ]
    design = build_group_design_matrix(rows, design_type="two_sample_t")
    with pytest.raises(RuntimeError, match="cancelled"):
        fit_group_glm(
            design,
            permutation_count=10,
            permutation_chunk_size=2,
            cancel_check=lambda: True,
        )


def test_cluster_inference_summary_groups_adjacent_features():
    rows = [
        {"source_atom_id": "roi", "contrast_name": "A", "roi": "motor", "channel": "ch-01", "p_value": 0.01},
        {"source_atom_id": "roi", "contrast_name": "A", "roi": "motor", "channel": "ch-02", "p_value": 0.02},
        {"source_atom_id": "roi", "contrast_name": "A", "roi": "motor", "channel": "ch-05", "p_value": 0.03},
        {"source_atom_id": "roi", "contrast_name": "A", "roi": "motor", "channel": "ch-06", "p_value": 0.20},
    ]
    clusters = summarize_cluster_inference(rows, alpha=0.05)

    assert [cluster["cluster_size"] for cluster in clusters] == [2, 1]
    assert json.loads(clusters[0]["features"]) == ["ch-01", "ch-02"]


def test_data_manifest_serializes_metadata_tables(tmp_path):
    from fnirs_flow.data.manifest import MetadataTableReference, load_data_manifest, write_data_manifest

    manifest = DataManifest(
        dataset_id="demo",
        metadata_tables=[MetadataTableReference(path="participants.tsv", size_bytes=123)],
    )
    path = write_data_manifest(manifest, tmp_path)
    restored = load_data_manifest(path)

    assert restored.metadata_tables[0].path == "participants.tsv"
    assert json.loads(path.read_text(encoding="utf-8"))["metadata_tables"][0]["size_bytes"] == 123
