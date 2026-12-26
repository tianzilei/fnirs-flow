"""Regression checks for group design and inference contracts."""
import json

import numpy as np
import pytest

from fnirs_flow.data.group_analysis import (
    GroupContrastSpec,
    build_group_design_matrix,
    compile_contrast_expression,
    compile_group_contrasts,
    fit_group_glm,
    summarize_cluster_inference,
)
from fnirs_flow.execution.group_executor import extract_group_config
from fnirs_flow.execution.group_model import write_group_model_outputs


def _rows():
    return [
        dict(participant_id=str(i), group="A" if i < 3 else "B", arm="X" if i % 2 else "Y",
             beta=b, roi="R", source_contrast="task")
        for i, b in enumerate([1.0, 3.0, 2.0, 6.0, 4.0, 5.0])
    ]


def _atom(operation, **parameters):
    return dict(atom_id=parameters.get("contrast_name", operation), operation=operation,
                execution_scope="group", parameters=parameters)


@pytest.mark.parametrize("reverse", [False, True])
def test_model_preserves_named_contrasts_and_selected_column(tmp_path, reverse):
    contrasts = [_atom("group_contrast", contrast_name="A", weights=[1, 0]),
                 _atom("group_contrast", contrast_name="B", weights=[0, 1])]
    if reverse:
        contrasts.reverse()
    design = _atom("group_design_matrix", design_type="two_sample_t", group_column="arm")
    cfg = extract_group_config({"group_model": {"correction_method": "none"}}, {"atoms": [design, *contrasts]})
    write_group_model_outputs(_rows(), "group", tmp_path, group_config=cfg)
    spec = json.loads((tmp_path / "group_design_spec.json").read_text())
    assert spec["group_column"] == "arm"
    assert spec["columns"] == ["arm[X]", "arm[Y]"]
    assert {c["name"] for c in json.loads((tmp_path / "group_contrasts.json").read_text())} == {"A", "B"}
    corrections = json.loads((tmp_path / "multiple_comparison_results.json").read_text())
    assert all(row["correction_method"] == "none" for row in corrections["rows"])


def test_f_terms_must_all_match(tmp_path):
    with pytest.raises(ValueError):
        compile_group_contrasts([{"name": "joint", "type": "F", "terms": ["group", "missing"]}],
                                ["intercept", "group[B]"])
    term = _atom("group_contrast", contrast_name="GroupF", contrast_type="F", terms=["group"])
    write_group_model_outputs(_rows(), "group", tmp_path, group_config=extract_group_config({}, {"atoms": [term]}))
    contrasts = json.loads((tmp_path / "group_contrasts.json").read_text())
    assert [(c["name"], c["type"]) for c in contrasts] == [("GroupF", "F")]


def test_model_cannot_silently_fall_back_to_unadjusted_t():
    glm = _atom("group_level_glm", model_type="mixed_effects", contrast_type="F", group_covariates=["age"])
    with pytest.raises(ValueError, match="contrasts"):
        extract_group_config({}, {"atoms": [glm]})


@pytest.mark.parametrize("design", ["repeated_measures", "mixed_effects"])
def test_repeated_models_reject_unstructured_or_duplicated_cells(design):
    rows = [dict(row, condition=c) for row in _rows() for c in ("pre", "post")]
    with pytest.raises(ValueError, match="REPEATED_STRUCTURE_REQUIRED"):
        build_group_design_matrix(rows * 5, design_type=design)
    with pytest.raises(ValueError, match="DUPLICATE_REPEATED_CELL"):
        build_group_design_matrix(rows * 5, design_type=design,
                                  within_subject_factors=["condition"], random_effects=["participant_id"])


def test_pair_direction_and_cluster_identity():
    paired = [dict(participant_id=str(i), condition=condition, source_contrast="task", beta=value)
              for i in range(4) for condition, value in [("pre", 1.0), ("post", i + 2.0)]]
    for rows in (paired, paired[::-1]):
        fit = fit_group_glm(build_group_design_matrix(rows, design_type="paired_t"))
        assert fit.contrasts[0]["estimate"] == pytest.approx(2.5)
        assert fit.contrasts[0]["paired_contrast"]
    clusters = summarize_cluster_inference([
        dict(channel=channel, source_contrast=source, roi="R", contrast_name="B-A", p_value=0.02,
             permutation_p_value=perm)
        for channel, source, perm in [("CH1", "task1", 0.8), ("CH2", "task2", 0.4)]
    ])
    assert len(clusters) == 2
    assert all("cluster_p_value" not in row for row in clusters)
    assert {row["min_pointwise_permutation_p_value"] for row in clusters} == {0.4, 0.8}


@pytest.mark.parametrize("covariance", ["ols", "hc0", "cluster"])
def test_group_slope_inference_is_independent_of_predictor_units(covariance):
    def fit(units):
        rows = [dict(participant_id=str(i), x=units * (i - 2), beta=y)
                for i, y in enumerate([-1., 0., 2., 1., 4.])]
        design = build_group_design_matrix(rows, design_type="multiple_regression", covariates=["x"])
        options = {"permutation_count": 49, "random_seed": 11} if covariance == "ols" else {}
        return fit_group_glm(design, contrasts=[GroupContrastSpec(name="slope", weights=[0., 1.])],
                             covariance=covariance, **options).contrasts[0]

    reference = fit(1.)
    assert reference["estimate"] == pytest.approx(1.1)
    for units in [1e-200, 1e200]:
        result = fit(units)
        for field in ["estimate", "standard_error"]:
            assert result[field] * units == pytest.approx(reference[field])
        for field in ["t_value", "p_value"]:
            assert result[field] == pytest.approx(reference[field])
        assert result["permutation_p_value"] == reference["permutation_p_value"]


def test_covariate_validation_and_non_regression_centering():
    rows = [dict(row, age=i + 25) for i, row in enumerate(_rows())]
    design = build_group_design_matrix(rows, design_type="two_sample_t", covariates=["age"])
    assert [r["age_centered"] for r in design.design_matrix] == pytest.approx(np.arange(6) - 2.5)
    for value, reason in [(None, "COVARIATE_MISSING"), ("", "COVARIATE_MISSING"),
                          (np.inf, "NONFINITE"), (np.nan, "NONFINITE"), (0.1, "zero variance")]:
        with pytest.raises(ValueError, match=reason):
            build_group_design_matrix([dict(r, age=value) for r in rows],
                                      design_type="multiple_regression", covariates=["age"])
    with pytest.raises(ValueError, match="RANK_DEFICIENT"):
        build_group_design_matrix(rows, design_type="multiple_regression", covariates=["age", "age"])


def test_incomplete_pairs_and_factor_levels():
    with pytest.raises(ValueError, match="no analysis"):
        build_group_design_matrix([], design_type="one_sample_t")
    with pytest.raises(ValueError, match="Unsupported group"):
        build_group_design_matrix(_rows(), design_type="unsupported")
    with pytest.raises(ValueError, match="at least two levels"):
        build_group_design_matrix(_rows()[:3], design_type="full_factorial")
    assert build_group_design_matrix(_rows(), design_type="full_factorial").rank == 2
    rows = [dict(participant_id=str(i), condition=c, beta=i + j) for i in range(3)
            for j, c in enumerate(["pre", "post"])]
    paired = build_group_design_matrix(rows, design_type="paired_t", paired_levels=["post", "pre"])
    assert [row["paired_difference"] for row in paired.analysis_table] == [-1.] * 3
    with pytest.raises(ValueError, match="PAIRING_INCOMPLETE"):
        build_group_design_matrix(rows[:-1], design_type="paired_t")
    with pytest.raises(ValueError, match="PAIRING_INCOMPLETE"):
        build_group_design_matrix(rows, design_type="paired_t", paired_levels=["a", "b"])


@pytest.mark.parametrize("expression", ["", "(x)", "x y", "missing", "x +", "x - x"])
def test_invalid_named_contrast_does_not_compile(expression):
    with pytest.raises(ValueError, match="CONTRAST_NOT_ESTIMABLE"):
        compile_contrast_expression(expression, ["x", "y"])


def test_joint_contrast_forms_and_errors():
    columns = ["intercept", "age"]
    specs = compile_group_contrasts([
        {"type": "F", "weight_matrix": [[0, 1]]},
        {"type": "F", "expression": "age"},
    ], columns)
    assert specs[0].weight_matrix == specs[1].weight_matrix == [[0., 1.]]
    for spec in [{}, {"weights": [1]}, {"type": "Z"}, {"type": "F"}, {"type": "F", "weight_matrix": []},
                 {"type": "F", "weight_matrix": [1]}, {"type": "F", "weight_matrix": [[1]]}]:
        with pytest.raises(ValueError, match="CONTRAST_NOT_ESTIMABLE"):
            compile_group_contrasts([spec], columns)


def test_invalid_group_inference_settings_and_contrasts():
    design = build_group_design_matrix(_rows(), design_type="two_sample_t")
    for options in [dict(permutation_count=-1), dict(correction_method="bad"), dict(covariance="bad"),
                    dict(covariance="cluster", cluster_column="absent")]:
        with pytest.raises(ValueError):
            fit_group_glm(design, **options)
    for contrast in [GroupContrastSpec("missing"), GroupContrastSpec("short", weights=[1]),
                     GroupContrastSpec("zero", weights=[0, 0]), GroupContrastSpec("empty", "F"),
                     GroupContrastSpec("zero", "F", weight_matrix=[[0, 0]])]:
        with pytest.raises(ValueError, match="CONTRAST_NOT_ESTIMABLE"):
            fit_group_glm(design, contrasts=[contrast])
    for value in (np.nan, np.inf):
        invalid = [dict(row, beta=value) for row in _rows()]
        with pytest.raises(ValueError, match="GROUP_GLM_NONFINITE"):
            fit_group_glm(build_group_design_matrix(invalid, design_type="one_sample_t"))


def test_only_consecutive_numbers_with_matching_label_context_are_adjacent():
    labels = ["CH2 HbO", "S1_D1", "CH1 HbO", "CH3 HbR", "X4 HbR", "S2_D9"]
    for order in [labels, labels[::-1]]:
        rows = [dict(channel=label, p_value=0.01) for label in order]
        groups = {tuple(json.loads(r["features"])) for r in summarize_cluster_inference(rows)}
        assert groups == {("CH1 HbO", "CH2 HbO"), ("CH3 HbR",), ("X4 HbR",), ("S1_D1",), ("S2_D9",)}


@pytest.mark.parametrize("field,value", [
    ("p_value", -0.1), ("p_value", 1.1), ("p_value", "1e-999"),
    ("permutation_p_value", float("nan")), ("permutation_p_value", 1.2),
])
def test_cluster_rejects_invalid_probabilities(field, value):
    with pytest.raises(ValueError):
        summarize_cluster_inference([{"channel": "CH1", "p_value": 0.01, field: value}])


def test_direct_cluster_threshold_is_validated():
    with pytest.raises(ValueError, match="alpha"):
        summarize_cluster_inference([], alpha=-1)
