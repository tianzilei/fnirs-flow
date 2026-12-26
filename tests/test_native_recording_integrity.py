"""Byte-level checks against local acquisition files, never writing into the inputs."""

from __future__ import annotations

import os
import struct
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from fnirs_flow.acquisition import signals
from fnirs_flow.acquisition._omm import ext_parser, omm_full_header, raw_omm
from fnirs_flow.acquisition._omm.pat_csv import EVENT_COLUMNS
from fnirs_flow.acquisition._omm.read_inf import detect_inf_format, encode_inf, inf_summary, read_inf
from tests.data_paths import DATA_ROOT


def _files(directory, suffix):
    paths = sorted(
        p for p in directory.rglob("*") if p.suffix.lower() == suffix and not p.name.startswith("._") and p.is_file()
    )
    if not paths:
        msg = f"No {suffix} recordings under {directory.name}"
        if os.getenv("FNIRS_REQUIRE_REAL_DATA") == "1":
            pytest.fail(msg)
        pytest.skip(msg)
    return paths


@pytest.mark.real_data
@pytest.mark.parametrize("folder", ["Sample", "References"])
def test_inf_binary_round_trip(folder, request):
    counts = {}
    for index, path in enumerate(_files(DATA_ROOT / folder, ".inf")):
        kind = detect_inf_format(path)
        version = "ini" if kind["file_kind"] == "text_ini" else str(kind["binary_condition_version"])
        counts[version] = counts.get(version, 0) + 1
        if version == "ini":
            continue
        doc = read_inf(path)
        assert encode_inf(doc) == path.read_bytes(), (folder, index, version)
        summary = inf_summary(doc)
        assert summary["coverage"]["unclassified_bytes"] == 0
        assert summary["channel_count"] == len(summary["channel_pairs"])
    for version, count in counts.items():
        request.node.user_properties.append((f"inf_{version}", count))


@pytest.fixture(scope="module")
def ext_reference():
    for path in _files(DATA_ROOT / "References", ".ext"):
        doc = ext_parser.read_ext(path)
        if doc["event_count"]:
            return path, doc
    pytest.fail("Expected an EXT recording with protocol events")


@pytest.fixture(scope="module")
def omm_reference():
    path = _files(DATA_ROOT / "References", ".omm")[0]
    sample = raw_omm.read_raw_omm(path)
    header = omm_full_header.read_full_header(path)
    original = omm_full_header.encode_header(header)
    assert original == sample.source_bytes[: sample.data_start]
    assert len(sample.records) >= 20
    return sample.records[:20], header, original


@pytest.fixture
def recording(omm_reference, tmp_path):
    rows, _, original = omm_reference
    source = tmp_path / "test.omm"
    source.write_bytes(original + rows.tobytes())
    return source


@pytest.mark.real_data
@pytest.mark.parametrize("fault", ["event count", "version 11", "area sizes", "exceed their carrier"])
def test_invalid_extents_and_versions(fault, ext_reference, tmp_path):
    _, doc = ext_reference
    doc = deepcopy(doc)
    sizes = doc["segments"][1]["value"]
    if fault == "version 11":
        doc["segments"][0]["value"]["Index"]["Version"] = 10.0
    if fault in ("area sizes", "exceed their carrier"):
        sizes["Measurement Param. Area Size"] += 1
    if fault == "exceed their carrier":
        sizes["Total Header Size"] += 1
    data = ext_parser.encode_ext(doc)
    if fault == "event count":
        data = data[:-1]
    if fault == "exceed their carrier":
        data = data[: doc["header_bytes"]]
    path = tmp_path / "side.ext"
    path.write_bytes(data)
    with pytest.raises(ValueError, match="(?i)" + fault):
        ext_parser.read_ext(path)


@pytest.mark.real_data
@pytest.mark.parametrize("mode", ["none", "flags"])
def test_omm_samples_match_stored_adc_and_times(mode, recording, omm_reference):
    rows, _, _ = omm_reference
    actual = signals.read_omm(recording, sidecar_policy="none", event_time_source=mode)
    np.testing.assert_array_equal(actual.data, rows["adc"][:, :, 1:])
    np.testing.assert_array_equal(actual.time, rows["time"])
    if mode == "none":
        assert actual.metadata["events"] == []


@pytest.mark.real_data
def test_explicit_inf_must_match_recording(recording, omm_reference, tmp_path):
    _, header, original = omm_reference
    inf = tmp_path / "side.inf"
    inf.write_bytes(original)
    ref = signals.read_omm(recording, sidecar_policy="explicit", inf_path=inf)
    assert "inf" in ref.metadata["sidecars"]
    with pytest.raises(ValueError, match="SIDECAR_POLICY"):
        signals.read_omm(recording, sidecar_policy="none", inf_path=inf)
    hdr = deepcopy(header)
    hdr["segments"][0]["value"]["Measure Condition"]["Hb Expression"] += 1
    inf.write_bytes(omm_full_header.encode_header(hdr))
    with pytest.raises(ValueError, match="INF_CONFIGURATION_MISMATCH"):
        signals.read_omm(recording, sidecar_policy="explicit", inf_path=inf)


@pytest.mark.real_data
def test_invalid_record_stream(recording, omm_reference):
    rows, _, original = omm_reference
    offset = raw_omm.read_raw_omm(recording).base_header_end
    recording.write_bytes(original[:offset])
    with pytest.raises(ValueError, match="No complete record"):
        raw_omm.read_raw_omm(recording)
    recording.write_bytes(original + struct.pack(">d", 1.0) + rows.tobytes()[8:])
    with pytest.raises(ValueError, match="complete acquisition stream"):
        raw_omm.read_raw_omm(recording)


@pytest.mark.real_data
def test_invalid_channel_layout_and_header(recording, omm_reference):
    rows, header, original = omm_reference
    hdr = deepcopy(header)
    index = hdr["segments"][0]["value"]
    index["File Information"]["Version"] = 10.0
    recording.write_bytes(omm_full_header.encode_header(hdr))
    with pytest.raises(ValueError, match="(?i)unsupported OMM"):
        omm_full_header.read_full_header(recording)
    with pytest.raises(ValueError, match="format 11"):
        raw_omm.read_raw_omm(recording)
    index["File Information"]["Version"] = 11.0
    order = index["Channel Order Table"]["Logical Channel"]["values"]
    order[:2] = reversed(order[:2])
    recording.write_bytes(omm_full_header.encode_header(hdr) + rows.tobytes())
    with pytest.raises(ValueError, match="(?i)nonsequential"):
        raw_omm.read_raw_omm(recording)
    order[:2] = reversed(order[:2])
    for row in index["Measure Condition"]["Logical Channel"]["values"]:
        row["Transmit"] = 0
    recording.write_bytes(omm_full_header.encode_header(hdr))
    with pytest.raises(ValueError, match="(?i)channel count"):
        raw_omm.read_raw_omm(recording)
    padding = next(r for r in hdr["segments"] if r["name"] == "space_padding" and r["bytes"] > 0)
    pos = padding["offset"]
    recording.write_bytes(original[:pos] + b"!" + original[pos + 1 :])
    with pytest.raises(ValueError, match="(?i)nonspace"):
        omm_full_header.read_full_header(recording)


@pytest.mark.real_data
@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("offset", "contiguous"),
        ("bytes", "serialized length"),
        ("header_bytes", "header extent"),
    ],
)
def test_header_cannot_change_extent(omm_reference, field, reason):
    hdr = deepcopy(omm_reference[1])
    part = hdr if field == "header_bytes" else hdr["segments"][0]
    part[field] += 1
    with pytest.raises(ValueError, match="(?i)" + reason):
        omm_full_header.encode_header(hdr)


@pytest.fixture
def codec():
    return omm_full_header.Codec(
        {
            "types": {
                "1": {"kind": "String"},
                "2": {"kind": "Array", "rank": 1, "children": [3]},
                "3": {"kind": "NumUInt8"},
                "4": {"kind": "unknown"},
            }
        }
    )


@pytest.mark.parametrize(
    ("method", "data", "kind", "error"),
    [
        ("decode", struct.pack(">I", 2), 1, "Invalid string"),
        ("decode", struct.pack(">I", 20_000_001), 2, "array count"),
        ("decode", struct.pack(">I", 1001), 2, "truncated byte"),
        ("decode", b"", 4, "unsupported native"),
        ("encode", {}, 4, "unsupported native"),
        ("encode", {"shape": [1, 1]}, 2, "array rank"),
        ("encode", {"shape": [1001], "binary_base64": "AA=="}, 2, "binary extent"),
        ("encode", {"shape": [2], "values": [1]}, 2, "array extent"),
    ],
)
def test_invalid_binary_fields(codec, method, data, kind, error):
    with pytest.raises(ValueError, match="(?i)" + error):
        getattr(codec, method)(data, kind)


def test_updated_text_beats_stale_hex(codec):
    assert codec.encode({"text": "A", "raw_hex": "42"}, 1) == b"\0\0\0\1A"


@pytest.mark.real_data
def test_disagreeing_event_sources_are_rejected(recording, ext_reference, tmp_path):
    path, ext = ext_reference
    csv = tmp_path / "side.csv"
    csv.write_text(",".join(EVENT_COLUMNS) + "\n" + "00:00:00.00,999,0,1,0\n" * ext["event_count"])
    with pytest.raises(ValueError, match="EVENT_SIDECAR_MISMATCH"):
        signals.read_omm(recording, sidecar_policy="explicit", ext_path=path, csv_path=csv)


@pytest.mark.real_data
def test_case_insensitive_collision_is_ambiguous(recording, tmp_path):
    duplicate = tmp_path / "TEST.EXT"
    duplicate.touch()
    # Simulate a directory copied from a case-sensitive volume.
    with (
        patch.object(Path, "iterdir", lambda p: iter([duplicate, tmp_path / "test.ext"])),
        pytest.raises(ValueError, match="SIDECAR_AMBIGUOUS"),
    ):
        signals.read_omm(recording)


@pytest.mark.real_data
def test_wavelength_order_is_part_of_the_profile(recording):
    signal = signals.dark_correct(signals.read_omm(recording, sidecar_policy="none"))
    with pytest.raises(ValueError, match="NATIVE_PROFILE_CHANNELS"):
        signals.native_hb(replace(signal, wavelengths=signal.wavelengths[::-1]))


@pytest.mark.real_data
@pytest.mark.parametrize(("field", "value"), [("onset", float("inf")), ("duration", -1.0)])
def test_invalid_ext_timing_cannot_enter_signal(recording, ext_reference, tmp_path, field, value):
    doc = deepcopy(ext_reference[1])
    event = next(row["value"] for row in doc["segments"] if row["name"] == "event")
    if field == "onset":
        event["Event Time"] = value
    else:
        event["Exp. time"]["Task"] = value
    path = tmp_path / "invalid.ext"
    path.write_bytes(ext_parser.encode_ext(doc))
    with pytest.raises(ValueError, match="EVENT_TIMING"):
        signals.read_omm(recording, sidecar_policy="explicit", ext_path=path)
