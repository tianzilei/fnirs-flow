"""Reproduce the supplied fNIRS OMM -> Shimadzu TXT -> classic NIRS-SPM path.

The converter reads OMM only. Vendor TXT is used by validate_conversion.py,
never by this module. See README.md for the validated acquisition/export profile.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np


class UnsupportedOMM(ValueError):
    """The file does not satisfy the profile verified against vendor exports."""


@dataclass
class ConversionResult:
    nirs_data: dict
    numeric_table: np.ndarray
    invalid_intensity: np.ndarray
    zero_reset: np.ndarray
    metadata: dict


_FORMATS = {
    "NumUInt8": "B",
    "NumInt8": "b",
    "Boolean": "B",
    "NumUInt16": "H",
    "NumInt16": "h",
    "NumUInt32": "I",
    "NumInt32": "i",
    "NumUInt64": "Q",
    "NumInt64": "q",
    "NumFloat32": "f",
    "NumFloat64": "d",
}
_ABS_CONSTANT = 4.515436681142
_NEGATIVE_SIGNAL_FALLBACK = 4.515


MARKER_FLAG_BIT = 0x40
ZERO_FLAG = 10


def task_flags(flags: np.ndarray) -> np.ndarray:
    """Use the same marker bit for events and both NIRS-SPM writers."""
    return np.asarray((flags.astype(int) & MARKER_FLAG_BIT) != 0)


def supported_record_flag(flag: int) -> bool:
    """Accept idle, single zero-reset and task/event-marker records.

    Task recordings set marker bits above the documented 0x140 task flag
    (observed values include 0x240, 0x340, 0x440 and 0x540) and a small 0x2
    record appears in some recordings. Flag bits do not enter the haemoglobin
    conversion, so any flag carrying the marker bit or the documented 0x2 code is
    accepted; flags that are neither idle, zero-reset nor a known record type are
    still rejected.
    """
    value = int(flag)
    if value in {0, 2, ZERO_FLAG, 320}:
        return True
    return bool(value & MARKER_FLAG_BIT)


def _decode_header(blob: bytes, schema: dict) -> tuple[dict, int]:
    """Decode the flattened, big-endian Header.vi cluster; skip private strings."""
    types = schema["schema"]

    def decode(index: int, offset: int):
        node = types[str(index)]
        kind = node["kind"]
        if kind in _FORMATS:
            fmt = ">" + _FORMATS[kind]
            return (struct.unpack_from(fmt, blob, offset)[0], offset + struct.calcsize(fmt))
        if kind == "String":
            length = struct.unpack_from(">I", blob, offset)[0]
            end = offset + 4 + length
            if length > 1000000 or end > len(blob):
                raise UnsupportedOMM("Invalid header string length")
            return (None, end)
        if kind == "Cluster":
            result = {}
            for j, child in enumerate(node["children"]):
                label = types[str(child)]["label"] or str(j)
                result[label], offset = decode(child, offset)
            return (result, offset)
        if kind == "Array":
            rank = node["rank"]
            shape = struct.unpack_from(">" + "I" * rank, blob, offset)
            offset += 4 * rank
            count = math.prod(shape)
            if count > 1000000:
                raise UnsupportedOMM("Invalid header array length")
            values = []
            for _ in range(count):
                value, offset = decode(node["children"][0], offset)
                values.append(value)
            return ({"shape": list(shape), "values": values}, offset)
        raise UnsupportedOMM(f"Unsupported header type: {kind}")

    try:
        header, end = decode(schema["schema_root"], 0)
        if not isinstance(header, dict):
            raise UnsupportedOMM("Expected an OMM base header cluster")
        return header, int(end)
    except (struct.error, KeyError, OverflowError) as exc:
        raise UnsupportedOMM("Cannot decode the OMM base header") from exc


def _header_profile(header: dict) -> tuple[int, int, list]:
    if header["File Information"]["Version"] != 11.0:
        raise UnsupportedOMM("Only OMM format version 11.0 is verified")
    condition = header["Measure Condition"]
    if condition["Hb Expression"] != 0:
        raise UnsupportedOMM("Only Hb expression #1 is verified")
    expression = np.array([condition["Expression 1"][f"k{i}"] for i in range(1, 7)])
    expected = np.array([-1.4887, 0.597, 1.4847, 1.8545, -0.2394, -1.0947], dtype="f4")
    if not np.array_equal(expression, expected.astype("f8")):
        raise UnsupportedOMM("Custom expression #1 coefficients are not verified")
    channels = condition["Logical Channel"]["values"]
    active = [c for c in channels if c["Transmit"] and c["Recieve"]]
    nch = len(active)
    if not 1 <= nch <= 160:
        raise UnsupportedOMM("Invalid active channel count")
    order = header["Channel Order Table"]["Logical Channel"]["values"]
    if order[:nch] != list(range(1, nch + 1)) or any(order[nch:]):
        raise UnsupportedOMM("Nonsequential channel order is not verified")
    if active != channels[:nch]:
        raise UnsupportedOMM("Noncontiguous logical channels are not verified")
    if any(c["Distance Coefficient"] != 1.0 for c in active):
        raise UnsupportedOMM("Distance coefficients other than 1.0 are not verified")
    ports = int(header["Control Information"]["Fiber Pair"]) * 8
    return (nch, ports, active)


def _read_records(blob: bytes, base_end: int, nch: int) -> tuple[np.ndarray, int]:
    dtype = np.dtype(
        [
            ("time", ">f8"),
            ("flag", ">u2"),
            ("mark_count", ">i2"),
            ("error", ">i2"),
            ("nch", ">u4"),
            ("adc", ">i2", (nch, 4)),
        ]
    )
    needle = struct.pack(">dHhhI", 0.0, 10, 0, 0, nch)
    candidates = []
    offset = blob.find(needle, base_end)
    while offset >= 0:
        remaining = len(blob) - offset
        if remaining % dtype.itemsize == 0 and remaining // dtype.itemsize >= 2:
            records = np.frombuffer(blob, dtype=dtype, offset=offset)
            times = records["time"]
            if np.all(records["nch"] == nch) and np.all(np.isfinite(times)) and np.all(np.diff(times) > 0):
                candidates.append((records, offset))
        offset = blob.find(needle, offset + 1)
    if len(candidates) != 1:
        raise UnsupportedOMM("Could not uniquely locate a complete raw-record stream")
    records, offset = candidates[0]
    if not np.allclose(np.diff(records["time"]), 0.051, atol=1e-09, rtol=0):
        raise UnsupportedOMM("Only the verified 0.051-second sampling interval is supported")
    if not np.all([supported_record_flag(value) for value in records["flag"]]):
        raise UnsupportedOMM("This recording contains unverified event flag types")
    if np.count_nonzero(records["flag"] == 10) != 1:
        raise UnsupportedOMM("Additional in-recording zero resets are not verified")
    if np.any(records["mark_count"]) or np.any(records["error"]):
        raise UnsupportedOMM("Nonzero MarkCount/error records are not verified")
    return (records, offset)


def _nominal_wavelengths(blob: bytes, base_end: int, data_start: int, ports: int):
    if not 1 <= ports <= 160:
        raise UnsupportedOMM("Invalid fiber port count")
    needle = struct.pack(">II", 3, ports)
    offsets = []
    pos = blob.find(needle, base_end, data_start)
    while pos >= 0:
        end = pos + 8 + 3 * ports * 8
        if end <= data_start:
            values = np.frombuffer(blob, dtype=">f8", count=3 * ports, offset=pos + 8)
            if np.all(np.isfinite(values)) and np.all((values >= 700) & (values <= 900)):
                offsets.append(pos)
        pos = blob.find(needle, pos + 1, data_start)
    if len(offsets) != 1:
        raise UnsupportedOMM("Could not uniquely identify the wavelength correction table")
    wavelength_table = np.frombuffer(blob, dtype=">f8", count=3 * ports, offset=offsets[0] + 8).reshape(3, ports)
    nominal = np.array([780.0, 805.0, 830.0])
    if not np.array_equal(wavelength_table, np.broadcast_to(nominal[:, None], wavelength_table.shape)):
        raise UnsupportedOMM("Nonnominal wavelength correction is not yet verified")
    return (nominal, offsets[0])


def hb_coefficients(schema: dict) -> np.ndarray:
    """Return [wavelength, Hb species] coefficients, including float32 casts.

    Species order: oxy, deoxy, total. The total coefficient is formed from the
    already rounded oxy/deoxy coefficients and rounded to float32 once more.
    """
    spectral = np.array(schema["spectral_table_values"], dtype="f8").reshape(schema["spectral_table_shape"])
    extinction = spectral[0, :, 5, :]
    if not np.array_equal(extinction, [[0.736, 1.105], [0.8973, 0.8146], [1.0507, 0.7804]]):
        raise UnsupportedOMM("Unexpected spectral table")
    gram = extinction.T @ extinction
    inverse = np.array([[gram[1, 1], -gram[0, 1]], [-gram[1, 0], gram[0, 0]]])
    inverse /= gram[0, 0] * gram[1, 1] - gram[0, 1] * gram[1, 0]
    oxy_deoxy = (extinction @ inverse).astype("f4").astype("f8")
    total = oxy_deoxy.sum(axis=1).astype("f4").astype("f8")
    return np.column_stack((oxy_deoxy, total))


def vendor_round(values: np.ndarray, decimals: int) -> np.ndarray:
    """Nearest decimal; exact half-way values toward zero, as in these exports.

    Exact ties occur for binary float32 values such as 0.0234375. Both Python's
    round-to-even and a half-away-from-zero rule disagree with some vendor rows.
    """
    values = np.asarray(values, dtype="f8")
    scale = 10.0**decimals
    result = np.asarray(np.copysign(np.ceil(np.abs(values) * scale - 0.5), values) / scale, dtype="f8")
    result[result == 0] = 0.0
    return result


def intensity_to_hb(
    raw_adc: np.ndarray, coefficients: np.ndarray, reset_mask: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """Dark subtraction -> absolute absorbance -> absolute Hb -> zero at each reset.

    Vendors restart the reported relative haemoglobin at every zero-reset record
    (flag 0x0A or 0x02); records without extra resets are zeroed at the first
    frame exactly as before.

    Returned Hb is quantized exactly like the six-decimal vendor TXT. Do not
    replace this with log(I0/I) followed by a matrix multiplication: finite
    precision makes that mathematically equivalent shortcut numerically differ.
    """
    adc = np.asarray(raw_adc, dtype="f8")
    if adc.ndim != 3 or adc.shape[2] != 4 or not adc.size or not np.isfinite(adc).all():
        raise ValueError("raw_adc must have shape [time, channel, Dark/L780/L805/L830]")
    coefficients = np.asarray(coefficients, dtype=float)
    if coefficients.shape != (3, 3) or not np.isfinite(coefficients).all():
        raise ValueError("Expected finite coefficients for three wavelengths and three Hb species")
    try:
        with np.errstate(over="raise", invalid="raise"):
            signal = adc[:, :, 1:] - adc[:, :, :1]
            invalid = signal <= 0
            absorbance = _ABS_CONSTANT - np.log10(np.maximum(signal, 1))
            absorbance[signal < 0] = _NEGATIVE_SIGNAL_FALLBACK
            absolute_hb = (
                absorbance[:, :, 0:1] * coefficients[0]
                + absorbance[:, :, 1:2] * coefficients[1]
                + absorbance[:, :, 2:3] * coefficients[2]
            ).astype("f4")
            if reset_mask is None:
                starts = [0]
            else:
                mask = np.asarray(reset_mask)
                if mask.shape != (absolute_hb.shape[0],) or not np.isin(mask, [0, 1]).all():
                    raise ValueError("reset_mask must match the time axis")
                starts = list(np.flatnonzero(mask))
                if not starts or starts[0] != 0:
                    starts = [0] + starts
            relative_hb = absolute_hb.copy()
            for index, start in enumerate(starts):
                end = starts[index + 1] if index + 1 < len(starts) else len(relative_hb)
                relative_hb[start:end] = absolute_hb[start:end] - absolute_hb[start]
            relative_hb = (relative_hb - relative_hb[:1]).astype("f4")
    except FloatingPointError as exc:
        raise ValueError("OMM haemoglobin calculation exceeds the supported range") from exc
    return (vendor_round(relative_hb, 6), invalid)


def convert_omm(path: str | Path) -> ConversionResult:
    """Read a supported OMM without consulting TXT, CSV, EXT, or PAT sidecars."""
    path = Path(path)
    blob = path.read_bytes()
    schema = json.loads(Path(__file__).with_name("vendor_schema.json").read_text())
    header, base_end = _decode_header(blob, schema)
    nch, ports, channels = _header_profile(header)
    records, data_start = _read_records(blob, base_end, nch)
    wavelengths, wavelength_offset = _nominal_wavelengths(blob, base_end, data_start, ports)
    coefficients = hb_coefficients(schema)
    reset_mask = np.isin(records["flag"], [ZERO_FLAG, 2])
    hb, invalid = intensity_to_hb(records["adc"], coefficients, reset_mask)
    time = vendor_round(records["time"], 3)
    task = task_flags(records["flag"]).astype("f8")
    numeric = np.column_stack((time, task, np.zeros((len(time), 2)), hb.reshape(len(time), -1)))
    nirs_data = {
        "oxyData": hb[:, :, 0],
        "dxyData": hb[:, :, 1],
        "tHbData": hb[:, :, 2],
        "fs": float(1.0 / np.mean(np.diff(time))),
        "nch": float(nch),
    }
    counts = np.count_nonzero(invalid, axis=0)
    metadata = {
        "converter_version": "1.0.0",
        "source_file": path.name,
        "source_sha256": hashlib.sha256(blob).hexdigest(),
        "omm_format_version": 11.0,
        "samples": len(time),
        "channels": nch,
        "sampling_interval_seconds": 0.051,
        "fs": nirs_data["fs"],
        "time_range_seconds": [float(time[0]), float(time[-1])],
        "base_header_bytes": base_end,
        "data_start_byte": data_start,
        "record_bytes": records.dtype.itemsize,
        "wavelength_table_offset": wavelength_offset,
        "wavelengths_nm": wavelengths.tolist(),
        "hb_expression": 1,
        "coefficient_rows_oxy_deoxy_total": coefficients.T.tolist(),
        "channel_transmit_receive": [[c["Transmit"], c["Recieve"]] for c in channels],
        "distance_coefficients": [c["Distance Coefficient"] for c in channels],
        "zero_reset_sample_indices": np.flatnonzero(reset_mask).tolist(),
        "task_sample_indices": np.flatnonzero(task).tolist(),
        "nonpositive_signal_count": int(invalid.sum()),
        "nonpositive_signal_by_channel_and_wavelength": counts.tolist(),
        "channels_with_nonpositive_signal_1based": (np.flatnonzero(counts.any(axis=1)) + 1).tolist(),
        "hb_decimal_places": 6,
        "time_decimal_places": 3,
        "export_profile": "continuous/full range; no smoothing; no baseline trend correction; averaging=1",
        "hb_scale": "vendor native Hb scale; no extra pathlength or concentration-unit conversion",
    }
    return ConversionResult(nirs_data, numeric, invalid, reset_mask, metadata)
