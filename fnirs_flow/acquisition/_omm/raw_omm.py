"""Losslessly recover the digital optical acquisition values stored in OMM 11."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .omm_to_nirs_spm import _decode_header, _nominal_wavelengths


@dataclass
class RawRecording:
    source: Path
    source_bytes: bytes
    header: dict
    base_header_end: int
    data_start: int
    records: np.ndarray
    channels: list
    wavelengths: np.ndarray


def record_dtype(nch: int) -> np.dtype:
    return np.dtype(
        [
            ("time", ">f8"),
            ("flag", ">u2"),
            ("mark_count", ">i2"),
            ("error", ">i2"),
            ("nch", ">u4"),
            ("adc", ">i2", (nch, 4)),
        ]
    )


def read_raw_omm(path: str | Path) -> RawRecording:
    """Read acquisition records without Hb formula or export-filter assumptions."""
    path = Path(path)
    blob = path.read_bytes()
    schema = json.loads(Path(__file__).with_name("vendor_schema.json").read_text())
    header, base_end = _decode_header(blob, schema)
    if header["File Information"]["Version"] != 11.0:
        raise ValueError("Only the supplied OMM format 11.0 record layout is verified")
    logical = header["Measure Condition"]["Logical Channel"]["values"]
    channels = [c for c in logical if c["Transmit"] and c["Recieve"]]
    nch = len(channels)
    if not 1 <= nch <= 160:
        raise ValueError("Invalid active channel count")
    order = header["Channel Order Table"]["Logical Channel"]["values"]
    if channels != logical[:nch] or order[:nch] != list(range(1, nch + 1)) or any(order[nch:]):
        raise ValueError("Unverified nonsequential channel layout")
    dtype = record_dtype(nch)
    aligned_start = base_end + (len(blob) - base_end) % dtype.itemsize
    if len(blob) - aligned_start < 2 * dtype.itemsize:
        raise ValueError("No complete record stream")
    aligned = np.frombuffer(blob, dtype=dtype, offset=aligned_start)
    valid = (aligned["nch"] == nch) & np.isfinite(aligned["time"]) & (aligned["time"] >= 0)
    invalid = np.flatnonzero(~valid)
    first = int(invalid[-1] + 1) if len(invalid) else 0
    records = aligned[first:]
    if len(records) < 2 or records["time"][0] != 0 or (not np.all(np.diff(records["time"]) > 0)):
        raise ValueError("Cannot establish the complete acquisition stream from t=0")
    start = aligned_start + first * dtype.itemsize
    ports = int(header["Control Information"]["Fiber Pair"]) * 8
    wavelengths, _ = _nominal_wavelengths(blob, base_end, start, ports)
    if records.tobytes() != blob[start:]:
        raise AssertionError("Raw source-byte reconstruction failed")
    return RawRecording(path, blob, header, base_end, start, records, channels, wavelengths)


def raw_arrays(recording: RawRecording) -> dict[str, np.ndarray]:
    records = recording.records
    adc = records["adc"].astype("i2")
    corrected = adc[:, :, 1:].astype("i4") - adc[:, :, :1].astype("i4")
    return {
        "adc_raw_i16": adc,
        "intensity_dark_corrected_i32": corrected,
        "time_seconds": records["time"].astype("f8"),
        "record_flags_u16": records["flag"].astype("u2"),
        "mark_count_i16": records["mark_count"].astype("i2"),
        "error_i16": records["error"].astype("i2"),
        "record_nch_u32": records["nch"].astype("u4"),
        "channel_id_1based": np.arange(1, adc.shape[1] + 1, dtype="i4"),
        "transmitter_id": np.array([c["Transmit"] for c in recording.channels], dtype="i4"),
        "receiver_id": np.array([c["Recieve"] for c in recording.channels], dtype="i4"),
        "wavelengths_nm": recording.wavelengths.astype("f8"),
        "adc_component_labels": np.array(["Dark", "L780", "L805", "L830"]),
    }


def reconstruct_record_bytes(arrays: dict) -> bytes:
    """Rebuild every recorded frame, including flags and unrounded timestamps."""
    adc = arrays["adc_raw_i16"]
    n, nch, components = adc.shape
    if components != 4:
        raise ValueError("Expected four ADC components")
    result = np.empty(n, dtype=record_dtype(nch))
    for field, key in [
        ("time", "time_seconds"),
        ("flag", "record_flags_u16"),
        ("mark_count", "mark_count_i16"),
        ("error", "error_i16"),
        ("nch", "record_nch_u32"),
    ]:
        result[field] = np.asarray(arrays[key]).reshape(-1)
    result["adc"] = adc
    return result.tobytes()
