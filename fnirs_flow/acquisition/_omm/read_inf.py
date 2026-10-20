"""Lossless reader for verified Shimadzu condition INF formats 5.01 and 11.0.

Requires adjacent inf_schema.json and omm_full_header.py (its generic Codec).
The 12,680-byte format 5.01 installer profile and the 11,515,545-byte format
11.0 profile tested against the supplied actual condition file are supported.
The latter is a full typed header with HDCH images and uses the adjacent
omm_full_header_schema.json. Other versions/layouts are rejected. Textual
INI-style INF is never treated as a channel/optode definition.
"""

import hashlib
import json
import math
import struct
from pathlib import Path

from .omm_full_header import Codec, encode_header, read_full_header
from .omm_full_header import load_schema as load_full_schema


class UnsupportedINF(ValueError):
    pass


def load_inf_schema(path=None):
    return json.loads(Path(path or Path(__file__).with_name("inf_schema.json")).read_text())


def detect_inf_format(path):
    blob = Path(path).read_bytes()
    if blob.lstrip().startswith(b"[") and b"\x00" not in blob:
        return {"file_kind": "text_ini", "binary_condition_version": None, "bytes": len(blob)}
    if len(blob) >= 12:
        length = struct.unpack_from(">I", blob, 0)[0]
        if length <= len(blob) - 12:
            version = struct.unpack_from(">d", blob, 4 + length)[0]
            if math.isfinite(version) and 0 < version < 100:
                return {
                    "file_kind": "labview_flattened_condition_candidate",
                    "binary_condition_version": version,
                    "bytes": len(blob),
                }
    return {"file_kind": "unknown", "binary_condition_version": None, "bytes": len(blob)}


def read_inf(path, schema_path=None, full_header_schema_path=None):
    source = Path(path)
    identity = detect_inf_format(path)
    blob = source.read_bytes()
    if identity["file_kind"] == "text_ini":
        raise UnsupportedINF("This INF is textual configuration, not a verified binary condition file; use parse_ini")
    if identity["binary_condition_version"] == 11.0:
        schema = load_full_schema(full_header_schema_path)
        expected = schema["observed_area_sizes"]["total_header"]
        if expected != 11515545 or len(blob) != expected:
            raise UnsupportedINF("Unverified INF 11.0 complete-header extent")
        try:
            document = read_full_header(path, full_header_schema_path)
        except (KeyError, ValueError, struct.error, OverflowError) as exc:
            raise UnsupportedINF("Invalid typed INF 11.0 full-header structure") from exc
        document.update(
            {
                "format": "Shimadzu binary condition INF 11.0, verified full-header profile",
                "file_kind": "labview_flattened_condition",
                "condition_version": 11.0,
                "source_bytes": len(blob),
                "source_filename": source.name,
            }
        )
        document["coverage"]["total_bytes"] = len(blob)
        if encode_inf(document, schema_path, full_header_schema_path) != blob:
            raise UnsupportedINF("INF 11.0 full-file roundtrip mismatch")
        return document
    if identity["binary_condition_version"] != 5.01:
        raise UnsupportedINF(f"Binary condition version {identity['binary_condition_version']!r} is not verified")
    schema = load_inf_schema(schema_path)
    sizes, roots = (schema["observed_area_sizes"], schema["roots"])
    if len(blob) != sizes["total_bytes"]:
        raise UnsupportedINF("Unverified INF section-area lengths")
    codec = Codec(schema)
    segments = []

    def typed(name, offset):
        try:
            value, end = codec.decode(blob, roots[name], offset)
        except (KeyError, struct.error, ValueError, OverflowError) as exc:
            raise UnsupportedINF("Invalid typed INF section " + name) from exc
        segments.append({"name": name, "offset": offset, "bytes": end - offset, "value": value})
        return (value, end)

    def padding(start, end):
        if end < start or any(value != 32 for value in blob[start:end]):
            raise UnsupportedINF(f"Unrecognized nonspace bytes in INF reserved area {start}..{end}")
        segments.append({"name": "space_padding", "offset": start, "bytes": end - start, "fill_byte": 32})

    base, end = typed("base_header", 0)
    if base["File Information"]["Version"] != 5.01:
        raise UnsupportedINF("Version changed during typed decode")
    _, end = typed("control_extension", end)
    custom_start = sizes["data_header"] - sizes["custom_expression_extension_area"]
    padding(end, custom_start)
    _, end = typed("custom_expression_extension", custom_start)
    padding(end, sizes["data_header"])
    wave, end = typed("wavelength_correction", sizes["data_header"])
    if end != sizes["data_header"] + sizes["wavelength_correction"]:
        raise UnsupportedINF("Unverified wavelength-table extent")
    _, end = typed("analysis_condition", end)
    _, end = typed("control_extension2", end)
    _, end = typed("control_extension3", end)
    _, end = typed("extended_analysis_condition", end)
    padding(end, sizes["total_bytes"])
    document = {
        "format": schema["format"],
        "file_kind": "labview_flattened_condition",
        "condition_version": 5.01,
        "source_bytes": len(blob),
        "source_filename": source.name,
        "source_sha256": hashlib.sha256(blob).hexdigest(),
        "segments": segments,
        "fields": codec.fields,
        "coverage": {
            "total_bytes": len(blob),
            "covered_bytes": sum(s["bytes"] for s in segments),
            "unclassified_bytes": 0,
        },
    }
    rebuilt = encode_inf(document, schema_path)
    if rebuilt != blob:
        raise UnsupportedINF("INF typed-value roundtrip mismatch")
    document["roundtrip"] = {"byte_equal": True, "sha256": hashlib.sha256(rebuilt).hexdigest()}
    return document


def encode_inf(document, schema_path=None, full_header_schema_path=None):
    if document.get("condition_version") == 11.0:
        if document.get("source_bytes") != 11515545 or document.get("header_bytes") != 11515545:
            raise UnsupportedINF("Unexpected INF 11.0 extent")
        try:
            return encode_header(document, full_header_schema_path)
        except (KeyError, ValueError, struct.error, OverflowError) as exc:
            raise UnsupportedINF("Invalid typed INF 11.0 document") from exc
    schema = load_inf_schema(schema_path)
    codec = Codec(schema)
    parts, cursor = ([], 0)
    if document.get("condition_version") != 5.01:
        raise UnsupportedINF("Only verified binary INF 5.01/11.0 can be encoded")
    for segment in document["segments"]:
        if segment["offset"] != cursor:
            raise UnsupportedINF("INF section ranges must be contiguous")
        if segment["name"] == "space_padding":
            if segment["fill_byte"] != 32:
                raise UnsupportedINF("Unexpected INF padding byte")
            raw = bytes([32]) * segment["bytes"]
        else:
            raw = codec.encode(segment["value"], schema["roots"][segment["name"]])
        if len(raw) != segment["bytes"]:
            raise UnsupportedINF("Edited value changes serialized section length")
        parts.append(raw)
        cursor += len(raw)
    if cursor != schema["observed_area_sizes"]["total_bytes"]:
        raise UnsupportedINF("Unexpected INF output extent")
    return b"".join(parts)


def section(document, name):
    return next(s["value"] for s in document["segments"] if s["name"] == name)


def inf_summary(document):
    base = section(document, "base_header")
    condition = base["Measure Condition"]
    logical = condition["Logical Channel"]["values"]
    order = base["Channel Order Table"]["Logical Channel"]["values"]
    channels = []
    for channel in order:
        if not channel:
            continue
        if not 1 <= channel <= len(logical):
            raise UnsupportedINF("Channel order references nonexistent logical channel")
        row = logical[channel - 1]
        channels.append(
            {
                "channel": channel,
                "transmit": row["Transmit"],
                "receive": row["Recieve"],
                "distance_coefficient": row["Distance Coefficient"],
            }
        )
    wave = section(document, "wavelength_correction")
    wavelength_array = next(iter(wave.values()))
    information = base["File Information"]
    result = {
        "format": document["format"],
        "source_sha256": document["source_sha256"],
        "source_bytes": document["source_bytes"],
        "condition_version": document["condition_version"],
        "source_filename": document.get("source_filename"),
        "stored_condition_filename": information["Condition Filename"]["text"],
        "stored_condition_folder": information["Condition File Folder"]["text"],
        "stored_holder_folder": information["Holder Image File Folder"]["text"],
        "holder_position": base["Measure Information"]["Holder Position"],
        "logical_channel_slots": len(logical),
        "channel_count": len(channels),
        "channel_pairs": channels,
        "transmit_ids": sorted({x["transmit"] for x in channels}),
        "receive_ids": sorted({x["receive"] for x in channels}),
        "map_information": base["Map Information"],
        "wavelength_correction": wavelength_array,
        "hb_expression_selector": condition["Hb Expression"],
        "hb_expressions": {k: value for k, value in condition.items() if k.startswith("Expression ")},
        "laser_pattern": condition["Laser Pattern"],
        "has_embedded_bitmaps": False,
        "has_hdch_rectangle_settings": False,
        "physical_position_units": None,
        "distance_coefficient_note": (
            "A per-channel coefficient is stored; its value is not a millimeter source-detector separation"
        ),
        "coverage": document["coverage"],
        "roundtrip": document["roundtrip"],
    }
    if document["condition_version"] == 11.0:
        hdch = section(document, "hdch")
        images = {}
        for name, value in hdch.items():
            if isinstance(value, dict) and "shape" in value:
                images[name] = {key: value[key] for key in ("shape", "data_bytes", "sha256") if key in value}
                if "values" in value:
                    images[name]["element_count"] = len(value["values"])
        result.update(
            {
                "has_embedded_bitmaps": any(math.prod(v["shape"]) > 0 for v in images.values()),
                "has_hdch_rectangle_settings": True,
                "hdch_condition_name": hdch["ConditionName"]["text"],
                "hdch_holder_names": {key: hdch[key]["text"] for key in ("Hdsh1", "Hdsh2", "Hdsh3")},
                "hdch_display_map_settings": {key: value for key, value in hdch.items() if not isinstance(value, dict)},
                "embedded_images": images,
                "physical_position_units": None,
                "scale_evidence": (
                    "Logical display grid and UI rectangle/image dimensions are stored; no physi"
                    "cal length unit or optode position metric is assigned by this reader"
                ),
            }
        )
    return result
