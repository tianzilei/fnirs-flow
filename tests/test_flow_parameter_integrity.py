"""Reject ambiguous scientific options before execution."""

from types import SimpleNamespace as NS

import pytest

from fnirs_flow.flow.meta_parameters import validate_meta_config
from fnirs_flow.flow.model_parameters import validate_model_parameters
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters as resolve
from fnirs_flow.flow.operation_parameters import resolve_short_channel_parameters
from fnirs_flow.flow.research_parameters import typed_parameters, validate_research_config


@pytest.mark.parametrize(
    "name,params,reason",
    [
        ("hardware_import", {"hardware_format": "omm"}, "SNIRF"),
        ("beer_lambert_law", {"ppf": []}, "ppf"),
        ("hb_stimulus_inference", {"support_mode": "none"}, "support_mode"),
        ("hb_stimulus_inference", {"neighborhood_size": 3.2}, "neighborhood_size"),
        ("hb_stimulus_inference", {"polarity": "bad"}, "polarity"),
        ("hb_stimulus_inference", {"durations": []}, "durations"),
        ("hb_stimulus_inference", {"durations": [False]}, "Numeric"),
        ("hb_stimulus_inference", {"min_fraction": True}, "Numeric"),
        ("hb_stimulus_inference", {"baseline_s": 10**500}, "Numeric"),
        ("hb_stimulus_inference", {"min_score": float("nan")}, "threshold"),
        ("stratified_channel_qc_audit", dict(short_channel_max_mm=10, sci_threshold=1.1), "sci_threshold"),
        (
            "cardiac_coupling_report",
            dict(band_low_hz=1, band_high_hz=1, window_seconds=20, step_seconds=5),
            "lower edge",
        ),
        ("short_channel_pca_design", dict(short_channel_threshold=0.01, n_components=2.5), "positive integer"),
    ],
)
def test_invalid_processing(name, params, reason):
    with pytest.raises(ValueError, match=reason):
        resolve(name, params)


def test_filter_method_aliases_and_distance_units():
    assert resolve("filtering", {"method": "lowpass"})["filter_type"] == "lowpass"
    assert resolve("filtering", {"method": "iir"})["implementation"] == "iir"
    with pytest.raises(ValueError, match="disagree"):
        resolve_short_channel_parameters(dict(short_channel_threshold=0.01, short_channel_distance_mm=12))
    with pytest.raises(ValueError, match="distance"):
        resolve_short_channel_parameters(dict(short_channel_distance_mm=True))
    assert (
        resolve_short_channel_parameters(dict(short_channel_threshold=0.01, short_channel_distance_mm=10))[
            "short_channel_threshold"
        ]
        == 0.01
    )


@pytest.mark.parametrize(
    "op,config,message",
    [
        ("site_covariate_glm", {"site_as_covariate": 1}, "boolean"),
        ("site_covariate_glm", {"coding": "bad"}, "coding"),
        ("linear_mixed_effects_glm", {"random_intercept": "yes"}, "boolean"),
        ("linear_mixed_effects_glm", {"random_intercept": False}, "intercept"),
        ("linear_mixed_effects_glm", {"random_effects": ["scanner"]}, "site"),
        ("ml_model", dict(groups=["a", "a"], split_strategy="stratified"), "split_strategy"),
    ],
)
def test_model_constraints(op, config, message):
    with pytest.raises(ValueError, match=message):
        validate_model_parameters(op, config)


def test_stratification_requires_independent_samples():
    assert validate_model_parameters("ml_model", dict(split_strategy="stratified")) is None


@pytest.mark.parametrize(
    "params,reason",
    [
        (dict(channel_id=1), "channel mode"),
        (dict(x_mm=0), "sphere mode"),
        (dict(mask_path="result.csv"), "NIfTI"),
        (dict(roi_mode="sphere", mask_path="mask.nii", x_mm=1, y_mm=2, z_mm=3), "mask_path"),
    ],
)
def test_mask_geometry(params, reason):
    config = dict(roi_name="left", roi_mode="mask", template_id="mni152_2mm", mask_path="mask.nii.gz")
    assert validate_meta_config("roi_analysis_selection", config, {"studyset"}) is None
    with pytest.raises(ValueError, match=reason):
        validate_meta_config("roi_analysis_selection", {**config, **params}, {"studyset"})


def test_study_text_and_feature_inputs():
    with pytest.raises(ValueError, match="inside"):
        validate_meta_config("studyset_import", dict(studyset_path="../ref"), set())
    with pytest.raises(ValueError, match="feature_group"):
        validate_meta_config("studyset_import", dict(studyset_path="ref", release="v", feature_group="__"), set())
    with pytest.raises(ValueError, match="CSV"):
        validate_meta_config("text_term_annotation", dict(text_path="text.bin"), set())
    assert validate_meta_config("text_term_annotation", dict(text_path="text.csv", min_df=1, max_df=0.7), set()) is None
    assert validate_meta_config("other", {}, set()) is None


def test_design_priors_and_required_graphs():
    with pytest.raises(ValueError, match="array or object"):
        typed_parameters({"observations": "123"})
    for data, error in [
        ({"observations": 1}, "observations"),
        ({"observations": {}, "parent_graph": []}, "causal_order"),
    ]:
        with pytest.raises(ValueError, match=error):
            validate_research_config(NS(operation="causal_morph", config=data), set())
    atom = NS(operation="dcm_fnirs", config={"method": "spm_deterministic"})
    assert validate_research_config(atom, {"spatial_priors"}) is None
    with pytest.raises(ValueError, match="spm_deterministic"):
        validate_research_config(atom, set())
    atom.config["spatial_priors"] = {"id": 1}
    with pytest.raises(ValueError, match="only once"):
        validate_research_config(atom, {"spatial_priors"})
