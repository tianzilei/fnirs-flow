"""Regression checks for group design and inference contracts."""
import json

import pytest

from fnirs_flow.data.group_analysis import (
    build_group_design_matrix,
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
