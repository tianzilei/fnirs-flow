"""Vendor record alignment, integer ranges and event clocks."""

import struct
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.acquisition._omm import omm_to_nirs_spm as vendor
from fnirs_flow.acquisition._omm import pat_csv, raw_omm
from fnirs_flow.acquisition._omm.read_inf import UnsupportedINF, detect_inf_format, encode_inf, read_inf
from fnirs_flow.acquisition.signals import dark_correct, select, validity
from tests.test_acquisition_atoms import signal  # noqa: F401


def test_integer_and_fractional_dark_offsets(signal):  # noqa: F811
    with pytest.raises(ValueError, match="DARK_MISSING"):
        dark_correct(replace(signal, dark=None))
    dark = np.full_like(signal.dark, .75, dtype=float)
    np.testing.assert_array_equal(dark_correct(replace(signal, dark=dark)).data, signal.data - .75)
    for width in [32, 64]:
        dtype = np.dtype(f"int{width}")
        adc = np.full_like(signal.data, np.iinfo(dtype).min, dtype=dtype)
        if width == 32:
            assert dark_correct(replace(signal, data=adc)).data[0, 0, 0] == -(2**31) - 10
        else:
            with pytest.raises(ValueError, match="DARK_RANGE"):
                dark_correct(replace(signal, data=adc))
    for changes in [dict(data=signal.data[:1]), dict(time=signal.time[:, None]), dict(wavelengths=[780]*3),
                    dict(channels=signal.channels[:1]*2), dict(dark=signal.dark[:1]), dict(flags=np.array([0]))]:
        with pytest.raises(ValueError):
            replace(signal, **changes)
    report = validity(signal)
    for mask in [[True], ["False", "True"], [0, 1]]:
        with pytest.raises(ValueError, match="MASK"):
            select(signal, report={**report, "keep_pairs": mask})
    with pytest.raises(ValueError, match="EMPTY"):
        select(signal, exclude_channels=[1, 2])


@pytest.fixture
def frames():
    data = np.zeros(4, dtype=raw_omm.record_dtype(2))
    data["nch"] = 2
    data["time"] = np.arange(4) * .051
    data["flag"] = [10, 0, 320, 0]
    data["adc"][:, :, 1:] = 32767
    data["adc"][:, :, 0] = -32768
    return data


def test_byte_round_trip_and_no_implicit_frame_broadcast(signal, frames):  # noqa: F811
    rec = raw_omm.RawRecording(Path("fixture"), b"", signal.header, 0, 0, frames,
                               signal.header["Measure Condition"]["Logical Channel"]["values"], signal.wavelengths)
    arrays = raw_omm.raw_arrays(rec)
    assert raw_omm.reconstruct_record_bytes(arrays) == frames.tobytes()
    assert (arrays["intensity_dark_corrected_i32"] == 65535).all()
    for change in [
        {"adc_raw_i16": np.ones((4, 2, 3), dtype=int)}, {"adc_raw_i16": np.full((4, 2, 4), 32768)},
        {"record_flags_u16": [0]}, {"mark_count_i16": [0.] * 4}, {"error_i16": [0, 0, 0, 32768]},
        {"time_seconds": [0., 1., 1., 2.]}, {"record_nch_u32": [2, 1, 2, 2]},
    ]:
        with pytest.raises(ValueError):
            raw_omm.reconstruct_record_bytes({**arrays, **change})


def test_supported_record_profile_and_correction_tables(frames):
    original = frames.tobytes()
    decoded, offset = vendor._read_records(b"pad" + original, 0, 2)
    assert offset == 3 and decoded.tobytes() == original
    for field, value in [("flag", 1), ("flag", 10), ("mark_count", 1), ("error", 1),
                         ("nch", 0), ("time", np.nan), ("time", .052)]:
        corrupt = frames.copy()
        corrupt[field][1] = value
        with pytest.raises(vendor.UnsupportedOMM):
            vendor._read_records(corrupt.tobytes(), 0, 2)
    table = struct.pack(">IIddd", 3, 1, 780, 805, 830)
    waves, _ = vendor._nominal_wavelengths(table, 0, len(table), 1)
    np.testing.assert_array_equal(waves, [780, 805, 830])
    for blob, count in [(table, 0), (table[:12], 1), (table * 2, 1), (table[:-8]+struct.pack(">d", 829), 1)]:
        with pytest.raises(vendor.UnsupportedOMM):
            vendor._nominal_wavelengths(blob, 0, len(blob), count)


def test_incompatible_vendor_headers_and_reset_arrays(signal, frames):  # noqa: F811
    for key, change in [
        ("File Information", {"Version": 10.}),
        ("Measure Condition", {"Hb Expression": 1}),
        ("Measure Condition", {"Logical Channel": {"values": []}}),
        ("Channel Order Table", {"Logical Channel": {"values": [2, 1]}}),
    ]:
        with pytest.raises(vendor.UnsupportedOMM):
            vendor._header_profile({**signal.header, key: {**signal.header[key], **change}})
    for edit in ("coefficient", "distance", "gap"):
        header = deepcopy(signal.header)
        settings = header["Measure Condition"]
        channels = settings["Logical Channel"]["values"]
        if edit == "coefficient":
            settings["Expression 1"]["k1"] = 0
        elif edit == "distance":
            channels[0]["Distance Coefficient"] = 2
        else:
            channels.insert(0, {"Transmit": 0, "Recieve": 0})
        with pytest.raises(vendor.UnsupportedOMM):
            vendor._header_profile(header)
    for adc, coeff, mask in [(frames["adc"], np.eye(3), [1]), (frames["adc"], np.ones(3), None),
                             (frames["adc"], np.eye(3), [0, 0, np.nan, 0]), (np.zeros((2, 1)), np.eye(3), None)]:
        with pytest.raises(ValueError):
            vendor.intensity_to_hb(adc, coeff, mask)


HEADER = ",".join(pat_csv.EVENT_COLUMNS)
EVENT = "00:00:00.05,1,0,1,0"


def test_event_sample_alignment_distinguishes_marker_and_event_time(tmp_path):
    path = tmp_path / "events.csv"
    path.write_bytes(("\ufeffRecords,1\r\n\r\n" + HEADER + "\r\n" + EVENT).encode())
    document = pat_csv.parse_event_csv(path)
    assert document.to_dict()["roundtrip_equal"] and document.to_bytes() == path.read_bytes()
    assert document.to_dict(include_lines=False).get("lines") is None
    ext = tmp_path / "events.ext"
    ext.write_bytes(struct.pack(">dhddd", .051, 1, 0., 1., 0.))
    with pytest.raises(ValueError):
        pat_csv.compare_csv_to_ext(document, ext)
    assert pat_csv.compare_csv_to_ext(document, ext, event_offset=0)["all_equal_at_csv_precision"]
    match = pat_csv.relate_events_to_samples(document, [0, .051], [320, 0], ext_times=[.051])
    assert match["all_next_samples_equal_csv_at_centisecond"]
    row = match["events"][0]
    assert row["nearest_sample_index_0based"] == 1 and row["omm_flag_sample_index_0based"] == 0
    last = pat_csv.relate_events_to_samples(document, [0, .051], [0, 320])
    assert last["events"][0]["next_sample_index_0based"] is None
    for times, flags, ext_times in [([0, 1], [320], None), ([0, 1], [0, 0], None), ([0, 1], [320, 0], []),
                                   ([0, 0], [320, 0], None), ([0, np.nan], [320, 0], None),
                                   ([0, 1], [320, 0], [np.inf]), ([0, 1], [320.5, 0], None)]:
        with pytest.raises(ValueError):
            pat_csv.relate_events_to_samples(document, times, flags, ext_times=ext_times)


def test_sidecar_rejects_incomplete_or_nonfinite_events(tmp_path):
    path = tmp_path / "event.csv"
    for content in [EVENT, HEADER+"\n"+HEADER, HEADER+"\nx,y", "Records,2\n"+HEADER+"\n"+EVENT,
                    *[HEADER+"\n00:00:00,"+s for s in ("1.5,1,1,1", "1,1,-1,0", "nan,1,1,1",
                                                        "1,1,NaN,0", "1,inf,1,1", "1,x,1,1")]]:
        path.write_text(content)
        with pytest.raises(ValueError):
            pat_csv.parse_event_csv(path)
    for stamp in ["0:0", "0:60:00", "x:00:00", "0:0:NaN", "0.5:10:30"]:
        with pytest.raises(ValueError):
            pat_csv.hms_seconds(stamp)
    for encoding in ("utf-8-sig", "cp932"):
        # Same Japanese field value encoded in both vendor-supported character sets.
        path.write_text("[task]\r\ntask=\u8a66\u9a13\r\nunknown\ncustom=1", encoding=encoding)
        doc = pat_csv.parse_pat(path)
        assert doc.to_dict()["roundtrip_equal"]
        assert doc.parsed["unknown_nonempty_line_indices"] == [2]


def test_unverified_inf_files_are_not_decoded(tmp_path):
    path = tmp_path / "condition.inf"
    for blob, kind in [(b" [settings]\n", "text_ini"), (b"", "unknown"), (b"\xff"*20, "unknown"),
                       (struct.pack(">Id", 0, np.nan), "unknown")]:
        path.write_bytes(blob)
        assert detect_inf_format(path)["file_kind"] == kind
        with pytest.raises(UnsupportedINF):
            read_inf(path)
    for version in [5.01, 11.]:
        path.write_bytes(struct.pack(">Id", 0, version))
        with pytest.raises(UnsupportedINF, match="extent|lengths"):
            read_inf(path)
    for doc in [{"condition_version": 11.}, {"condition_version": 10.},
                {"condition_version": 11., "source_bytes": 11515545, "header_bytes": 11515545},
                *[dict(condition_version=5.01, segments=[dict(offset=i, name="space_padding", fill_byte=b, bytes=1)])
                  for i, b in [(0, 0), (1, 32), (0, 32)]]]:
        with pytest.raises(UnsupportedINF):
            encode_inf(doc)
