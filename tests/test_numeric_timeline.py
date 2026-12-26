"""Timeline order, coverage clipping, GLM units, and signal-free recordings."""

from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.execution import preview_timeline as t


def publish(cap, tmp_path):
    return cap.publish(tmp_path, record_id="demo", revision=1, input_seal="a" * 64, compiled_seal="b" * 64)


def test_events_only(tmp_path, monkeypatch):
    cap = t.PreviewTimelineCapture()
    with pytest.raises(ValueError, match="time axis"):
        publish(cap, tmp_path)
    raw = NS(ch_names=["X"], get_channel_types=lambda: ["stim"])
    cap.observe("ignore", None, {}, None)
    cap.observe(
        "build_design_matrix",
        raw,
        {"events": [[5, 3, 1], [8, 0, 2]], "event_id": {"f": 1}},
        dict(sfreq=10, n_samples=20),
    )
    cap.observe("first_level_glm", raw, {}, dict(channel_indices=[]))
    f = publish(cap, tmp_path)
    page = t.read_preview_timeline(f, 0, None, 0)
    assert not page.hbo and not page.hbr and page.metadata.channel is None
    assert len(page.items) == 1 and page.items[0].start_s == 0.5
    for args in [(0, 1, -1), (1, 1, 0), (2, 4, 0)]:
        with pytest.raises(ValueError, match="overlap"):
            t.read_preview_timeline(f, *args)
    monkeypatch.setattr(t, "_RESPONSE_LIMIT", 1)
    with pytest.raises(ValueError, match="response limit"):
        t.read_preview_timeline(f, 0, 1, 0)


def test_retain_pair_clip_bounds(tmp_path):
    cap = t.PreviewTimelineCapture()

    def samples(picks, units):
        assert picks == [1, 0] and units == dict(hbo="µM", hbr="µM")
        return np.vstack([np.arange(20.0), -np.arange(20.0)])

    def ann(kind, start, dur, **extras):
        return dict(description=kind, onset=start, duration=dur, **extras)

    raw = NS(
        ch_names=["S1_D1 hbr", "S1_D1 hbo"],
        n_times=20,
        first_time=5.0,
        info=dict(sfreq=10.0),
        get_channel_types=lambda: ["hbr", "hbo"],
        get_data=samples,
        time_as_index=lambda bounds, use_rounding: np.rint(np.array(bounds) * 10).astype(int),
        annotations=[
            ann("bad_acq_skip", 4.5, 1.0),
            ann("BAD", 6.5, 2.0),
            ann("BAD", 7.5, 1.0),
            ann("BAD", 6, 0.5, ch_names=["unrelated"]),
            ann("stim", 5, 1.0),
        ],
    )
    cap.observe("build_design_matrix", raw, {"_bids_event_audit": []}, dict(sfreq=10, n_samples=20))
    cap.observe("first_level_glm", raw, {}, dict(channel_indices=[0, 1]))
    assert np.isnan(cap.signal[:, :5]).all() and np.all(cap.signal[:, 5] == [5.0, -5.0])
    assert [(x.start_s, x.end_s) for x in cap.intervals] == [(0.0, 0.5), (1.5, 2.0)]
    page = t.read_preview_timeline(publish(cap, tmp_path), 0, None, 0)
    assert len(page.items) == 2 and page.hbo and page.hbr
