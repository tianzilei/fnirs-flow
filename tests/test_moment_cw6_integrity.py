"""Small on-disk exports with independently specified channel and clock semantics."""

import h5py
import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.adapters.kernel_flow import read_kernel_flow
from fnirs_flow.adapters.techen_cw6 import read_techen_cw6


def _moments(tmp_path, times=(10, 11, 12, 13), **changes):
    dest = tmp_path / "example.snirf"
    with h5py.File(dest, "w") as root:
        g = root.create_group("nirs")
        g["metaDataTags/LengthUnit"] = "cm"
        g["metaDataTags/TimeUnit"] = "second"
        g["probe/momentOrders"] = [2, 0, 1]
        g["probe/wavelengths"] = [760.0, 850.0]
        for name, label, pos in [("source", b"M9S1", 1), ("detector", b"M9D5", 5)]:
            g[f"probe/{name}Labels"] = [label]
            g[f"probe/{name}Pos3D"] = [[pos, 0, 0]]
        for i, unit in enumerate(["dimensionless", "picosecond", "picosecond ** 2"], 1):
            b = g.create_group(f"data{i}")
            b["time"] = times
            b["dataTimeSeries"] = np.arange(8).reshape(4, 2) + 10 * i
            for j in (1, 2):
                m = b.create_group(f"measurementList{j}")
                m["dataType"] = 1 if i == 1 else 301
                m["dataTypeIndex"] = [2, 3, 1][i - 1]
                m["sourceIndex"] = m["detectorIndex"] = 1
                m["wavelengthIndex"] = j
                m["dataUnit"] = unit
        for key, v in changes.items():
            if key in g:
                del g[key]
            g[key] = v
    return dest


def test_kernel_without_stim_and_precise_wavelength(tmp_path):
    recording = read_kernel_flow(_moments(tmp_path, **{"probe/wavelengths": [760.01234, 850.0]}))
    assert recording.ch_names == ["S1_D1 760.01234", "S1_D1 850"]
    np.testing.assert_array_equal(recording.get_data()[0], [10, 12, 14, 16])
    np.testing.assert_allclose(recording.info["chs"][1]["loc"][:3], [0.03, 0, 0])
    assert not len(recording.annotations)


def test_kernel_file_and_moment_identity(tmp_path):
    path = _moments(tmp_path)
    with pytest.raises(ValueError, match="moment_order"):
        read_kernel_flow(path, True)
    with h5py.File(path, "a") as h:
        h.create_group("nirs2")
    with pytest.raises(ValueError, match="one Kernel"):
        read_kernel_flow(path)


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("probe/momentOrders", [0, 2, 2], "orders"),
        ("metaDataTags/TimeUnit", "ms", "units"),
        ("probe/sourceLabels", [b"D1"], "labels"),
        ("probe/detectorPos3D", [[1.0, np.nan, 2.0]], "positions"),
        ("probe/wavelengths", [0.0, 850.0], "wavelength"),
        ("probe/wavelengths", [760.0, 760.0], "wavelength"),
        ("data1/measurementList2/sourceIndex", 0, "sourceIndex"),
        ("data1/measurementList2/wavelengthIndex", 1, "duplicate"),
        ("data1/measurementList2/dataUnit", "volt", "units"),
        ("data1/measurementList1/dataType", 999, "time-domain"),
        ("data3/measurementList1/dataTypeIndex", 3, "three distinct"),
        ("data2/time", [0, 1, 2, 3], "time axis"),
        ("data1/dataTimeSeries", np.ones((3, 2)), "measurement"),
        ("data1/dataTimeSeries", np.ones((4, 1)), "measurement"),
        ("data1/dataTimeSeries", -np.ones((4, 2)), "measurement"),
        ("stim1/data", [[10, -1, 1]], "stimulus"),
        ("stim1/data", [[np.nan, 1, 1]], "stimulus"),
        ("stim1/data", [[10]], "stimulus"),
    ],
)
def test_kernel_corrupt_export(tmp_path, field, value, error):
    changes = {field: value}
    if field.startswith("stim"):
        changes["stim1/name"] = "stim"
    source = _moments(tmp_path, **changes)
    with pytest.raises(ValueError, match=error):
        read_kernel_flow(source)


@pytest.mark.parametrize(
    "times",
    [
        np.arange(4, 0, -1, dtype=np.uint8),
        [0.0, 1e-10, 2e-10, 8e-10],
        [0.0, 1e-320, 2e-320, 3e-320],
        np.arange(4).reshape(2, 2),
        [-1e308, 1e308, 1e308, 1e308],
    ],
)
def test_kernel_clock_validation(tmp_path, times):
    with pytest.raises(ValueError, match="time axis"):
        read_kernel_flow(_moments(tmp_path, times))


def _cw6(tmp_path, *, gain=(3.0, 4.0), **updates):
    path = tmp_path / "raw.nirs"
    probe = dict(Lambda=[850, 760], MeasList=[[1, 1, 1, 1], [1, 1, 1, 2]], SrcPos=[1, 0, 0], DetPos=[5, 0, 0])
    payload = dict(
        SD=probe,
        systemInfo=dict(SDfilenm="cap", gain=gain),
        d=[[10, 2], [8, 3], [7, 4], [9, 5]],
        t=[3, 3.25, 3.5, 3.75],
    )
    for k, v in updates.items():
        (payload if k in ("d", "t", "s", "ml") else probe)[k] = v
    savemat(str(path), payload, appendmat=False)
    return path


@pytest.mark.parametrize("unit,scale", [("cm", 0.01), ("m", 1.0), ("mm", 0.001)])
def test_cw6_units_sorting_and_edges(tmp_path, unit, scale):
    raw = read_techen_cw6(_cw6(tmp_path, s=[1, 1, 0, 1], MeasListAct=[1, 1]), position_unit=unit)
    assert raw.ch_names == ["S1_D1 760", "S1_D1 850"]
    assert raw.info["sfreq"] == 4.0
    np.testing.assert_array_equal(raw.get_data(), [[2, 3, 4, 5], [10, 8, 7, 9]])
    np.testing.assert_allclose(raw.info["chs"][0]["loc"][:9], np.array([3, 0, 0, 1, 0, 0, 5, 0, 0]) * scale)
    np.testing.assert_allclose(raw.annotations.onset, [0.0, 0.75])
    assert list(raw.annotations.description) == ["stim_1", "stim_1"]


def test_cw6_no_inferred_units(tmp_path):
    raw = read_techen_cw6(_cw6(tmp_path))
    assert np.isnan(raw.info["chs"][0]["loc"][:9]).all()
    assert not len(raw.annotations)


@pytest.mark.parametrize(
    "unit,kwargs,err",
    [
        (None, dict(gain=[0]), "gain"),
        (None, dict(t=[0, 1, 2, 4]), "uniform"),
        (None, dict(t=[0.0, 1e-320, 2e-320, 3e-320]), "uniform"),
        (None, dict(t=[-1e308, 1e308, 1e308, 1e308]), "uniform"),
        (None, dict(MeasListAct=[1, 0]), "active"),
        (None, dict(MeasList=[[1, 1, 1, 1], [2, 1, 1, 2]]), "both distinct"),
        (None, dict(MeasList=[[1e100, 1, 1, 1], [1, 1, 1, 2]]), "contract"),
        (None, dict(Lambda=[1e100, 760]), "contract"),
        (None, dict(ml=[[1, 1, 1, 2], [1, 1, 1, 1]]), "contract"),
        (None, dict(s=[1, 0, 3, 0]), "binary"),
        ("inch", {}, "position_unit"),
        ("m", dict(DetPos=[1, 2]), "geometry"),
    ],
)
def test_cw6_corruption(tmp_path, unit, kwargs, err):
    with pytest.raises(ValueError, match=err):
        read_techen_cw6(_cw6(tmp_path, **kwargs), position_unit=unit)


def test_cw6_multiple_stimuli_and_container_checks(tmp_path):
    path = _cw6(tmp_path, s=[[0, 1], [1, 0], [1, 0], [0, 1]])
    raw = read_techen_cw6(path)
    np.testing.assert_allclose(raw.annotations.onset, [0, 0.25, 0.75])
    assert list(raw.annotations.description) == ["stim_2", "stim_1", "stim_2"]
    other = _moments(tmp_path)
    with pytest.raises(ValueError, match="SNIRF"):
        read_kernel_flow(path)
    with pytest.raises(ValueError, match="nirs"):
        read_techen_cw6(other)
    savemat(str(path), {"d": [1, 2]}, appendmat=False)
    with pytest.raises(ValueError, match="metadata"):
        read_techen_cw6(path)
    with h5py.File(other, "a") as h:
        del h["nirs/probe/momentOrders"]
    with pytest.raises(ValueError, match="metadata"):
        read_kernel_flow(other)
