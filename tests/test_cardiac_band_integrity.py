"""Preserve frequency information and event timing across MNE operations."""

import numpy as np
import pytest

from fnirs_flow.adapters import mne_nirs_io as io
from fnirs_flow.adapters import mne_nirs_preprocessing as prep
from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
from fnirs_flow.adapters.mne_nirs_quality import cardiac_coupling_report
from tests.test_mne_channel_alignment import raw


def _cardiac(data, **kwargs):
    return cardiac_coupling_report(
        data, **dict(dict(band_low_hz=0.8, band_high_hz=1.5, window_seconds=10.0, step_seconds=10.0), **kwargs)
    )


def test_filter_history_constrains_cardiac_measures():
    recording = raw("fnirs_od")
    adapter = MneNirsAdapter()
    filtered = adapter.apply_filter(
        recording, filter_type="lowpass", h_freq=0.5, implementation="scipy_butterworth_sos"
    )
    assert recording.info["lowpass"] == 5
    assert filtered.info["lowpass"] == 0.5
    again = prep.filter_raw(filtered, 0.1, 2.0)
    assert again.info["highpass"] == 0.1 and again.info["lowpass"] == 0.5
    with pytest.raises(ValueError, match="Earlier filtering"):
        _cardiac(again)
    with pytest.raises(ValueError, match="prior filter"):
        adapter.compute_sci_qc(again)
    assert adapter.apply_short_channel_regression(recording, short_channel_threshold=0.001) is recording


@pytest.mark.parametrize("exponent", [-900, 0, 900])
def test_cardiac_coupling_is_invariant_to_scale(exponent):
    mne = pytest.importorskip("mne")
    r = raw("fnirs_od")
    carrier = np.sin(2 * np.pi * 1.1 * r.times)
    r._data[0] = np.ldexp(carrier, exponent)
    r._data[1] = -r._data[0]
    r._data[2] = 2.0
    extra = mne.io.RawArray(np.ones((1, r.n_times)), mne.create_info(["aux"], 10, "misc"), verbose=False)
    r.add_channels([extra], force_update_info=True)
    result = _cardiac(r)["channels"]
    assert set(result) == {"S1_D1", "S2_D2"}
    assert len(result["S1_D1"]) == 4
    for row in result["S1_D1"]:
        assert row["sci"] == pytest.approx(-1)
        assert 0.1 < row["peak_spectrum_power"] < 1
    for row in result["S2_D2"]:
        assert row["status"] == "flat_signal" and row["sci"] is None


def test_invalid_windows_and_measurements():
    data = raw("fnirs_od")
    with pytest.raises(ValueError, match="cycle"):
        _cardiac(data, window_seconds=0.8)
    with pytest.raises(ValueError, match="spectral bin"):
        _cardiac(data, band_low_hz=1.01, band_high_hz=1.02, window_seconds=2.0)
    data._data[2, 0] = np.nan
    with pytest.raises(ValueError, match="non-finite"):
        _cardiac(data)
    with pytest.raises(ValueError, match="finite"):
        MneNirsAdapter().apply_motion_correction(data)
    with pytest.raises(ValueError, match="one value"):
        prep.detect_bad_channels(raw().get_data(), sci_values=[1], fs=10.0)


def test_undefined_band_power_is_not_accepted(monkeypatch):
    import scipy.signal

    monkeypatch.setattr(scipy.signal, "sosfiltfilt", lambda sos, x: np.zeros_like(x))
    data = raw().get_data()
    result = prep.detect_bad_channels(data, fs=10.0, snr_threshold=0.0)
    assert result["bad_mask"].all() and np.isneginf(result["snr_values"]).all()


def test_native_header_and_companion_evidence(tmp_path):
    from scipy.io import savemat

    from tests.test_atom_agi_partial import _write_nirx_fixture

    folder = tmp_path / "native"
    expected = _write_nirx_fixture(folder)
    source = folder / "measurement.hdr"
    # No pulses in .nirs and no matching condition. Both origins are still possible.
    savemat(str(source.with_suffix(".nirs")), dict(t=np.arange(16) / 8, s=np.zeros(16)), appendmat=False)
    cond = folder / "Conditions"
    cond.mkdir()
    for onset in (1.0, [0.1, 0.2]):
        savemat(
            str(cond / "measurement_cond.dat"),
            dict(events=dict(names="condition1", onsets=onset, durations=0, units="seconds")),
            appendmat=False,
        )
        with pytest.warns(RuntimeWarning, match="unverified_condition_table"):
            data = io.read_raw_snirf(source, preload=True, verbose=False)
        np.testing.assert_allclose(data.get_data(), expected)
        assert not data._fnirs_flow_native["frame_base_verified"]
        assert data._fnirs_flow_native["events"][0]["onset"] == pytest.approx(0.25)


def test_nirx_native_without_decodable_frames(tmp_path, monkeypatch):
    mne = pytest.importorskip("mne")
    from fnirs_flow.acquisition.nirx_events import reconcile_nirx

    data = raw("misc")
    assert io.signal_artifact_type(data) == "SignalData"
    monkeypatch.setattr(mne.io, "read_raw_nirx", lambda *a, **kw: data)
    assert io.read_raw_nirx(tmp_path) is data
    data.set_annotations(mne.Annotations([data.n_times / 10], [0], ["2"]))
    assert reconcile_nirx(data, tmp_path / "run.hdr") is data
    assert not hasattr(data, "_fnirs_flow_native")


def test_cardiac_rejects_invalid_filter_result_and_windows(monkeypatch):
    data = raw("fnirs_od")
    with pytest.raises(ValueError, match="finite"):
        _cardiac(data, step_seconds=np.inf)
    monkeypatch.setattr("fnirs_flow.adapters.mne_nirs_quality.sosfiltfilt", lambda sos, x: np.full_like(x, np.nan))
    with pytest.raises(ValueError, match="filter output"):
        _cardiac(data)
