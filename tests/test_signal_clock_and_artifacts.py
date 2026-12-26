"""Compare smoothing, sample clocks and masking with independent scalar cases."""

from math import fsum
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import preview_timeline as preview
from fnirs_flow.execution import recording_timeline as timeline
from fnirs_flow.processed_hb.artifacts import detect_processed_hb_artifacts, read_processed_hb_artifact_mask


def raw(values, fs=100.0, channels=1):
    data = np.asarray(values, float)
    return SimpleNamespace(
        n_times=data.size,
        ch_names=["x"] * channels,
        first_time=0,
        get_data=lambda *, picks, start, stop: data[None, start:stop],
        get_channel_types=lambda: ["fnirs_od"] * channels,
        info=dict(sfreq=fs, bads=["x"], chs=[{"unit": 0}] * channels),
    )


@pytest.mark.parametrize("scale", [1.0, 1e-100, 1e150, 1e308])
def test_window_means_do_not_depend_on_samples_before_gap(scale):
    r = raw([scale, scale, scale, np.nan, 1, 2, 3, 7])
    actual = timeline._channel_values(r, 0, 0, 8, 1)
    np.testing.assert_allclose(actual, [scale, scale, scale, np.nan, 1.5, 2, 4, 5], atol=0)
    np.testing.assert_equal(timeline._channel_values(r, 0, 4, 8, 1), actual[4:])


def test_streamed_trace_extrema_match_direct_buckets():
    # Force multiple chunks per recording and split buckets across reads.
    x = np.sin(np.arange(7023) * 0.01)
    x[127], x[128], x[511] = 50.0, -80.0, np.nan
    stream = timeline._stream_trace(raw(x, channels=8000), 0, 0, len(x), 0)
    direct = preview.sample_trace(x, 0)
    assert [(p.sample, p.value) for p in stream] == [(p.sample, p.value) for p in direct]
    assert len(stream) <= 2000
    assert not next(p.connected for p in stream if p.sample > 511)
    assert not timeline._stream_trace(raw(x), 0, 3, 3, 0)
    assert not timeline._stream_trace(raw(np.full(3000, np.nan)), 0, 0, 3000, 0)
    np.testing.assert_array_equal(
        [p.value for p in timeline._stream_trace(raw([2, 4, 8]), 0, 0, 3, 1)], [3, fsum([2, 4, 8]) / 3, 6]
    )


def test_grid_boundaries_and_annotation_limits(tmp_path, monkeypatch):
    pytest.importorskip("mne")
    rec = raw(np.arange(100))
    monkeypatch.setattr(timeline, "read_raw_snirf", lambda *a, **kw: rec)

    def page(start=0.07, end=0.14, **changes):
        return timeline.read_recording_timeline(tmp_path, "r", start_s=start, end_s=end, **{"channel": 0, **changes})

    displayed = page()
    assert displayed.channels[0].unit == "OD" and displayed.channels[0].bad
    assert [p.sample for p in displayed.points] == list(range(7, 14))
    assert page(0.070001, 0.14).points[0].sample == 8
    assert page(0.95, None, smoothing_s=0.02).points[-1].value == 98.5
    timeline.validate_annotation_location(tmp_path, 0, 0.999)
    for index, stamp in [(0, 1.0), (-1, 0), (1, 0)]:
        with pytest.raises(ValueError):
            timeline.validate_annotation_location(tmp_path, index, stamp)
    for kw in [
        dict(channel=-1),
        dict(channel=1),
        dict(start=-1),
        dict(end=0.07),
        dict(end=np.nan),
        dict(smoothing_s=-1),
        dict(smoothing_s=np.inf),
        dict(smoothing_s=1000),
    ]:
        with pytest.raises(ValueError):
            page(**kw)
    rec.info["sfreq"] = 0
    for func in [page, lambda: timeline.validate_annotation_location(tmp_path, 0, 1)]:
        with pytest.raises(ValueError):
            func()


@pytest.mark.parametrize("pair", [True, False])
def test_capture_with_unmodeled_channels_and_clipped_annotations(pair, tmp_path, monkeypatch):
    capture = preview.PreviewTimelineCapture()
    keys = dict(record_id="r", revision=1, input_seal="a", compiled_seal="b")
    with pytest.raises(ValueError):
        capture.publish(tmp_path, **keys)
    r = raw(np.arange(8))
    r.ch_names = ["A hbo", "A hbr", "aux"]
    r.get_channel_types = lambda: ["hbo", "hbr" if pair else "misc", "misc"]
    r.get_data = lambda **kw: np.ones((len(kw["picks"]), 8))
    assert not preview._signal_intervals(r, [0])
    r.annotations = [
        dict(description="other"),
        dict(description="bad", onset=-4, duration=1),
        dict(description="bad", onset=0.01, duration=0.02, ch_names=["aux"]),
    ]
    capture.observe("unrelated", r, {}, None)
    capture.observe(
        "build_design_matrix",
        r,
        {"event_id": {"A": 1}, "events": [(1, 3, 1), (2, 1, 2)]},
        dict(sfreq=100.0, n_samples=8),
    )
    capture.observe("first_level_glm", r, {}, {"channel_indices": [0, 1]})
    artifact = capture.publish(tmp_path, **keys)
    read = preview.read_preview_timeline
    page = read(artifact.resolve(), 0, None, 0)
    assert len(page.items) == 1 and page.items[0].condition == "A" and bool(page.hbo) == pair
    with pytest.raises(ValueError, match="overlap"):
        read(artifact, 0, None, -1)
    monkeypatch.setattr(preview, "_RESPONSE_LIMIT", 1)
    with pytest.raises(ValueError, match="response limit"):
        read(artifact, 0, None, 0)


def test_artifacts_invariant_to_chromophore_units():
    t = np.arange(101) / 10
    v = np.sin(t)
    v[30] = 40
    for magnitude in (1e-200, 1.0, 1e200):
        x = v[:, None] * magnitude
        result = detect_processed_hb_artifacts(dict(time_s=t, hbo=x, hbr=-x), padding_seconds_each_side=0.2)
        assert np.flatnonzero(result.mask[:, 0]).tolist() == list(range(28, 34))


def test_padding_on_irregular_clock_and_fully_missing_pairs():
    t = np.array([0, 0.1, 0.2, 5.0, 5.1, 5.2])
    x = np.column_stack([np.ones(6), np.full(6, np.nan)])
    x[2, 0] = np.nan
    data = dict(time_s=t, hbo=x, hbr=x)
    mask = detect_processed_hb_artifacts(data, padding_seconds_each_side=0.1).mask
    assert mask[:, 1].all()
    assert mask[:, 0].tolist() == [False, True, True, False, False, False]
    for k, v in [("derivative_z_threshold", 0), ("level_z_threshold", np.nan), ("padding_seconds_each_side", -1)]:
        with pytest.raises(ValueError):
            detect_processed_hb_artifacts(data, **{k: v})
    with pytest.raises(ValueError):
        detect_processed_hb_artifacts(dict(time_s=[0.0, 1.0], hbo=x[:2, :1], hbr=x[:2, :1]))


@pytest.mark.parametrize(
    "rows,target,tol",
    [
        ("", [0], 0),
        ("a,1\n", [0], 0),
        ("0,x\n", [0], 0),
        ("0,1,2\n", [0], 0),
        ("0,0\n0,1\n", [0], 0),
        ("0,1\n", [np.nan], 0),
        ("0,0\n1,1\n", [0.5], 1),
        ("0,1\n", [9], np.nan),
        ("0,1\n", [9], 0.1),
        ("0,1\n", [1, 0], 2),
        ("0,1\n", [], 2),
    ],
)
def test_invalid_mask_source_or_alignment(tmp_path, rows, target, tol):
    path = tmp_path / "mask.csv"
    path.write_text("time_s,ch-1\n" + rows)
    with pytest.raises(ValueError, match="ARTIFACT_MASK"):
        read_processed_hb_artifact_mask(path, target, ["ch-1"], max_time_deviation_s=tol)
