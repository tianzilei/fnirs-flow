"""Guard explicit model choices from truncation and unintended defaults."""

import numpy as np
import pytest

from fnirs_flow.analysis.design_models import DesignBundle
from fnirs_flow.execution import processed_hb_designs as design
from fnirs_flow.execution.group_executor import extract_group_config
from fnirs_flow.processed_hb.contracts import parse_window_weights

GLM = "glm_conditions_canonical_td_v1"
FIR = "fir_post_event_0_30_10s_v1"


def group(config=None, **parameters):
    return extract_group_config(
        {"group_model": config}, {"atoms": [dict(atom_type="group_contrast", atom_id="C1", parameters=parameters)]}
    )


def test_explicit_group_settings():
    result = group(
        dict(group_covariates="age, sex", contrast_type="regression"), weights=[0, 1], correction_method="fdr"
    )
    assert result["design_type"] == "multiple_regression"
    assert result["covariates"] == ["age", "sex"] and result["correction_method"] == "fdr"
    assert result["contrasts"][0]["name"] == "C1"
    config = group(dict(contrast_type="f", model_type="mixed_effects"), contrasts=[dict(type="F", weight_matrix=[[1]])])
    assert config["contrast_type"] == "F" and config["design_type"] == "mixed_effects"
    assert group(dict(contrast_type="mixed_effects", model_type="mixed_effects"))["design_type"] == "mixed_effects"
    assert group() == {}


@pytest.mark.parametrize(
    "config",
    [
        dict(group_covariates="x", covariates=["y"]),
        dict(group_covariates=["x", "x"]),
        dict(group_covariates=[1]),
        dict(model_type="unknown"),
        dict(contrast_type="T"),
        dict(contrast_type="F", contrasts=[dict(type="T")]),
        dict(contrast_type="F", contrasts=["F"]),
        dict(model_type="mixed_effects", contrast_type="regression"),
        dict(contrast_type="regression", design_type="paired_t"),
    ],
)
def test_inconsistent_settings(config):
    with pytest.raises(ValueError):
        group(config)


@pytest.mark.parametrize("parameters", [[], dict(contrasts=[]), dict(contrasts=["x"]), dict(contrast_name="missing")])
def test_invalid_group_parameters(parameters):
    with pytest.raises(ValueError):
        extract_group_config({}, dict(atoms=[dict(operation="group_contrast", parameters=parameters)]))


def test_default_and_selected_models():
    assert set(design._requested_models({})) == design.PROCESSED_HB_MODEL_IDS
    assert design._requested_models(dict(models=[FIR])) == (FIR,)
    for invalid in ("single", ["bad"], [1]):
        with pytest.raises(ValueError):
            design._requested_models(dict(models=invalid))


def bundle(model=GLM):
    return DesignBundle(
        model,
        np.eye(3),
        ("a__canonical", "b__canonical", "intercept")
        if model == GLM
        else ("offset__0_10s", "offset__10_20s", "offset__20_30s"),
        "hash",
        3,
        1.0,
        4,
        {},
    )


@pytest.mark.parametrize(
    "order,limit,minimum",
    [(-1, 1, 1), (11, 1, 1), (0.9, 1, 1), (True, 1, 1), (0, np.nan, 1), (0, 1, np.inf), (0, 1, 1.5), (0, -1, 1)],
)
def test_no_fractional_order_or_unbounded_gates(order, limit, minimum, monkeypatch):
    monkeypatch.setitem(design._MODEL_COMPILERS, GLM, lambda *args, **kwargs: bundle())
    preset = dict(
        design_models=dict(drift_order=order),
        design_gates=dict(condition_number_max=limit, minimum_residual_df=minimum),
    )
    with pytest.raises(ValueError):
        design.compile_record_designs(np.arange(8), [], (GLM,), preset, lambda row: None)


def test_residual_df_gate(monkeypatch):
    monkeypatch.setitem(design._MODEL_COMPILERS, GLM, lambda *args, **kwargs: bundle())
    preset = dict(design_gates=dict(condition_number_max=1, minimum_residual_df=5))
    exclusions = []
    assert not design.compile_record_designs(np.arange(8), [], (GLM,), preset, exclusions.append)
    assert exclusions[0]["reason_code"] == "INSUFFICIENT_RESIDUAL_DF"


def test_fir_and_canonical_defaults():
    result = design._contrast_definitions(None, [bundle(), bundle(FIR)])
    assert [c["contrast_id"] for c in result[GLM]] == ["a", "b"]
    np.testing.assert_equal(result[FIR][0]["weights"], [1 / 3] * 3)


def table(tmp_path, rows):
    path = tmp_path / "contrast.csv"
    path.write_text("model_id,contrast_id,component_id,regressor,weight\n" + "".join(f"{GLM},{row}\n" for row in rows))
    return path


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [",x,a__canonical,1"],
        ["c,x,wrong,1"],
        ["c,x,a__canonical,0"],
        ["c,x,a__canonical,1", "c,y,a__canonical,2"],
        ["c,x,a__canonical,1", "c,x,b__canonical,1e-500"],
        ["c,  ,a__canonical,1"],
    ],
)
def test_reject_empty_changed_or_dependent_contrasts(tmp_path, rows):
    with pytest.raises(ValueError):
        design._contrast_definitions(table(tmp_path, rows), [bundle()])


def test_estimability_and_mixed_scales(tmp_path):
    path = table(tmp_path, ["c,x,a__canonical,1e200", "c,x,b__canonical,1e200", "c,y,intercept,1e-200"])
    b = bundle()
    result = design._contrast_definitions(path, [b])[GLM][0]
    assert result["component_names"] == ["x", "y"]
    np.testing.assert_equal(result["weights"], [[1e200, 1e200, 0], [0, 0, 1e-200]])
    b.matrix[:, 2] = 0
    with pytest.raises(ValueError, match="not estimable"):
        design._contrast_definitions(path, [b])
    with pytest.raises(ValueError, match="underflow"):
        parse_window_weights("a:1;b:1e-500")
