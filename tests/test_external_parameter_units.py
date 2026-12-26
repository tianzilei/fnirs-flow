"""Retain numeric parameter meaning when moving between toolbox formats."""

import math

import pytest

from fnirs_flow.adapters import analyzir_export as r
from fnirs_flow.adapters import analyzir_import as read_r
from fnirs_flow.adapters import homer3_export as h
from fnirs_flow.adapters import homer3_import as read_h


@pytest.mark.parametrize("export", [r.convert_flow_to_analyzir, h.convert_flow_to_homer3])
@pytest.mark.parametrize(
    "kind,config",
    [
        ("beer_lambert_law", dict(DPF=[5, 6], ppf=[6, 5])),
        ("beer_lambert_law", dict(ppf=[0, 6])),
        ("beer_lambert_law", dict(ppf=[])),
        ("beer_lambert_law", dict(ppf=True)),
        ("filtering", dict(hpf=0.1, l_freq=0.02)),
        ("filtering", dict(h_freq=math.inf)),
        ("block_averaging", dict(response_window=[1, 3])),
        ("block_averaging", dict(baseline_window="-2,0")),
        ("block_averaging", dict(response_window=[0, 0])),
        ("block_averaging", dict(baseline_window=[-3])),
    ],
)
def test_reject_lossy_parameters(export, kind, config):
    with pytest.raises(ValueError):
        export([dict(atom_type=kind, config=config)])


def test_aliases_and_single_window():
    atoms = [
        dict(atom_type="beer_lambert_law", config=dict(DPF=[6, 4.25])),
        dict(atom_type="block_averaging", config=dict(tRange=[-2, 7], baseline_correction="mean")),
        dict(atom_type="block_averaging", config=dict(response_window=[0, 15])),
    ]
    steps = h.convert_flow_to_homer3(atoms).steps
    assert steps[0].params["DPF"] == [6.0, 4.25]
    assert [s.params["tRange"] for s in steps[1:]] == [[-2, 7], [-5, 15]]
    script = r.generate_r_script(r.convert_flow_to_analyzir(atoms))
    assert "DPF=c(6.0, 4.25)" in script
    assert "tRange=c(-2.0, 7.0)" in script and "tRange=c(-5.0, 15.0)" in script
    assert "Weight=2.5" in r._r_spline_params({"weight": 2.5})


def test_legacy_homer_parameters():
    assert h._map_notch_params({})[0]["hpf"] == -1
    assert h._map_notch_params(dict(lpf=-1, order=3, method="iir"))[0]["Order"] == 3
    assert h._map_bandpass_params(dict(method="fir", Order=5))[0]["Order"] == 5
    assert h._map_cbsi_params(dict(method="cbsi", alpha=0.6))[0]["alpha"] == 0.6
    for method, mapper in (
        ("pca", h._map_pca_params),
        ("spline", h._map_spline_params),
        ("wavelet", h._map_wavelet_params),
        ("ols", h._map_short_channel_params),
    ):
        assert mapper({"method": method})[1] == []
        assert mapper({"method": "other"})[1]
    with pytest.raises(ValueError):
        h._map_atom_params("unknown", {}, {})


@pytest.mark.parametrize("numeric", ["1e-3*2", "3e", "1e-999", "3, lpf=4", "NA", "1.2ms", "2)", "'2"])
def test_no_partial_r_number(numeric):
    with pytest.raises(ValueError):
        read_r._extract_r_param("lpf=" + numeric, "lpf")


def test_literal_types_and_quoted_commas():
    assert read_r._extract_r_param(r'label="a\",lpf=3,", nested=c(1,lpf=1), lpf=1.3e-2', "lpf") == 0.013
    assert (
        r._r_literal([None, True, False, 1, 1.25, math.nan, math.inf, -math.inf])
        == "c(NULL, TRUE, FALSE, 1, 1.25, NaN, Inf, -Inf)"
    )
    assert r._r_literal({}) == '"{}"'
    with pytest.raises(ValueError):
        r._r_argument_name("a b")
    with pytest.raises(ValueError):
        r._r_number(False, "lpf")
    custom = r.AnalyzIRScript(steps=[r.AnalyzIRStep(name="unknown", func="ignore")])
    assert "ignore(" not in r.generate_r_script(custom)


def test_malformed_r_vectors():
    for text in ("c(5,6)*2", "c(0,4)", "c(Inf,6)"):
        with pytest.raises(ValueError):
            read_r._parse_bll_r("DPF=" + text)
    for text in ("c(-1,3)*4", "c(1,3)", "c(-1,NaN)"):
        with pytest.raises(ValueError):
            read_r._parse_block_avg_r("tRange=" + text)
    with pytest.raises(ValueError):
        read_h._map_bll_params({"DPF": [-1, 6]})


@pytest.mark.parametrize("exporter", [r.convert_flow_to_analyzir, h.convert_flow_to_homer3])
@pytest.mark.parametrize("value", ["1e-999", "1__2", "9" * 400, [0.01]])
def test_filter_export_cannot_silently_change_cutoff(exporter, value):
    with pytest.raises(ValueError):
        exporter([{"atom_type": "filtering", "config": {"l_freq": value}}])


@pytest.mark.parametrize("exporter", [r.convert_flow_to_analyzir, h.convert_flow_to_homer3])
@pytest.mark.parametrize("key,values", [
    ("baseline_window", [-2, "1e-999"]),
    ("response_window", ["-1e-999", 5]),
])
def test_nonzero_window_boundary_cannot_round_to_onset(exporter, key, values):
    with pytest.raises(ValueError):
        exporter([{"atom_type": "block_averaging", "config": {key: values}}])


def test_homer_export_normalizes_scientific_notation_to_numbers():
    flow = [{"atom_type": "filtering", "config": {"l_freq": "2e-2", "h_freq": "5e-1", "order": "3e0"}}]
    parameters = h.convert_flow_to_homer3(flow).steps[0].params
    assert parameters == {"hpf": 0.02, "lpf": 0.5, "Order": 3}
    assert type(parameters["Order"]) is int


@pytest.mark.parametrize("order", [False, 0, -1, 2.5, "2.0000000000000001", 2**53])
def test_homer_export_requires_an_exact_positive_order(order):
    with pytest.raises(ValueError):
        h.convert_flow_to_homer3([{"atom_type": "filtering", "config": {"Order": order}}])


def test_decimal_limits_reject_unrepresentable_numbers_and_keep_subnormals():
    from fnirs_flow.adapters.export_parameters import pipeline_number

    assert pipeline_number("5e-324") == math.ulp(0.0)
    for bad in ("1__2", "1_2", "1e-999", "sNaN", True):
        with pytest.raises(ValueError):
            pipeline_number(bad)
