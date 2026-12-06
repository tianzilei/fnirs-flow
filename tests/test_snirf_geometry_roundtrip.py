"""Measured geometry survives interchange through the standard SNIRF fields."""

import warnings

import h5py
import numpy as np
import pytest

from fnirs_flow.acquisition.exports import write_snirf
from fnirs_flow.acquisition.signals import OpticalSignal
from fnirs_flow.adapters.mne_nirs_io import read_raw_snirf


@pytest.fixture
def optical_signal():
    return OpticalSignal(
        np.ones((20, 1, 2)) * 100,
        np.arange(20) / 10,
        [{"channel_id": 1, "source_id": "S1", "detector_id": "D1"}],
        np.array([760.0, 850.0]),
    )


@pytest.fixture
def geometry():
    return {
        "unit": "mm",
        "source_frame": "head",
        "optodes": {"S1": [0, 0, 40], "D1": [30, 0, 40]},
        "references": {"Nz": {"xyz_mm": [0, 110, 0]}, "AL": {"xyz_mm": [-70, 0, 0]}, "AR": {"xyz_mm": [70, 0, 0]}},
    }


@pytest.mark.parametrize("unit,scale", [("mm", 1), ("m", 0.001)])
def test_standard_fiducials_and_optodes_roundtrip(tmp_path, optical_signal, geometry, unit, scale):
    pytest.importorskip("mne")
    path = write_snirf(optical_signal, tmp_path / "probe.snirf", geometry=geometry, length_unit=unit)
    with h5py.File(path) as h:
        assert h["nirs/metaDataTags/LengthUnit"].asstr()[()] == unit
        np.testing.assert_allclose(h["nirs/probe/landmarkPos3D"][0], [0, 110 * scale, 0])
        assert h["nirs/probe/sourcePos3D"].dtype.kind == "f"
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Extraction of measurement date.*", category=RuntimeWarning)
        raw = read_raw_snirf(path, verbose="ERROR")
    positions = raw.get_montage().get_positions()
    np.testing.assert_allclose(positions["nasion"], [0, 0.11, 0])
    np.testing.assert_allclose(positions["lpa"], [-0.07, 0, 0])
    np.testing.assert_allclose(positions["rpa"], [0.07, 0, 0])
    np.testing.assert_allclose(raw.info["chs"][0]["loc"][6:9], [0.03, 0, 0.04])


def test_unknown_frame_is_not_marked_as_head(tmp_path, optical_signal, geometry):
    geometry["source_frame"] = "device"
    path = write_snirf(optical_signal, tmp_path / "unknown.snirf", geometry=geometry)
    with h5py.File(path) as h:
        assert h["nirs/metaDataTags/MNE_coordFrame"][0] == 0
        assert "landmarkPos3D" in h["nirs/probe"]


@pytest.mark.parametrize("change", ["frame", "unit", "nonfinite", "duplicate"])
def test_invalid_geometry_does_not_create_partial_file(tmp_path, optical_signal, geometry, change):
    if change == "frame":
        geometry["source_frame"] = "mni"
    elif change == "unit":
        geometry["unit"] = "m"
    elif change == "nonfinite":
        geometry["references"]["Nz"]["xyz_mm"][0] = np.nan
    else:
        geometry["references"]["nasion"] = geometry["references"]["Nz"]
    path = tmp_path / "invalid.snirf"
    with pytest.raises(ValueError, match="SNIRF_"):
        write_snirf(optical_signal, path, geometry=geometry)
    assert not path.exists()
