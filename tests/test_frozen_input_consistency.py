"""Make inclusion decisions and record binding independent of CSV spellings and cwd."""

import hashlib
from dataclasses import asdict

import numpy as np
import pytest

from fnirs_flow.data.bids_events import parse_bids_events_tsv
from fnirs_flow.data.frozen_events import ingest_frozen_events
from fnirs_flow.data.frozen_manifest import discover_frozen_processed_hb
from fnirs_flow.data.tabular import read_delimited_rows
from fnirs_flow.processed_hb.contracts import (
    audit_events,
    load_frozen_contrasts,
    load_frozen_events,
    load_frozen_records,
    parse_window_weights,
)

HEADER = "fnirs_record_id\tonset\tduration\ttrial_type\twindow_id\tevent_eligible\tinclude\tsync_uncertainty_s\n"


def table(tmp_path, lines):
    file = tmp_path / "events.tsv"
    file.write_text(HEADER + lines)
    return file


@pytest.mark.parametrize("flag", ["1.0", "1.00", "1e0", " 1 ", "YES", "true", "y"])
def test_same_trials_in_bids_frozen_and_audit(tmp_path, flag):
    file = table(tmp_path, f" r \t0.07\t0.1\tleft\t1\t{flag}\t{flag}\t0.02\nr\t0.2\t1\tright\t2\t0.0\t0.0\t0\n")
    events, ids = parse_bids_events_tsv(str(file), 100.0, strict=True)
    np.testing.assert_array_equal(events, [[7, 10, ids["left"]]])
    result = ingest_frozen_events(file, "r", coverage=(0, 2))
    assert [e.event_eligible for e in result.events] == [True, False]
    grouped = load_frozen_events(file)
    audit, accepted = audit_events(grouped["r"], first_time_s=0, last_time_s=2)
    assert len(audit) == 2 and [r["window_id"] for r in accepted] == ["1"]
    assert asdict(result.events[0])["sync_uncertainty_s"] == 0.02


@pytest.mark.parametrize("flag", ["NaN", "1.01", "2", "Inf", "-1", "1.00000000000000000001"])
def test_invalid_numeric_flags_are_not_silent_exclusions(tmp_path, flag):
    file = table(tmp_path, f"r\t0\t1\tx\t1\t{flag}\t{flag}\t0\n")
    with pytest.raises(ValueError, match="zero or one"):
        ingest_frozen_events(file, "r")
    with pytest.raises(ValueError, match="zero or one"):
        parse_bids_events_tsv(str(file), 1)


@pytest.mark.parametrize("row", ["r\t0", "r\t0\t1\tx\t1\t1\t1\t0\textra"])
def test_ragged_tsv(tmp_path, row):
    file = table(tmp_path, row + "\n")
    for func in [lambda: read_delimited_rows(file, delimiter="\t"), lambda: parse_bids_events_tsv(str(file), 1)]:
        with pytest.raises(ValueError):
            func()


def test_duplicate_fields(tmp_path):
    file = tmp_path / "a.tsv"
    file.write_text("onset\tduration\ttrial_type\tonset\n0\t1\tx\t9\n")
    with pytest.raises(ValueError, match="duplicate"):
        parse_bids_events_tsv(str(file), 1)
    with pytest.raises(ValueError, match="duplicate"):
        load_frozen_events(file)


@pytest.mark.parametrize("begin,end,tol", [(2, 1, 0), (0, np.nan, 0), (-np.inf, 1, 0), (0, 1, -1), (0, 1, np.nan)])
def test_event_coverage_must_be_ordered_and_finite(tmp_path, begin, end, tol):
    file = table(tmp_path, "r\t0\t1\tx\t1\t1\t1\t0\n")
    with pytest.raises(ValueError):
        ingest_frozen_events(file, "r", coverage=(begin, end), coverage_tolerance_s=tol)
    with pytest.raises(ValueError):
        audit_events([], first_time_s=begin, last_time_s=end, tolerance_s=tol)


def test_event_reasons_and_duplicate_windows(tmp_path):
    rows = [
        dict(onset=str(t), duration=str(d), event_eligible="1", trial_type="x", duplicate_of_window=ref)
        for t, d, ref in [(-1, 1, ""), (1, -1, ""), (1, 2, ""), (0, 1, "old")]
    ]
    audit, selected = audit_events(rows, first_time_s=0, last_time_s=2)
    assert not selected
    assert [r["ingestion_reasons"] for r in audit] == [
        "onset_before_signal",
        "negative_duration",
        "event_exceeds_signal",
        "duplicate_window",
    ]
    line = "r\t0\t1\tx\t1\t1\t1\t0\n"
    for invalid in [line * 2, "\t0\t1\tx\t1\t1\t1\t0\n"]:
        with pytest.raises(ValueError):
            load_frozen_events(table(tmp_path, invalid))
    for invalid in [line.replace("\t0\n", "\t-1\n"), line.replace("\t0\t1\t", "\t1e308\t1e308\t")]:
        with pytest.raises(ValueError):
            ingest_frozen_events(table(tmp_path, invalid), "r")


def manifests(tmp_path, name="a.txt", sha="a" * 64, stage="vendor_processed_hb_composite"):
    p = tmp_path / "provenance.csv"
    q = tmp_path / "population.csv"
    p.write_text(f"fnirs_record_id,fnirs_signal_path,sha256,export_stage\nr,{name},{sha},{stage}\n")
    q.write_text(
        "fnirs_record_id,paired_record_id,analysis_included,event_primary_eligible,lag_primary_eligible\n"
        "r,p,1.0,1.00,0.0\n"
    )
    return p, q


def test_binding_is_independent_of_working_directory(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    intended = root / "a.txt"
    intended.write_bytes(b"original")
    (tmp_path / "a.txt").write_bytes(b"wrong")
    monkeypatch.chdir(tmp_path)
    sha = hashlib.sha256(intended.read_bytes()).hexdigest()
    p, q = manifests(tmp_path, sha=sha)
    (run,) = discover_frozen_processed_hb(p, q, runtime_root=root).runs
    assert run.analysis_included and run.event_primary_eligible and not run.lag_primary_eligible
    assert run.runtime_signal_path == str(intended)
    (old,) = load_frozen_records(p, q)
    assert old.event_primary_eligible and not old.lag_primary_eligible
    intended.unlink()
    (missing,) = discover_frozen_processed_hb(p, q, runtime_root=root).runs
    assert missing.runtime_signal_path == "" and missing.input_sha256 == sha


def test_conflicting_digests(tmp_path):
    p, q = manifests(tmp_path)
    q.write_text("fnirs_record_id,paired_record_id,fnirs_signal_sha256\nr,p," + "b" * 64 + "\n")
    for load in [load_frozen_records, discover_frozen_processed_hb]:
        with pytest.raises(ValueError, match="(?i)conflicting"):
            load(p, q)


@pytest.mark.parametrize("kwargs", [dict(name=""), dict(sha=""), dict(sha="z" * 64), dict(stage="raw")])
def test_invalid_frozen_signal_reference(tmp_path, kwargs):
    with pytest.raises(ValueError):
        load_frozen_records(*manifests(tmp_path, **kwargs))


def test_left_join_and_duplicate_identity(tmp_path):
    p, q = manifests(tmp_path)
    p.write_text(p.read_text() + ",,,\n")
    q.write_text(q.read_text() + ",p0,0,0,0\nother,p2,1,1,1\n")
    assert len(load_frozen_records(p, q)) == 1
    q.write_text(q.read_text() + "new,p,1,1,1\n")
    with pytest.raises(ValueError, match="one-to-one"):
        load_frozen_records(p, q)
    q.write_text(q.read_text().splitlines()[0] + "\n")
    with pytest.raises(ValueError, match="no rows"):
        load_frozen_records(p, q)
    p, q = manifests(tmp_path)
    p.write_text(p.read_text() + p.read_text().splitlines()[1] + "\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_frozen_records(p, q)


def test_contrasts_are_distinct_and_finite(tmp_path):
    assert load_frozen_contrasts(None) == []
    f = tmp_path / "c.csv"
    f.write_text("name,weight\na,1\n")
    assert load_frozen_contrasts(f)[0]["weight"] == "1"
    assert parse_window_weights(" ") == ("empty", {})
    assert parse_window_weights("a=b") == ("global_equation", {})
    assert parse_window_weights("a:1;b:-1") == ("linear", {"a": 1, "b": -1})
    for invalid in ["a", "a:1; a:1", "a:0", "a:nan"]:
        with pytest.raises(ValueError):
            parse_window_weights(invalid)
