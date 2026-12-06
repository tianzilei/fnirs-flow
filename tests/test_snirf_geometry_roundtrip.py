"""Measured geometry survives interchange through the standard SNIRF fields."""

import warnings

import h5py
import numpy as np
import pytest

from fnirs_flow.acquisition.exports import write_snirf
from fnirs_flow.acquisition.signals import OpticalSignal
from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
from fnirs_flow.adapters.mne_nirs_io import MneSignalStageError, read_raw_snirf
from fnirs_flow.execution.task_inputs import TaskSignalStageError, inspect_mne_task_inputs


@pytest.fixture
def optical_signal():
    return OpticalSignal(np.ones((20, 1, 2)) * 100, np.arange(20) / 10,
                         [{"channel_id": 1, "source_id": "S1", "detector_id": "D1"}], np.array([760., 850.]))


@pytest.fixture
def geometry():
    return {"unit": "mm", "source_frame": "head", "optodes": {"S1": [0, 0, 40], "D1": [30, 0, 40]},
            "references": {"Nz": {"xyz_mm": [0, 110, 0]}, "AL": {"xyz_mm": [-70, 0, 0]},
                           "AR": {"xyz_mm": [70, 0, 0]}}}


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
    np.testing.assert_allclose(positions["nasion"], [0, .11, 0])
    np.testing.assert_allclose(positions["lpa"], [-.07, 0, 0])
    np.testing.assert_allclose(positions["rpa"], [.07, 0, 0])
    np.testing.assert_allclose(raw.info["chs"][0]["loc"][6:9], [.03, 0, .04])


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


@pytest.mark.parametrize(
    ("processed_labels", "channel_types", "artifact_type"),
    [
        (None, ["fnirs_cw_amplitude", "fnirs_cw_amplitude"], "RawIntensity"),
        (("dOD", "dOD"), ["fnirs_od", "fnirs_od"], "OpticalDensity"),
        (("HbO", "HbR"), ["hbo", "hbr"], "HaemoglobinData"),
    ],
    ids=["raw-intensity", "optical-density", "haemoglobin"],
)
def test_read_run_registers_the_snirf_signal_type(
    tmp_path, optical_signal, geometry, processed_labels, channel_types, artifact_type
):
    pytest.importorskip("mne")
    # SNIRF optode positions are floating-point coordinates.
    geometry["optodes"] = {
        name: [float(coordinate) for coordinate in position] for name, position in geometry["optodes"].items()
    }
    path = write_snirf(optical_signal, tmp_path / "run.snirf", geometry=geometry)
    if processed_labels is not None:
        with h5py.File(path, "r+") as snirf:
            for index, label in enumerate(processed_labels, start=1):
                measurement = snirf[f"nirs/data1/measurementList{index}"]
                measurement["dataType"][()] = 99999
                measurement["dataTypeLabel"] = label.encode("ascii")

    adapter = MneNirsAdapter()
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Extraction of measurement date.*", category=RuntimeWarning)
        raw = adapter.read_run(path)

    assert raw.get_channel_types() == channel_types
    artifact, = adapter.artifacts.all()
    assert artifact.step_id == "read_run"
    assert artifact.artifact_type == artifact_type

    events = tmp_path / "events.tsv"
    events.write_text("onset\tduration\ttrial_type\n0.3\t0.2\ttapping\n", encoding="utf-8")
    if processed_labels is None:
        counts, _ = inspect_mne_task_inputs(path, events, excluded_conditions=[], threshold=0.01)
        assert counts == {"tapping": 1}
    else:
        with pytest.raises(TaskSignalStageError, match=artifact_type):
            inspect_mne_task_inputs(path, events, excluded_conditions=[], threshold=0.01)
        with pytest.raises(MneSignalStageError, match=artifact_type):
            adapter.to_optical_density(raw)
