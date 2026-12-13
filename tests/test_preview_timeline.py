"""Acceptance for the guided timeline's time axis, QC and response budget."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.adapters.mne_nirs_analysis import _canonical_hrf, build_design_matrix
from fnirs_flow.data.bids_events import BidsEventAudit, parse_bids_events_tsv
from fnirs_flow.execution.preview_timeline import PreviewTimelineCapture, read_preview_timeline


def _publish(capture, tmp_path):
    return capture.publish(tmp_path, record_id="sub-01_task-test", revision=1, input_seal="input", compiled_seal="plan")


def test_timeline_matches_overlapping_and_clipped_stimuli_and_keeps_confirmed_gaps(tmp_path):
    mne = pytest.importorskip("mne")
    sfreq, n = 10.0, 80
    path = tmp_path / "events.tsv"
    path.write_text(
        "onset\tduration\ttrial_type\tinclude\n"
        "-0.4\t1.3\ttask\t1\n"
        "0.5\t0\tcontrol\t1\n"
        "0.6\t1\trest\t1\n"
        "0.8\t0.3\ttask\t0\n"
        "0.7\t0.4\ttask\t1\n"
        "7.8\t1.1\ttask\t1\n"
        "9\t1\ttask\t1\n"
        "n/a\tn/a\tunknown\t0\n"
        "1.2\t\ttask\t1\n",
        encoding="utf-8",
    )
    audit: list[BidsEventAudit] = []
    events, event_id = parse_bids_events_tsv(str(path), sfreq, excluded_conditions=["rest"], audit=audit)
    ordinary = parse_bids_events_tsv(str(path), sfreq, excluded_conditions=["rest"])
    np.testing.assert_array_equal(events, ordinary[0])
    assert event_id == ordinary[1]

    values = np.array([np.arange(n), -np.arange(n), np.arange(n), -np.arange(n)]) * 1e-6
    values[3, 60:62] = np.nan
    raw = mne.io.RawArray(values, mne.create_info(
        ["S1_D1 hbo", "S1_D1 hbr", "S2_D2 hbo", "S2_D2 hbr"], sfreq, ["hbo", "hbr", "hbo", "hbr"],
    ), first_samp=130, verbose="ERROR")
    raw.set_annotations(mne.Annotations([3.0, 4.0], [0.5, 0.25], ["BAD_ACQ_SKIP", "BAD_motion"]))
    design = build_design_matrix(raw, events, event_id, sfreq, drift_order=0, high_pass=0)
    stim = np.zeros((n, 2))
    # The clipped block ends at 0.9 s. Sustained input adds seconds
    # per sample, including overlaps. Point events carry one unit each.
    stim[:9, 0] = 1 / sfreq
    stim[7:11, 0] += 1 / sfreq
    stim[12, 0] = 1
    stim[78:80, 0] = 1 / sfreq
    stim[5:6, 1] = 1
    hrf = _canonical_hrf(sfreq, "glover")
    for index in range(2):
        np.testing.assert_allclose(design["design_matrix"][:, index], np.convolve(stim[:, index], hrf)[:n])

    qc_raw = mne.io.RawArray(np.ones((4, n)), mne.create_info(
        ["S1_D1 760", "S1_D1 850", "S2_D2 760", "S2_D2 850"], sfreq, ["fnirs_cw_amplitude"] * 4,
    ), verbose="ERROR")
    capture = PreviewTimelineCapture()
    capture.observe("compute_qc", qc_raw, {}, {
        "n_channels": 4, "n_bad_channels": 1, "bad_channel_mask": [False, False, False, True],
    })
    capture.observe("build_design_matrix", raw, {"_bids_event_audit": audit}, design)
    capture.observe("first_level_glm", raw, {}, {
        "channel_indices": [0, 1, 2], "data_quality": {"excluded_channel_indices": [3]},
    })
    page = read_preview_timeline(_publish(capture, tmp_path), 0, None, 0)
    assert page.metadata.channel == "S1_D1" and page.metadata.signal_unit == "µM"
    assert page.metadata.time_origin == "first_stored_sample"
    assert (page.metadata.qc.representative_status, page.metadata.qc.glm_excluded_channels) == ("pass", 1)
    by_row = {item.source_row: item for item in page.items if item.source_row is not None}
    assert [(by_row[row].start_sample, by_row[row].end_sample) for row in (2, 3, 6, 7)] == [
        (0, 9), (5, 6), (7, 11), (78, 80),
    ]
    assert by_row[2].onset_s == -0.4 and by_row[3].duration_s == 0
    assert [by_row[row].reason for row in (4, 5, 8, 9)] == [
        "excluded_condition", "include_flag", "outside_recording", "include_flag",
    ]
    assert by_row[9].start_s is None
    assert by_row[10].duration_s is None and (by_row[10].start_sample, by_row[10].end_sample) == (12, 13)
    intervals = [item for item in page.items if item.source_row is None]
    assert [(item.kind, item.start_s, item.end_s) for item in intervals] == [
        ("missing", 3.0, 3.5), ("bad", 4.0, 4.25), ("missing", 6.0, 6.2),
    ]
    for trace, sign in ((page.hbo, 1), (page.hbr, -1)):
        assert {point.sample for point in trace}.isdisjoint(range(30, 35))
        resumed = next(point for point in trace if point.sample == 35)
        assert not resumed.connected and resumed.value == pytest.approx(sign * 35)


def test_long_timeline_paginates_exact_boundaries_and_preserves_extrema(tmp_path):
    n, sfreq = 100_000, 100.0
    capture = PreviewTimelineCapture()
    audit = [BidsEventAudit(i + 2, "condition", i + 0.12, 0.03, i * 100 + 12, 3) for i in range(300)]
    capture.observe("build_design_matrix", None, {"_bids_event_audit": audit}, {"sfreq": sfreq, "n_samples": n})
    capture.channel = "S1_D1"
    signal = np.zeros((2, n))
    signal[0, 753] = 12
    signal[1, 763] = -16
    signal[:, 800:1400] = np.nan
    capture.signal = signal
    artifact = _publish(capture, tmp_path)
    page = read_preview_timeline(artifact, 0, None, 0)
    assert (len(page.items), page.next_offset, page.previous_offset) == (100, 100, None)
    assert len(page.hbo) <= 2000 and len(page.hbr) <= 2000
    assert len(page.model_dump_json().encode("utf-8")) <= 512 * 1024
    assert any(point.value == 12 and point.sample == 753 for point in page.hbo)
    assert any(point.value == -16 and point.sample == 763 for point in page.hbr)
    assert not next(point for point in page.hbo if point.sample >= 1400).connected
    other = read_preview_timeline(artifact, 0, None, page.next_offset)
    assert (other.previous_offset, other.items[0].onset_s) == (0, 100.12)
    zoom = read_preview_timeline(artifact, 100.135, 101.125, 0)
    assert [(item.start_s, item.end_s) for item in zoom.items] == [(100.12, 100.15), (101.12, 101.15)]
    assert (zoom.hbo[0].sample, zoom.hbo[-1].sample) == (10012, 10113)
