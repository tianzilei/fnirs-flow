"""Exercise partial pipelines without inventing absent numeric settings."""

import json

import pytest

from fnirs_flow.adapters import analyzir_import as az
from fnirs_flow.adapters import homer3_import as h3

STEPS = [
    "hmrR_BandpassFilt", "hmrR_MotionCorrectWavelet", "hmrR_MotionCorrectSpline",
    "hmrR_MotionCorrectPCA", "hmrR_MotionCorrectCBSI", "hmrR_OD2Conc", "hmrR_Sci", "hmrR_BlockAvg",
]


@pytest.mark.parametrize("module", [az, h3])
def test_missing_settings_do_not_become_zero_parameters(tmp_path, module):
    path = tmp_path / "steps.json"
    path.write_text(json.dumps([None, *[{"func": name} for name in STEPS], {"func": "hmrR_Unknown"}]))
    result = module.import_analyzir(path) if module is az else module.import_homer3(path)
    assert [step["source_function"] for step in result.atoms] == STEPS
    assert [step["function"] for step in result.unmapped_functions] == ["hmrR_Unknown"]
    for step in result.atoms:
        params = step["config"]["parameters"]
        assert not ({"ppf", "l_freq", "h_freq", "alpha", "response_window", "baseline_window"} & set(params))
    result.warnings.append("Review missing settings")
    report = module.write_import_report(result, tmp_path).read_text()
    assert "hmrR_Unknown" in report and "Review missing settings" in report
    path.write_text("null")
    parsed = module.import_analyzir(path) if module is az else module.import_homer3(path)
    assert not parsed.atoms


def test_import_reports_for_empty_pipeline(tmp_path):
    for module, obj in [(az, az.AnalyzIRImportResult()), (h3, h3.Homer3ImportResult())]:
        assert "Unmapped Functions" not in module.write_import_report(obj, tmp_path).read_text()


def test_analyzir_handles_nested_arrays_and_optional_json_parameters(tmp_path):
    path = tmp_path / "steps.json"
    path.write_text(json.dumps({"input": "record.snirf", "pipeline": [
        {"function": "hmrR_OD2Conc", "parameters": {"DPF": [6.0, 5.2], "label": "a", "save": False}},
        {"func": "hmrR_BlockAvg", "params": "tRange=c(-1, 3)"},
        {"func": "hmrR_Intensity2OD", "params": None},
    ]}))
    result = az.import_analyzir(path)
    assert result.data_path == "record.snirf"
    assert result.atoms[0]["config"]["parameters"]["ppf"] == [6., 5.2]
    assert result.atoms[1]["config"]["parameters"]["baseline_window"] == (-1., 0.)
    assert "record.snirf" in az.write_import_report(result, tmp_path).read_text()
    assert az._to_r_value(True) == "TRUE" and az._to_r_value(False) == "FALSE"
    assert az._extract_r_string_param('id="a,b"', "id") == "a,b"
    assert az._extract_r_string_param("id='b'", "id") == "b"
    assert az._extract_r_string_param("value=4", "id") is None
    assert "baseline_window" not in az._parse_block_avg_r("tRange=c(3)")
    with pytest.raises(ValueError, match="non-finite"):
        az._extract_r_param("alpha=1e999", "alpha")


def test_analyzir_ignores_unterminated_calls_and_preserves_earlier_calls(tmp_path):
    path = tmp_path / "steps.R"
    path.write_text("hmrR_OD2Conc(data, DPF=c(6, 6))\nhmrR_Missing(data)\nhmrR_BandpassFilt(data, hpf=1e-2")
    result = az.parse_analyzir_r_script(path)
    assert [step["source_function"] for step in result.atoms] == ["hmrR_OD2Conc"]
    assert result.atoms[0]["config"]["parameters"]["ppf"] == 6.
    assert result.unmapped_functions[0]["function"] == "hmrR_Missing"


def test_homer_cfg_keeps_named_fields_quotes_and_positional_extras(tmp_path):
    path = tmp_path / "steps.cfg"
    path.write_text(
        "% hmrR_Sci(data)\n# hmrR_Sci(data)\nhmrR_Intensity2OD()\n"
        "hmrR_BandpassFilt(data, hpf=1e-2, lpf=0.2)\nhmrR_OD2Conc(DPF=5.25)\nhmrR_Missing(data)\n")
    result = h3.parse_homer3_cfg(path)
    assert [step["source_function"] for step in result.atoms] == [
        "hmrR_Intensity2OD", "hmrR_BandpassFilt", "hmrR_OD2Conc"]
    params = result.atoms[1]["config"]["parameters"]
    assert (params["l_freq"], params["h_freq"]) == (.01, .2)
    assert result.atoms[2]["config"]["parameters"]["ppf"] == 5.25
    assert result.unmapped_functions[0]["function"] == "hmrR_Missing"
    assert h3._split_top_level("") == []
    assert h3._split_top_level("'a,b', [1,2]") == ["'a,b'", "[1,2]"]
    assert h3._parse_homer3_params("a=false,b=true,c=") == {"a": False, "b": True, "c": ""}
    assert h3._parse_homer3_params('{"lpf": 0.2}') == {"lpf": .2}
    process = h3.parse_homer3_process_func([
        {"func": "hmrR_BandpassFilt", "param": ["d", .2, .01, 4, 99]},
        {"func": "hmrR_BlockAvg", "param": {"tRange": [-1]}},
    ])
    assert any("param_3" in warning and "Order" in warning for warning in process.warnings)
    assert any("tRange" in warning for warning in process.warnings)
