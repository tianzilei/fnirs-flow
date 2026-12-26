"""Trigger timing on offset recordings and MATLAB companion consistency."""

from datetime import datetime, timezone

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.acquisition import matlab_nirs as native
from fnirs_flow.acquisition.nirx_events import reconcile_nirx


def recording(absolute=False):
    mne = pytest.importorskip("mne")
    raw = mne.io.RawArray(np.ones((1, 100)), mne.create_info(["a"], 4.), first_samp=8, verbose=False)
    if absolute:
        raw.set_meas_date(datetime(2020, 1, 2, tzinfo=timezone.utc))
    raw.set_annotations(mne.Annotations([3., 4.], [.5, .25], ["BAD gap", "edge boundary"]))
    return raw


@pytest.mark.parametrize("absolute", [True, False])
def test_reconciliation_does_not_shift_or_lose_annotations(tmp_path, absolute):
    raw = recording(absolute)
    hdr = tmp_path / "data.hdr"
    hdr.with_suffix(".evt").write_text("0 1\n99 1")
    for _ in range(2):
        reconcile_nirx(raw, hdr, normalized_markers=True)
        np.testing.assert_array_equal(raw.annotations.description, ["M1", "BAD gap", "edge boundary", "M1"])
        np.testing.assert_allclose(raw.annotations.onset - raw.first_time, [0., 3., 4., 24.75])
        assert [e["sample"] for e in raw._fnirs_flow_native["events"]] == [0, 99]


def test_matlab_edges_resolve_frame_origin(tmp_path):
    raw = recording()
    hdr = tmp_path / "data.hdr"
    hdr.with_suffix(".evt").write_text("11 1")
    path = hdr.with_suffix(".nirs")
    savemat(path, {"t": raw.times / 2})
    with pytest.raises(ValueError, match="incompatible"):
        reconcile_nirx(raw, hdr)
    savemat(path, {"t": raw.times, "s": np.arange(100) == 20})
    with pytest.raises(ValueError, match="CONFLICT"):
        reconcile_nirx(raw, hdr)
    savemat(path, {"t": 3. + raw.times, "s": np.arange(100) == 10})
    reconcile_nirx(raw, hdr)
    assert raw._fnirs_flow_native["frame_base"] == 1
    assert raw._fnirs_flow_native["events"][0]["onset"] == 2.5


def test_native_labels_and_incomplete_condition_file(tmp_path):
    import mne

    raw = recording()
    hdr = tmp_path / "data.hdr"
    raw.set_annotations(mne.Annotations([1., 2., 3., 4., 5.], [1.] * 5, ["1", "1.5", "-1", "event", "2"]))
    path = tmp_path / "Conditions" / "data_cond.dat"
    path.parent.mkdir()
    savemat(path, {"events": dict(units="seconds", names="condition1", onsets=1, durations=3)})
    with pytest.warns(RuntimeWarning, match="NIRS_EVENT_REVIEW"):
        reconcile_nirx(raw, hdr)
    assert [e["sample"] for e in raw._fnirs_flow_native["events"]] == [4, 20]
    np.testing.assert_equal(raw.annotations.duration, [0., 1., 1., 1., 0.])
    path.unlink()
    hdr.with_suffix(".evt").write_text("4 0 1")
    with pytest.warns(RuntimeWarning, match="trigger_conflict"):
        _, issues = native._events(hdr, raw.times, [(4, 1)])
    assert issues == ["trigger_conflict:data.evt"]


def test_reject_inconsistent_markers_and_units(tmp_path):
    path = tmp_path / "markers.evt"
    path.write_text("3.5 1 0")
    with pytest.raises(ValueError, match="EVT"):
        native._evt(path)
    for spec in [dict(units="samples"), dict(units="seconds"),
                 dict(units="seconds", names="condition1", onsets=1, durations=-1)]:
        condition = tmp_path / "condition.dat"
        savemat(condition, dict(events=spec))
        with pytest.raises(ValueError, match="CONDITION"):
            native._conditions(condition)
    with pytest.raises(ValueError, match="TIME"):
        native._seconds(np.array([np.nan]))


def test_measurement_order_and_malformed_probe(tmp_path):
    path = tmp_path / "data.nirs"
    probe = dict(SpatialUnit="cm", Lambda=[850, 760], SrcPos=[0., 0.], DetPos=[0., 3.],
                 MeasList=[[1, 1, 1, 1], [1, 1, 1, 2]], MeasListAct=[1, 1])
    values = dict(SD=probe, d=np.arange(1., 9.).reshape(4, 2), t=np.arange(4.))
    savemat(path, values)
    signal, meta = native.read_matlab_nirs(path)
    np.testing.assert_equal(signal.data[:, 0, :], values["d"][:, ::-1])
    assert meta["optodes"]["D1"] == [0., 30., 0.]
    for changes, reason in [
        (dict(SD=0), "SD"), (dict(d=np.ones((3, 2))), "MEASUREMENTS"),
        (dict(SD=dict(probe, Lambda=[760, 760])), "WAVELENGTHS"),
        (dict(SD=dict(probe, MeasListAct=[1, 2])), "ACTIVE"),
        (dict(SD=dict(probe, SrcPos=[0., np.nan])), "GEOMETRY"),
        (dict(d=-values["d"]), "INTENSITY"),
    ]:
        savemat(path, {**values, **changes})
        with pytest.raises(ValueError, match=reason):
            native.read_matlab_nirs(path)
