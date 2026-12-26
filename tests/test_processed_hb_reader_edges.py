"""Numerical and structural contracts shared by processed Hb ingestion routes."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters.processed_hb_split import save_split_processed_hb, split_processed_hb
from fnirs_flow.adapters.vendor_processed_hb import ProcessedHbParseError, parse_vendor_processed_hb
from fnirs_flow.processed_hb.io import read_vendor_processed_hb

LABELS = "\t\t\t\tch-1\tch-1\tch-1\n"
COLUMNS = "Time(sec)\tTask\tMark\tCount\toxyHb\tdeoxyHb\ttotalHb\n"
BODY = "0\tA\t0\t0\t1\t2\t3\n1\tB\t1\t1\t2\t3\t5\n2\tB\t0\t2\t3\t4\t7\n"


@pytest.mark.parametrize(
    "hbo,hbr,hbt,error",
    [
        (1e16, 1, 1e16, 1),
        (1e-250, 1e-250, 3e-250, 1e-250),
        (1e250, 1e250, 3e250, 1e250),
        (1e308, 1e308, 1e308, 1e308),
        (1.7976931348623157e308, 2.0**970, 1.7976931348623157e308, 2.0**970),
        (-(2.0**972), -1.7976931348623157e308, -1.7976931348623157e308, 2.0**972),
        (2, 3, 5, 0),
    ],
)
def test_two_readers_preserve_total_discrepancy(tmp_path, hbo, hbr, hbt, error):
    path = tmp_path / "record.txt"
    path.write_text(LABELS + COLUMNS + "".join(f"{i}\tA\t0\t0\t{hbo}\t{hbr}\t{hbt}\n" for i in range(3)))
    recording, _ = parse_vendor_processed_hb(path)
    other = read_vendor_processed_hb(path)
    prov = recording.provenance
    for observed in (prov.hbt_mae, prov.hbt_rmse, prov.hbt_max_abs_error, other.provenance["total_hb_error_max"]):
        assert observed == pytest.approx(error, abs=0, rel=1e-14)


def test_halfway_discrepancy_rounded_only_once(tmp_path):
    # Exact magnitude is 1 + 2**-53 + 2**-200, just above the halfway point.
    path = tmp_path / "halfway.txt"
    samples = "".join(f"{i}\tA\t0\t0\t1\t{2.0**-53}\t{-(2.0**-200)}\n" for i in range(3))
    path.write_text(LABELS + COLUMNS + samples)
    recording, _ = parse_vendor_processed_hb(path)
    assert recording.provenance.hbt_max_abs_error == np.nextafter(1.0, 2.0)


@pytest.mark.parametrize(
    "data",
    [
        LABELS + COLUMNS.replace("deoxyHb", "oxyHb") + BODY,
        LABELS + COLUMNS.replace("Mark", "Task") + BODY,
        LABELS + COLUMNS.replace("Mark", "Time(sec)") + BODY,
        LABELS + COLUMNS.replace("oxyHb\t", "ch1 oxyHb\t") + BODY,
        LABELS + COLUMNS + BODY.splitlines()[0],
        LABELS + COLUMNS + BODY.replace("\t1\t2\t3", "\tbad\t2\t3"),
        LABELS + COLUMNS + BODY.replace("1\tB", "inf\tB"),
        LABELS + COLUMNS + BODY.replace("1\t2\t3", "1e308\t1e308\t-1e308"),
        LABELS + COLUMNS,
        "Time(sec)\tOther\n0\t2\n1\t3\n",
        "Time(sec)\tCH1 oxyHb\tCH1 oxyHb\n",
        "\ufffd\n" + LABELS + COLUMNS + BODY,
        *[
            "[Info]\n" + decl + "\n" + LABELS + COLUMNS + BODY
            for decl in (
                "Points=3.5",
                "Channels=1.5",
                "Channels=inf",
                "Channels=2",
                "Points=unknown",
                "R1,R2\n1,1e400",
                "R1,R2\n1,1.e+",
            )
        ],
    ],
)
def test_ambiguous_or_unrepresentable_vendor_input(tmp_path, data):
    file = tmp_path / "test.txt"
    file.write_text(data)
    with pytest.raises(ProcessedHbParseError):
        parse_vendor_processed_hb(file)


def test_decode_fallback_condition_and_supplied_counts(tmp_path):
    path = tmp_path / "sample.txt"
    path.write_bytes(
        ("[Info]\nPoints\t3\nChannels=1\nName=\u6e2c\u5b9a\nR1,R2\n1,2\n" + LABELS + COLUMNS + BODY).encode("cp932")
    )
    rec, _ = parse_vendor_processed_hb(path)
    assert rec.provenance.encoding == "cp932"
    assert rec.header.sections["Parsed Condition Metadata"]["Applied Voltage"] == "1.0,2.0"
    with pytest.raises(ProcessedHbParseError, match="decode"):
        parse_vendor_processed_hb(path, encoding="ascii")


@pytest.mark.parametrize(
    "data",
    [
        LABELS + COLUMNS + BODY.replace("1\t2\t3", "NaN\t2\t3"),
        LABELS + COLUMNS + BODY.replace("1\t2\t3", "x\t2\t3"),
        LABELS + COLUMNS + BODY.replace("1\t2\t3", "1\t2"),
        LABELS + COLUMNS.replace("oxyHb", "totalHb") + BODY,
        LABELS + COLUMNS + BODY.replace("2\tB", "4\tB"),
        LABELS + COLUMNS + "0\tA\t0\t0\t1\t2\t3",
        LABELS + COLUMNS + "".join(f"{t}\tA\t0\t0\t0\t2\t2\n" for t in range(3)),
        LABELS.replace("ch-1", "ch-2", 1) + COLUMNS + BODY,
        LABELS.replace("ch-1", "", 1) + COLUMNS + BODY,
        COLUMNS.replace("\ttotalHb", "") + BODY,
        BODY,
    ],
)
def test_strict_reader_does_not_guess_bad_triples(tmp_path, data):
    path = tmp_path / "sample.txt"
    path.write_text(data)
    with pytest.raises(ValueError):
        read_vendor_processed_hb(path)


def test_legacy_sampling_and_provenance(tmp_path):
    file = tmp_path / "re.txt"
    with pytest.raises(FileNotFoundError):
        read_vendor_processed_hb(file)
    file.write_text(
        "Total Points\t6\nTime Range 3 9\n"
        + COLUMNS
        + "\n"
        + BODY.replace("2\tB", "4\tB").replace("3\t4\t7", "3\t4\t0")
    )
    for changes in [
        dict(total_hb_atol=-1),
        dict(sampling_jitter_fraction_limit=np.nan),
        dict(expected_channels=2),
        dict(expected_sha256="0" * 64),
    ]:
        with pytest.raises(ValueError):
            read_vendor_processed_hb(file, **changes, fail_on_irregular_sampling=False)
    rec = read_vendor_processed_hb(file, fail_on_irregular_sampling=False)
    assert rec.provenance["warning_count"] == 5
    assert rec.provenance["channel_header_status"] == "reconstructed"
    assert split_processed_hb(rec).source_path == str(file.resolve())


@pytest.fixture
def legacy():
    a = np.arange(10.0).reshape(5, 2)
    return SimpleNamespace(
        time_s=np.arange(5) * 0.1,
        hbo=a,
        hbr=-a,
        hbt=a * 0,
        channel_names=["a", "b"],
        task=None,
        mark=None,
        count=None,
        path="original",
        provenance={"run": 2},
    )


def test_chained_splits_preserve_original_mapping_and_endpoints(legacy, tmp_path):
    first = split_processed_hb(legacy, channels=[np.int64(2), "a", "A"])
    second = split_processed_hb(first, channels=["b"], time_window_s=(0.1, 0.3))
    np.testing.assert_array_equal(second.hbo[:, 0], [3, 5, 7])
    assert second.channel_indices == (2,) and second.task == ("",) * 3
    assert second.source_path == "original" and second.source_provenance == {"run": 2}
    assert save_split_processed_hb(second, tmp_path / "test.txt").read_text().splitlines()[0].startswith("Time(sec)\t")
    with pytest.raises(ValueError):
        save_split_processed_hb(second, tmp_path / "x.bad")
    with pytest.raises(TypeError):
        split_processed_hb(object())


@pytest.mark.parametrize(
    "changes",
    [
        dict(channels=[True]),
        dict(channels=[0]),
        dict(channels=["missing"]),
        dict(channels=[]),
        dict(time_window_s=(0, np.inf)),
        dict(time_window_s=(0.5, 0.6)),
        dict(time_window_s=(0.3, 0.2)),
        dict(time_window_s=(0,)),
    ],
)
def test_reject_bad_selections(legacy, changes):
    with pytest.raises(ValueError):
        split_processed_hb(legacy, **changes)


@pytest.mark.parametrize(
    "field,value",
    [
        ("time_s", [1, 2, 3, 3, 4]),
        ("channel_names", ["A", "a"]),
        ("task", ["a"]),
        ("hbo", np.ones(5)),
        ("hbt", np.full((5, 2), np.nan)),
    ],
)
def test_reject_ambiguous_axes(legacy, field, value):
    setattr(legacy, field, value)
    with pytest.raises(ValueError):
        split_processed_hb(legacy)


def test_structural_provenance_and_missing_total(tmp_path):
    path = tmp_path / "r.txt"
    path.write_text(LABELS + COLUMNS + BODY)
    rec, _ = parse_vendor_processed_hb(path)
    split = split_processed_hb(replace(rec, hbt_validation=None, provenance={"local_path": "source"}))
    assert split.source_path == "source"
    np.testing.assert_array_equal(split.hbt[:, 0], [3, 5, 7])


@pytest.mark.parametrize("value", ["1e-999", "-1e-999", "1_0"])
@pytest.mark.parametrize("reader", [parse_vendor_processed_hb, read_vendor_processed_hb])
def test_both_readers_reject_a_changed_measurement(tmp_path, value, reader):
    path = tmp_path / "record.txt"
    path.write_text(LABELS + COLUMNS + BODY.replace("\t1\t2\t3", f"\t{value}\t2\t3", 1))
    with pytest.raises(ValueError):
        reader(path)


@pytest.mark.parametrize("line", [
    "Channels=1.0000000000000001", "Points=3.0000000000000001", "Points=1e-999",
    "Channels=2\nChannels=1", "Channels=2\nChannel count=1", "Points=4\nNumber of points=3",
    "End Time(sec)=1\nLast Time(sec)=2",
])
def test_headers_do_not_override_or_round_counts(tmp_path, line):
    path = tmp_path / "record.txt"
    path.write_text("[Info]\n" + line + "\n" + LABELS + COLUMNS + BODY)
    with pytest.raises(ProcessedHbParseError):
        parse_vendor_processed_hb(path)


@pytest.mark.parametrize("line", [
    "Total Points\t3.5", "Total Points\t4\nTotal Points\t3",
    "Time Range 0 1e-999", "Time Range 0 1\nTime Range 0 2",
])
def test_streaming_metadata_keeps_complete_tokens(tmp_path, line):
    path = tmp_path / "record.txt"
    path.write_text(line + "\n" + LABELS + COLUMNS + BODY)
    with pytest.raises(ValueError):
        read_vendor_processed_hb(path)


def test_duration_independent_of_clock_origin(tmp_path):
    path = tmp_path / "record.txt"
    shifted = "".join(f"{10+i}\tA\t0\t0\t1\t2\t3\n" for i in range(3))
    path.write_text("[Info]\nDuration(sec)=2\nEnd Time=12\nPoints=3e0\nChannels=1.0\n" + LABELS + COLUMNS + shifted)
    assert "HEADER_END_TIME_MISMATCH" not in parse_vendor_processed_hb(path)[1].warnings
    path.write_text("[Info]\nDuration(sec)=2\n" + LABELS + COLUMNS + shifted)
    assert "HEADER_END_TIME_MISMATCH" not in parse_vendor_processed_hb(path)[1].warnings
