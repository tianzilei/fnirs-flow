"""Do not convert invalid optical metadata or commented steps into active processing."""

import json

import pytest

from fnirs_flow.adapters.analyzir_import import parse_analyzir_json, parse_analyzir_r_script
from fnirs_flow.adapters.homer3_import import parse_homer3_cfg, parse_homer3_json, parse_homer3_process_func
from fnirs_flow.adapters.shimadzu_layout import ShimadzuLayoutError, read_shimadzu_layout


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\0",
        "# empty",
        "[probe]\nwavelength=510",
        "[probe]\nwavelengths=-760,850",
        "[probe]\nwavelengths=760,NaN",
        "[probe]\nwavelength=760Hz",
    ],
)
def test_invalid_layout(tmp_path, text):
    path = tmp_path / "layout.inf"
    path.write_text(text)
    with pytest.raises(ShimadzuLayoutError):
        read_shimadzu_layout(path)


def test_explicit_units(tmp_path):
    path = tmp_path / "layout.inf"
    path.write_text("[probe]\nwavelengths=760nm, 850 nm")
    assert read_shimadzu_layout(path)["wavelengths_nm"] == [760.0, 850.0]


def test_mapped_and_unmapped_steps(tmp_path):
    steps = [dict(func="hmrR_Intensity2OD"), dict(func="hmrR_Unsupported")]
    pipeline = tmp_path / "steps.json"
    pipeline.write_text(json.dumps(steps))
    results = [parse_homer3_json(pipeline), parse_analyzir_json(pipeline), parse_homer3_process_func(steps)]
    for ext, comment, read in [(".cfg", "%", parse_homer3_cfg), (".R", "#", parse_analyzir_r_script)]:
        path = tmp_path / ("run" + ext)
        path.write_text(f"hmrR_Intensity2OD(data) {comment} hmrR_OD2Conc(data)\nhmrR_Unsupported(data)\n")
        results.append(read(path))
    for result in results:
        assert [atom["operation"] for atom in result.atoms] == ["optical_density"]
        assert [row["function"] for row in result.unmapped_functions] == ["hmrR_Unsupported"]


def test_quoted_function_is_not_an_operation(tmp_path):
    for read, comment in [(parse_homer3_cfg, "%"), (parse_analyzir_r_script, "#")]:
        source = tmp_path / "snippet"
        source.write_text(f"label = '{comment} hmrR_Unknown(data)'; hmrR_Intensity2OD(data)\n")
        result = read(source)
        assert [atom["operation"] for atom in result.atoms] == ["optical_density"]
        assert not result.unmapped_functions
