"""Lossless PAT and EXT-event CSV sidecar readers for the supplied fNIRS files.

Text fields are retained verbatim, including the vendor's spelling and leading
spaces. No demographic value or identifier is normalized. Functions perform no
network I/O and never read a reference TXT or Hb output.
"""

from __future__ import annotations

import csv
import hashlib
import math
import struct
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

PAT_FIELDS = {
    "patname": ("PatientName", "Recorded vendor field; original text retained"),
    "patid": ("PatientID", "Recorded vendor field; original text retained"),
    "accessid": ("AccessID", "Recorded vendor field; original text retained"),
    "birthday": ("Birthday", "Recorded vendor field; original text retained"),
    "age": ("Age", "Recorded vendor field; original text retained"),
    "sex": ("Sex", "Recorded vendor field; original text retained"),
    "opname": ("OperaterName", "Recorded vendor field; original text retained"),
    "department": ("Department", "Recorded vendor field; original text retained"),
    "docter": ("Physician", "Recorded vendor field; original text retained"),
    "rdocter": ("Diagnosis", "Recorded vendor field; original text retained"),
    "patcomment": ("PatientComment", "Recorded vendor field; original text retained"),
    "anatomy": ("Anatomy", "Recorded vendor field; original text retained"),
    "datadir": ("DataDir", "Recorded vendor field; original text retained"),
    "condpath": ("CondPath", "Recorded vendor field; original text retained"),
    "task": ("Task", "Recorded vendor field; original text retained"),
    "timepath": ("TimePath", "Recorded vendor field; original text retained"),
    "studycomment": ("StudyComment", "Recorded vendor field; original text retained"),
    "expmode": ("ExpMode", "Recorded vendor field; original text retained"),
    "gainchange": ("GainChange", "Recorded vendor field; original text retained"),
    "acqnex": ("AcqNex", "Recorded vendor field; original text retained"),
    "dspnex": ("DspNex", "Recorded vendor field; original text retained"),
    "loop": ("Loop", "Recorded vendor field; original text retained"),
    "bmppath": ("bmppath", "Recorded vendor field; original text retained"),
    "brain": ("brain", "Recorded vendor field; original text retained"),
    "x1": ("x1", "Recorded vendor field; original text retained"),
    "x2": ("x2", "Recorded vendor field; original text retained"),
    "y1": ("y1", "Recorded vendor field; original text retained"),
    "y2": ("y2", "Recorded vendor field; original text retained"),
    "x21": ("x21", "Recorded vendor field; original text retained"),
    "x22": ("x22", "Recorded vendor field; original text retained"),
    "y21": ("y21", "Recorded vendor field; original text retained"),
    "y22": ("y22", "Recorded vendor field; original text retained"),
    "zoom": ("zoom", "Recorded vendor field; original text retained"),
}
EVENT_COLUMNS = ["Start Time", "Protocol Type", "Pre.Rest", "Task", "Pos.Rest"]


@dataclass(frozen=True)
class TextLine:
    """One complete source range, excluding no bytes between adjacent lines."""

    index: int
    offset: int
    byte_length: int
    body: str
    newline: str

    def to_dict(self) -> dict[str, Any]:
        return vars(self).copy()


@dataclass
class SidecarDocument:
    kind: str
    encoding: str
    encoding_observation: str
    bom_hex: str
    lines: list[TextLine]
    parsed: dict[str, Any]
    sha256: str
    byte_length: int

    def to_bytes(self) -> bytes:
        """Reconstruct from parsed line bodies/newline tokens, not source bytes."""
        return bytes.fromhex(self.bom_hex) + "".join(line.body + line.newline for line in self.lines).encode(
            self.encoding
        )

    def to_dict(self, *, include_lines: bool = True) -> dict[str, Any]:
        rebuilt = self.to_bytes()
        result = {
            "kind": self.kind,
            "encoding": self.encoding,
            "encoding_observation": self.encoding_observation,
            "bom_hex": self.bom_hex,
            "source_sha256": self.sha256,
            "source_bytes": self.byte_length,
            "roundtrip_sha256": hashlib.sha256(rebuilt).hexdigest(),
            "roundtrip_equal": hashlib.sha256(rebuilt).hexdigest() == self.sha256,
            "covered_bytes": len(bytes.fromhex(self.bom_hex)) + sum(x.byte_length for x in self.lines),
            "parsed": self.parsed,
        }
        if include_lines:
            result["lines"] = [x.to_dict() for x in self.lines]
        return result


def _read_text(path: str | Path, *, encoding: str | None = None):
    blob = Path(path).read_bytes()
    bom = b""
    if blob.startswith(b"\xef\xbb\xbf"):
        bom, codec, note = (b"\xef\xbb\xbf", "utf-8", "UTF-8 BOM observed")
    elif all(x < 128 for x in blob):
        codec, note = ("ascii", "All bytes are ASCII; original locale encoding cannot be distinguished")
    else:
        codec = encoding or "cp932"
        note = (
            "Explicit caller encoding"
            if encoding
            else "CP932 selected for Japanese LabVIEW software; caller may override"
        )
    text = blob[len(bom) :].decode(codec, errors="strict")
    lines = []
    offset = len(bom)
    for index, token in enumerate(text.splitlines(keepends=True)):
        newline = (
            "\r\n" if token.endswith("\r\n") else "\n" if token.endswith("\n") else "\r" if token.endswith("\r") else ""
        )
        body = token[: -len(newline)] if newline else token
        length = len(token.encode(codec))
        lines.append(TextLine(index, offset, length, body, newline))
        offset += length
    if offset != len(blob):
        raise ValueError("Line tokenizer failed complete byte coverage")
    return (blob, bom, codec, note, lines)


def parse_pat(path: str | Path, *, encoding: str | None = None) -> SidecarDocument:
    blob, bom, codec, note, lines = _read_text(path, encoding=encoding)
    sections, entries, unknown_lines = ([], [], [])
    section = None
    for line in lines:
        body = line.body
        if body.startswith("[") and body.endswith("]"):
            section = body[1:-1]
            sections.append({"name": section, "line_index": line.index, "offset": line.offset})
        elif "=" in body:
            key, value = body.split("=", 1)
            label, meaning = PAT_FIELDS.get(key, (None, "Unknown field; original text retained"))
            key_end = line.offset + len(key.encode(codec))
            entries.append(
                {
                    "section": section,
                    "key": key,
                    "value": value,
                    "vctp_label": label,
                    "meaning_zh": meaning,
                    "line_index": line.index,
                    "offset": line.offset,
                    "key_byte_range": [line.offset, key_end],
                    "separator_byte_range": [key_end, key_end + 1],
                    "value_byte_range": [key_end + 1, line.offset + len(body.encode(codec))],
                }
            )
        elif body.strip():
            unknown_lines.append(line.index)
    parsed = {"sections": sections, "entries": entries, "unknown_nonempty_line_indices": unknown_lines}
    return SidecarDocument("pat", codec, note, bom.hex(), lines, parsed, hashlib.sha256(blob).hexdigest(), len(blob))


def _csv_fields(body: str) -> list[str]:
    return next(csv.reader([body], strict=True))


def hms_seconds(text: str) -> float:
    pieces = text.split(":")
    if len(pieces) != 3:
        raise ValueError(f"Expected an HH:MM:SS.ss time, received {text!r}")
    try:
        hours, minutes, seconds = map(Decimal, pieces)
    except InvalidOperation as exc:
        raise ValueError("Invalid event clock") from exc
    if (not all(v.is_finite() for v in (hours, minutes, seconds)) or hours < 0
            or hours != hours.to_integral_value() or minutes != minutes.to_integral_value()
            or not 0 <= minutes < 60 or not 0 <= seconds < 60 or not math.isfinite(float(hours) * 3600)):
        raise ValueError("Invalid event clock")
    return float(hours * 3600 + minutes * 60 + seconds)


def parse_event_csv(path: str | Path, *, encoding: str | None = None) -> SidecarDocument:
    blob, bom, codec, note, lines = _read_text(path, encoding=encoding)
    metadata = []
    events: list[dict[str, Any]] = []
    event_header = None
    header_line = None
    unknown_lines = []
    for line in lines:
        if not line.body:
            continue
        fields = _csv_fields(line.body)
        if fields == EVENT_COLUMNS:
            if event_header is not None:
                raise ValueError("Duplicate event table header")
            event_header, header_line = (fields, line.index)
        elif event_header is None:
            if len(fields) != 2:
                unknown_lines.append(line.index)
            metadata.append({"key": fields[0], "values": fields[1:], "line_index": line.index, "offset": line.offset})
        else:
            if len(fields) != 5:
                raise ValueError(f"Expected 5 event fields at line {line.index + 1}")
            try:
                type_dec = Decimal(fields[1])
                durations = [float(Decimal(field)) for field in fields[2:]]
            except InvalidOperation as exc:
                raise ValueError("Invalid protocol fields") from exc
            if not type_dec.is_finite() or type_dec != type_dec.to_integral_value():
                raise ValueError("Nonintegral protocol type")
            if not all(math.isfinite(v) for v in durations):
                raise ValueError("Nonfinite protocol duration")
            event = {
                "event_index": len(events),
                "line_index": line.index,
                "offset": line.offset,
                "start_time_text": fields[0],
                "onset_seconds": hms_seconds(fields[0]),
                "protocol_type": int(type_dec),
                "pre_rest_seconds": durations[0],
                "task_seconds": durations[1],
                "post_rest_seconds": durations[2],
                "raw_fields": fields,
            }
            if any(event[x] < 0 for x in ("pre_rest_seconds", "task_seconds", "post_rest_seconds")):
                raise ValueError("Negative protocol duration")
            events.append(event)
    if event_header is None:
        raise ValueError("No EXT event CSV table header")
    values = {x["key"]: x["values"][0] for x in metadata if len(x["values"]) == 1}
    declared_count = int(values["Records"]) if "Records" in values else None
    if declared_count is not None and declared_count != len(events):
        raise ValueError("CSV Records disagrees with actual table length")
    parsed = {
        "metadata": metadata,
        "event_columns": event_header,
        "header_line_index": header_line,
        "declared_records": declared_count,
        "events": events,
        "time_resolution_seconds": 0.01,
        "unknown_nonempty_line_indices": unknown_lines,
    }
    return SidecarDocument(
        "event_csv", codec, note, bom.hex(), lines, parsed, hashlib.sha256(blob).hexdigest(), len(blob)
    )


def compare_csv_to_ext(
    document: SidecarDocument, ext_path: str | Path, *, event_offset: int = 51200, record_count: int | None = None
) -> dict:
    """Validate the independently decoded EXT EventDataPart against its CSV.

    EXT layout was recovered separately from the software's type descriptors:
    >d h d d d = Event Time, Task Type, Rest1, Task, Rest2. Offset and count are
    explicit so integration can supply them from the full EXT header parser.
    """
    blob = Path(ext_path).read_bytes()
    events = document.parsed["events"]
    count = len(events) if record_count is None else record_count
    fmt = struct.Struct(">dhddd")
    if count != len(events) or event_offset + fmt.size * count != len(blob):
        raise ValueError("EXT event range/count is not exactly the known event table")
    results = []
    for index, event in enumerate(events):
        onset, typ, rest1, task, rest2 = fmt.unpack_from(blob, event_offset + index * fmt.size)
        row = {
            "event_index": index,
            "ext_event_time_seconds": onset,
            "csv_event_time_seconds": event["onset_seconds"],
            "csv_minus_ext_seconds": event["onset_seconds"] - onset,
            "time_equal_at_csv_precision": f"{onset:.2f}" == f"{event['onset_seconds']:.2f}",
            "protocol_and_durations_exact": (typ, rest1, task, rest2)
            == (event["protocol_type"], event["pre_rest_seconds"], event["task_seconds"], event["post_rest_seconds"]),
        }
        results.append(row)
    return {
        "ext_sha256": hashlib.sha256(blob).hexdigest(),
        "event_offset": event_offset,
        "event_record_bytes": fmt.size,
        "event_count": count,
        "all_equal_at_csv_precision": all(
            x["time_equal_at_csv_precision"] and x["protocol_and_durations_exact"] for x in results
        ),
        "events": results,
    }


def relate_events_to_samples(
    document: SidecarDocument,
    times: Sequence[float],
    flags: Sequence[int],
    *,
    task_flag: int = 320,
    ext_times: Sequence[float] | None = None,
) -> dict:
    """Retain event time, flag frame, nearest sample, and next sample separately.

    Matching here is ordinal and only applied after confirming event counts.
    This is evidence about these two recordings, not a general assertion that
    all EXT/OMM exports must use this one-frame relation.
    """
    events = document.parsed["events"]
    if len(flags) != len(times) or any(not math.isfinite(value) or int(value) != value for value in flags):
        raise ValueError("OMM requires one integer event flag per sample")
    indices = [i for i, value in enumerate(flags) if value == task_flag]
    if len(indices) != len(events):
        raise ValueError("CSV and OMM task-flag counts differ; ordinal matching is invalid")
    if ext_times is not None and len(ext_times) != len(events):
        raise ValueError("EXT time count does not match CSV")
    times = [float(t) for t in times]
    if not times or not all(map(math.isfinite, times)) or any(a >= b for a, b in zip(times, times[1:])):
        raise ValueError("OMM times must be nonempty and strictly increasing")
    rows = []
    for ordinal, (event, flag_index) in enumerate(zip(events, indices)):
        clock = float(ext_times[ordinal]) if ext_times is not None else event["onset_seconds"]
        if not math.isfinite(clock):
            raise ValueError("Event times must be finite")
        j = bisect_left(times, clock)
        candidates = [k for k in (j - 1, j) if 0 <= k < len(times)]
        nearest = min(candidates, key=lambda k: abs(float(times[k]) - clock))
        next_index = flag_index + 1 if flag_index + 1 < len(times) else None
        next_time = float(times[next_index]) if next_index is not None else None
        rows.append(
            {
                "event_index": ordinal,
                "csv_onset_seconds": event["onset_seconds"],
                "ext_onset_seconds": None if ext_times is None else clock,
                "omm_flag": int(task_flag),
                "omm_flag_sample_index_0based": flag_index,
                "omm_flag_time_seconds": float(times[flag_index]),
                "csv_minus_flag_seconds": event["onset_seconds"] - float(times[flag_index]),
                "nearest_sample_index_0based": nearest,
                "nearest_sample_time_seconds": float(times[nearest]),
                "next_sample_index_0based": next_index,
                "next_sample_time_seconds": next_time,
                "next_sample_equal_csv_at_centisecond": next_time is not None
                and f"{next_time:.2f}" == f"{event['onset_seconds']:.2f}",
                "ext_minus_next_sample_seconds": None if ext_times is None or next_time is None else clock - next_time,
            }
        )
    return {
        "matching": "ordinal, with equal event counts verified",
        "event_count": len(rows),
        "task_flag_hex": hex(task_flag),
        "all_next_samples_equal_csv_at_centisecond": all(x["next_sample_equal_csv_at_centisecond"] for x in rows),
        "events": rows,
    }
