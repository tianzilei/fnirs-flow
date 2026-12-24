"""Verify Kernel moment decoding and distance-stratified, paired channel QC."""

import numpy as np
import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.flow.models import FlowGraph
from fnirs_flow.registry.atom_templates import ALL_METHOD_ATOM_TEMPLATES, create_method_atom_library


def _compile(template, tmp_path, **parameters):
    atom = create_method_atom_library().create_atom(
        template, atom_id="target", config_override=parameters
    )
    graph = FlowGraph(flow_id="contract", flow_atoms=[atom])
    return compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path).execution_dag


def test_template_defaults_and_constraints(tmp_path):
    templates = {t.template_id: t for t in ALL_METHOD_ATOM_TEMPLATES}
    kernel = templates["kernel_reader"]
    spec = kernel.parameter_specs["moment_order"]
    assert (spec["minimum"], spec["maximum"], spec["step"]) == (0, 2, 1)
    assert kernel.parameter_options["data_type"] == ["time_domain"]
    assert _compile("kernel_reader", tmp_path).atom_map()["target"].parameters["moment_order"] == 0
    for unsupported in (-1, 3, True, 1.5):
        with pytest.raises(ValueError, match="moment_order"):
            _compile("kernel_reader", tmp_path, moment_order=unsupported)
    with pytest.raises(ValueError, match="time_domain"):
        _compile("kernel_reader", tmp_path, data_type="continuous_wave")
    sci = templates["atom_stratified_channel_qc_audit"].parameter_specs["sci_threshold"]
    assert (sci["minimum"], sci["maximum"]) == (0, 1)


@pytest.mark.parametrize("order", [0, 1, 2])
def test_kernel_moment_selection(tmp_path, order):
    import h5py

    # Shuffle the blocks so the reader must identify the moment from the measurement list.
    source = tmp_path / "moments.snirf"
    times = np.arange(8) / 4
    units = ("dimensionless", "picosecond", "picosecond ** 2")
    with h5py.File(source, "w") as h5:
        nirs = h5.create_group("nirs")
        nirs["metaDataTags/LengthUnit"] = "mm"
        nirs["metaDataTags/TimeUnit"] = "s"
        nirs["probe/momentOrders"] = [0, 1, 2]
        nirs["probe/sourceLabels"] = [b"M1S1"]
        nirs["probe/detectorLabels"] = [b"M1D1"]
        nirs["probe/sourcePos3D"] = [[10., 0., 0.]]
        nirs["probe/detectorPos3D"] = [[40., 0., 0.]]
        nirs["probe/wavelengths"] = [760., 850.]
        nirs["stim1/name"] = "marker"
        nirs["stim1/data"] = [[0.5, 0.25, 1.]]
        for index, moment in enumerate((2, 0, 1), start=1):
            block = nirs.create_group(f"data{index}")
            block["time"] = times
            block["dataTimeSeries"] = np.column_stack((times + 1, times + 2)) + moment * 10
            for wave in (1, 2):
                item = block.create_group(f"measurementList{wave}")
                item["dataType"] = 301 if moment else 1
                item["dataTypeIndex"] = moment + 1
                item["sourceIndex"] = item["detectorIndex"] = 1
                item["wavelengthIndex"] = wave
                item["dataUnit"] = units[moment]

    raw = create_default_registry().execute(
        "kernel_reader", OperationContext(None, None, {"path": source, "moment_order": order})
    )
    np.testing.assert_allclose(raw.get_data(), np.vstack((times + 1, times + 2)) + order * 10)
    np.testing.assert_allclose(raw.times, times)
    np.testing.assert_allclose(raw.info["chs"][0]["loc"][3:9], [0.01, 0, 0, 0.04, 0, 0])
    assert raw.get_channel_types(unique=True) == (["misc"] if order else ["fnirs_cw_amplitude"])
    np.testing.assert_allclose(raw.annotations.onset, [0.5])
    assert list(raw.annotations.description) == ["marker"]


def _qc(qc, geometry, **parameters):
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

    return create_default_registry().execute("stratified_channel_qc_audit", OperationContext(
        MneNirsAdapter(), None, {"_inputs": {"channel_qc": qc, "geometry": geometry}, **parameters}
    ))["qc_report"]


def test_distance_strata_and_rejections(tmp_path):
    thresholds = {"sci_threshold": .75, "short_channel_max_mm": 10.}
    assert _compile("atom_stratified_channel_qc_audit", tmp_path, **thresholds).atom_map()["target"]
    with pytest.raises(ValueError, match="short_channel_max_mm"):
        _compile("atom_stratified_channel_qc_audit", tmp_path)
    qc = {"channel_names": ["S1_D1 760", "S1_D2 850", "S1_D1 850", "S1_D2 760"],
          "sci_values": [.75, None, .9, .8]}
    rows = [{"source_id": "S1", "detector_id": "D2", "distance_mm": 30},
            {"source_id": "S1", "detector_id": "D1", "distance_mm": 10}]
    result = _qc(qc, {"channels": rows}, **thresholds)
    assert result["short"] == dict(total=1, invalid=0, passed=1, failed=0, pass_rate=1.)
    assert result["long"] == dict(total=1, invalid=1, passed=0, failed=1, pass_rate=0.)
    assert _qc(qc, {"channels": rows}, sci_threshold=.8, short_channel_max_mm=5)["short"]["pass_rate"] is None
    for invalid in [rows[:1], rows * 2, [dict(rows[0], distance_mm=None), rows[1]]]:
        with pytest.raises(ValueError):
            _qc(qc, {"channels": invalid}, **thresholds)
