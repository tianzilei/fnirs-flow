"""Match optical conversions against a forward model and verify event identity."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.acquisition import mbll, signals
from fnirs_flow.acquisition.exports import write_snirf


@pytest.fixture
def optical():
    return signals.OpticalSignal(
        np.ones((8, 1, 2)),
        np.arange(8) + 10.0,
        [{"channel_id": 5, "source_id": "S1", "detector_id": "D1"}],
        np.array([850.0, 760.0]),
        flags=np.arange(8),
        dark=np.zeros((8, 1)),
    )


def test_named_events_do_not_require_vendor_protocol_code(tmp_path, optical):
    pytest.importorskip("mne")
    h5py = pytest.importorskip("h5py")
    optical.metadata["events"] = [
        {"onset": 12.0, "duration": 1.0, "trial_type": "left"},
        {"onset": 15.0, "duration": 0.0, "protocol_type": 2},
    ]
    raw = signals.to_mne(optical)
    assert list(raw.annotations.description) == ["left", "protocol_type_2"]
    np.testing.assert_array_equal(raw.annotations.onset, [2.0, 5.0])
    with h5py.File(write_snirf(optical, tmp_path / "test.snirf")) as data:
        assert data["nirs/stim1/name"][()] == b"left"
        np.testing.assert_array_equal(data["nirs/stim2/data"][()], [[15.0, 0.0, 1.0]])
    optical.metadata["event_time_source"] = "none"
    assert not len(signals.to_mne(optical).annotations)
    with h5py.File(write_snirf(optical, tmp_path / "no-events.snirf")) as data:
        assert "stim1" not in data["nirs"]


@pytest.mark.parametrize("changes", [{"trial_type": ""}, {"onset": np.inf}, {"duration": -1.0}, {"duration": np.nan}])
def test_bad_event_rejected_before_writing(tmp_path, optical, changes):
    pytest.importorskip("h5py")
    optical.metadata["events"] = [{"onset": 10.0, "duration": 1.0, "trial_type": "task", **changes}]
    path = tmp_path / "invalid.snirf"
    with pytest.raises(ValueError, match="EVENT"):
        write_snirf(optical, path)
    assert not path.exists()


def test_optical_signal_guards(optical):
    pytest.importorskip("mne")
    with pytest.raises(ValueError, match="CHANNEL_SELECTION_UNKNOWN_ID"):
        signals.select(optical, exclude_channels=[6])
    with pytest.raises(ValueError, match="OPTICAL_PROBE_INDEX"):
        signals.optode_labels(optical, {"optodes": {"S3": [0, 0, 0]}})
    for edit, error in [
        (dict(stage="native_hb"), "MNE_INPUT_STAGE"),
        (dict(data=optical.data * 0), "MNE_INTENSITY_INVALID"),
        (dict(time=optical.time**2), "MNE_NONUNIFORM_TIME"),
    ]:
        with pytest.raises(ValueError, match=error):
            signals.to_mne(replace(optical, **edit))
    raw = signals.to_mne(optical, {"optodes": {"S1": [0, 0, 0]}})
    provenance = raw._fnirs_flow_acquisition
    assert np.isnan(raw.info["chs"][0]["loc"][:3]).all()
    raw.crop(2, 5)
    aligned = signals.aligned_acquisition_samples(raw, provenance)
    np.testing.assert_array_equal(aligned["flags"], [2, 3, 4, 5])
    with pytest.raises(ValueError, match="RECORD_ALIGNMENT"):
        signals.aligned_acquisition_samples(raw, dict(provenance, errors=[0] * 4))
    with pytest.raises(ValueError, match="OMM_OPTIONS"):
        signals.read_omm("unused", sidecar_policy="unsupported")
    with pytest.raises(ValueError, match="ACQUISITION_EVENT"):
        signals.to_mne(replace(optical, metadata={"events": [{"onset": 0, "duration": 1}]}))
    raw64 = replace(optical, data=optical.data.astype("i8") * 2**55, dark=optical.dark.astype("i8") + 1)
    assert signals.dark_correct(raw64).data[0, 0, 0] == 2**55 - 1


def test_physical_distances_bind_names(optical):
    pytest.importorskip("mne")
    raw = signals.to_mne(optical)
    provenance = raw._fnirs_flow_acquisition
    row = optical.channels[0]
    geometry = dict(unit="mm", stage="subject", channels=[dict(row, distance_mm=25.0)])
    np.testing.assert_array_equal(mbll.geometry_distances(raw, provenance, geometry), [0.025] * 2)
    for distance, code in [(None, "PHYSICAL_DISTANCE_REQUIRED"), (np.nan, "MBLL_PHYSICAL_DISTANCES_INVALID")]:
        geometry["channels"][0]["distance_mm"] = distance
        with pytest.raises(ValueError, match=code):
            mbll.geometry_distances(raw, provenance, geometry)
    for mapping in [[], provenance["mapping"] * 2]:
        with pytest.raises(ValueError, match="MBLL_CHANNEL_MAPPING_CHANGED"):
            mbll.geometry_distances(raw, {"mapping": mapping}, geometry)


@pytest.mark.parametrize("with_clock", [True, False])
def test_unsorted_forward_model_bad_pair_and_clock(optical, with_clock):
    mne = pytest.importorskip("mne")
    from scipy.io import loadmat

    spectrum = loadmat(Path(mne.__file__).parent / "data/extinction_coef.mat")["extinct_coef"]
    eps = np.stack([spectrum[spectrum[:, 0] == wave, 1:3][0] for wave in optical.wavelengths])
    expected = np.vstack([np.arange(8) * 1e-6, np.arange(7, -1, -1) * -2e-6])
    od = (eps @ (expected * 1000) * 0.2303 * 0.03 * 6).T[:, None, :]
    raw = signals.to_mne(replace(optical, data=od, stage="optical_density"), track_acquisition=False)
    if with_clock:
        raw.set_meas_date(datetime(2020, 1, 1, tzinfo=timezone.utc))
    raw.set_annotations(mne.Annotations([3.0], [0.25], ["task"]))
    raw.crop(1)
    raw.info["bads"] = [raw.ch_names[0]]
    result = mbll.explicit_distance_mbll(raw, 6, [0.03, 0.03])
    assert result.info["bads"] == ["S1_D1 hbo", "S1_D1 hbr"]
    assert result.first_samp == 1
    np.testing.assert_array_equal(result.annotations.onset, [3.0])
    np.testing.assert_allclose(result.get_data(), expected[:, 1:], atol=1e-19)


def test_invalid_od_spectrum_and_solver(optical, monkeypatch):
    pytest.importorskip("mne")
    solve = mbll.explicit_distance_mbll
    with pytest.raises(ValueError, match="OD_REQUIRED"):
        solve(signals.to_mne(optical), 1, [0.03] * 2)
    raw = signals.to_mne(replace(optical, stage="optical_density"))
    for factors, distances, error in [
        ([1.0], [0.03] * 2, "WAVELENGTH_FACTORS"),
        (0.0, [0.03] * 2, "WAVELENGTH_FACTORS"),
        (1, [0.03], "PHYSICAL_DISTANCES"),
        (1, [0.03, 0.04], "PAIR_DISTANCE"),
        (1e308, [0.5] * 2, "NONFINITE_INPUT"),
        ([1, 1e-100], [0.03] * 2, "SPECTRUM_RANK"),
    ]:
        with pytest.raises(ValueError, match=error):
            solve(raw, factors, distances)
    split = raw.copy().rename_channels({"S1_D1 850": "S2_D1 850"})
    with pytest.raises(ValueError, match="INCOMPLETE_WAVELENGTH"):
        solve(split, 1, [0.03] * 2)
    monkeypatch.setattr(np.linalg, "lstsq", lambda *a, **kw: (np.array([[np.nan]]), None, 2, None))
    with pytest.raises(ValueError, match="NONFINITE_RESULT"):
        solve(raw, 1, [0.03] * 2)
