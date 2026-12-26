"""Reject data loss at the boundary between imports, group fits and inference."""

from argparse import Namespace
from unittest.mock import patch

import numpy as np
import pytest

from fnirs_flow import cli_commands
from fnirs_flow.adapters import analyzir_import as az
from fnirs_flow.adapters import homer3_import as h3
from fnirs_flow.data.group_analysis import (
    GroupContrastSpec,
    _hypothesis_basis,
    build_group_design_matrix,
    fit_group_glm,
)


@pytest.mark.parametrize("field", ["case", "condition"])
def test_paired_design_must_identify_both_measurements(field):
    paired = [dict(participant_id="a", case="a", condition=c, beta=i) for i, c in enumerate(["pre", "post"])]
    paired[0][field] = " "
    with pytest.raises(ValueError, match="GROUP_METADATA_MISSING"):
        build_group_design_matrix(paired, design_type="paired_t", pair_id_column="case")


@pytest.fixture
def regression():
    rows = [dict(participant_id=str(i), site=str(i // 6), x=i, x2=i * i, beta=(i % 5) ** 2) for i in range(12)]
    design = build_group_design_matrix(rows, design_type="multiple_regression", covariates=["x", "x2"])
    return design, [GroupContrastSpec("all", contrast_type="F", weight_matrix=np.eye(3).tolist())]


def test_two_clusters_cannot_identify_three_estimands(regression):
    design, contrasts = regression
    with pytest.raises(ValueError, match="singular contrast covariance"):
        fit_group_glm(design, contrasts=contrasts, covariance="cluster", cluster_column="site")


def test_rank_loss_in_hypothesis_transform_is_rejected():
    with pytest.raises(ValueError, match="singular contrast covariance"):
        _hypothesis_basis(np.eye(2), np.diag([1, 1e-25]), "nearly singular")


def test_nonfinite_rescaled_coefficients_are_rejected(regression, monkeypatch):
    design, contrasts = regression
    ldexp = np.ldexp

    def nonfinite_output(arr, exponents):
        result = ldexp(arr, exponents)
        if np.shape(arr) == (3,) and np.ndim(exponents) == 1:
            result[0] = np.nan
        return result

    monkeypatch.setattr(np, "ldexp", nonfinite_output)
    with pytest.raises(ValueError, match="GROUP_GLM_NONFINITE"):
        fit_group_glm(design, contrasts=contrasts)


def test_nonfinite_solution_cannot_be_reported(regression):
    design, contrasts = regression
    with (
        patch.object(np.linalg, "lstsq", return_value=(np.array([np.inf, 0, 0]), None, 3, None)),
        pytest.raises(ValueError, match="singular contrast covariance"),
    ):
        fit_group_glm(design, contrasts=contrasts)


@pytest.mark.parametrize("target", ["homer3", "analyzir"])
def test_unknown_format_cannot_overwrite_valid_import(tmp_path, capsys, target):
    source = tmp_path / "steps.unknown"
    source.write_text("missing extension")
    saved = tmp_path / "imported_atoms.json"
    saved.write_text('[{"operation":"filtering"}]')
    run = getattr(cli_commands, "cmd_import_" + target)
    assert run(Namespace(source=source, outdir=tmp_path)) == 1
    assert "Unsupported file format" in capsys.readouterr().out
    assert saved.read_text() == '[{"operation":"filtering"}]'


@pytest.mark.parametrize("target", ["homer3", "analyzir"])
@pytest.mark.parametrize("payload", ['"lpf":0.12,"lpf":0.2', '"lpf":NaN', '"hpf":1e999', '"hpf":1e-999'])
def test_json_parameter_must_be_unique_and_representable(tmp_path, target, payload, capsys):
    source = tmp_path / "steps.json"
    source.write_text('[{"func":"hmrR_BandpassFilt","params":{' + payload + "}}]")
    run = getattr(cli_commands, "cmd_import_" + target)
    assert run(Namespace(source=source, outdir=tmp_path)) == 1
    assert "Error:" in capsys.readouterr().out
    assert not (tmp_path / "imported_atoms.json").exists()


@pytest.mark.parametrize("reader", [az.parse_analyzir_json, h3.parse_homer3_json])
@pytest.mark.parametrize("value", ["0", "-2", "2.9", "true", "1.2e1"])
def test_spline_frame_size_must_be_a_positive_integer(reader, value, tmp_path):
    source = tmp_path / "steps.json"
    source.write_text('[{"func":"hmrR_MotionCorrectSpline","params":{"FrameSize":' + value + "}}]")
    if value == "1.2e1":
        frames = reader(source).atoms[0]["config"]["parameters"]["spline_segments"]
        assert type(frames) is int and frames == 12
    else:
        with pytest.raises(ValueError):
            reader(source)


def test_r_frame_size_cannot_round_a_fraction_to_an_integer():
    with pytest.raises(ValueError, match="FrameSize"):
        az._parse_spline_r("FrameSize=2.0000000000000001")


def test_named_homer_settings_reject_repeats_before_mapping():
    with pytest.raises(ValueError, match="Duplicate"):
        h3._parse_homer3_params("lpf=0.1, lpf=0.2")
    with pytest.raises(ValueError, match="FrameSize"):
        h3._parse_homer3_params("FrameSize=2.0000000000000001")
    assert h3._parse_homer3_params("FrameSize=2.0") == {"FrameSize": 2}


@pytest.mark.parametrize("token", ["2_0", "Infinity", "2.000000000000001", "1e50"])
def test_invalid_r_frame_token(token):
    with pytest.raises(ValueError, match="FrameSize"):
        az._parse_spline_r("FrameSize=" + token)


def test_valid_r_frame_count():
    assert az._parse_spline_r("FrameSize=1e1")["spline_segments"] == 10


@pytest.mark.parametrize("extension", ["cfg", "json"])
@pytest.mark.parametrize("frame", ["2.0000000000000001", "2e1"])
def test_positional_frames_are_validated_before_conversion(tmp_path, extension, frame):
    source = tmp_path / ("pipeline." + extension)
    if extension == "cfg":
        source.write_text(f"hmrR_MotionCorrectSpline(data, 0.9, {frame}, 3)")
    else:
        source.write_text('[{"func":"hmrR_MotionCorrectSpline","params":[0.9,' + frame + ",3]}]")
    if frame == "2e1":
        params = h3.import_homer3(source).atoms[0]["config"]["parameters"]
        assert params["threshold"] == 0.9 and params["spline_segments"] == 20
    else:
        with pytest.raises(ValueError, match="FrameSize"):
            h3.import_homer3(source)


def test_json_process_func_and_cfg_share_homer_parameter_order(tmp_path):
    f = tmp_path / "test.JSON"
    f.write_text('{"processFunc":[{"func":"hmrR_BandpassFilt","param":["d",0.1,0.01]}]}')
    assert h3.import_homer3(f).atoms[0]["config"]["parameters"] == {
        "filter_type": "bandpass",
        "l_freq": 0.01,
        "h_freq": 0.1,
    }


@pytest.mark.parametrize("raw", ["1e999", "1e-999", "true", "NaN", "'abc'", "1e99999999999999999999999"])
def test_homer_filter_rejects_invalid_numeric_inputs(tmp_path, raw):
    f = tmp_path / "test.CFG"
    f.write_text(f"hmrR_BandpassFilt(data, lpf=0.1, hpf={raw})")
    with pytest.raises(ValueError):
        h3.import_homer3(f)


@pytest.mark.parametrize("bounds", [[1, 2], [-1, -2], [False, 1], [-1, float("nan")]])
def test_homer_windows_must_span_event_onset(bounds):
    with pytest.raises(ValueError):
        h3.parse_homer3_process_func([{"func": "hmrR_BlockAvg", "param": {"tRange": bounds}}])


def test_nonstandard_json_exponent_is_a_validation_error(tmp_path):
    f = tmp_path / "test.json"
    f.write_text('[{"func":"hmrR_BandpassFilt","params":{"lpf":1e99999999999999999999999}}]')
    with pytest.raises(ValueError):
        h3.import_homer3(f)


def test_spline_exports_obey_the_same_integer_constraint():
    from fnirs_flow.adapters import analyzir_export, homer3_export

    for fn in (analyzir_export._r_spline_params, homer3_export._map_spline_params):
        with pytest.raises(ValueError, match="FrameSize"):
            fn({"spline_segments": 3.2})
    assert "FrameSize=4.0" in analyzir_export._r_spline_params({"spline_segments": 4})
    assert homer3_export._map_spline_params({"spline_segments": 4})[0]["FrameSize"] == 4


@pytest.mark.parametrize("payload", ['"params": 2', '"params":{},"param":[]'])
def test_homer_rejects_malformed_or_ambiguous_parameter_sets(tmp_path, payload):
    f = tmp_path / "steps.json"
    f.write_text('[{"func":"hmrR_Sci",' + payload + "}]")
    with pytest.raises(ValueError, match="parameter"):
        h3.import_homer3(f)


@pytest.mark.parametrize("reader", [az.parse_analyzir_json, h3.parse_homer3_json])
def test_notch_sentinel_is_preserved(reader, tmp_path):
    source = tmp_path / "steps.json"
    source.write_text('[{"func":"hmrR_BandpassFilt","params":{"lpf":-1,"hpf":-1}}]')
    assert reader(source).atoms[0]["config"]["parameters"]["filter_type"] == "notch"
