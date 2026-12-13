"""The external representations must retain the values used in native Flows."""

import pytest

from fnirs_flow.adapters.analyzir_export import convert_flow_to_analyzir, generate_r_script
from fnirs_flow.adapters.homer3_export import convert_flow_to_homer3


@pytest.mark.parametrize("ppf,expected", [(4.5, [4.5, 4.5]), ([4.5, 5.5], [4.5, 5.5])])
@pytest.mark.parametrize("kind", ["filtering", "bandpass_filter"])
def test_native_parameters(ppf, expected, kind):
    atoms = [
        {"atom_type": "beer_lambert_law", "config": {"ppf": ppf}},
        {"atom_type": kind, "config": {"l_freq": 0.05, "h_freq": 0.3}},
    ]
    steps = convert_flow_to_homer3(atoms).steps
    assert steps[0].params["DPF"] == expected
    assert (steps[1].params["hpf"], steps[1].params["lpf"]) == (0.05, 0.3)
    script = generate_r_script(convert_flow_to_analyzir(atoms), include_comments=False)
    assert f"DPF=c({expected[0]}, {expected[1]})" in script
    assert "lpf=0.3, hpf=0.05" in script


@pytest.mark.parametrize("export", [convert_flow_to_homer3, convert_flow_to_analyzir])
def test_conflicting_parameters(export):
    atom = {"atom_type": "beer_lambert_law", "config": {"ppf": 4.5, "parameters": {"ppf": 6}}}
    with pytest.raises(ValueError, match="Conflicting.*ppf"):
        export([atom])
