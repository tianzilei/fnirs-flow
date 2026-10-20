"""Typed, lossless parser for both supplied Shimadzu OMM v11 headers.

Run with the adjacent static omm_full_header_schema.json. Full support is
intentionally limited to the observed v11 header-area profile. Original files
are read only. Binary arrays are base64 encoded; space padding is represented
by a count. encode_header() recomputes every typed segment from decoded values.
"""

import base64
import hashlib
import json
import math
import struct
from pathlib import Path

FORMATS = {
    "NumUInt8": "B",
    "NumInt8": "b",
    "Boolean": "B",
    "NumUInt16": "H",
    "NumInt16": "h",
    "NumUInt32": "I",
    "NumInt32": "i",
    "NumFloat32": "f",
    "NumFloat64": "d",
    "NumInt64": "q",
    "NumUInt64": "Q",
}


def load_schema(path=None):
    return json.loads(Path(path or Path(__file__).with_name("omm_full_header_schema.json")).read_text())


class Codec:
    def __init__(self, schema):
        self.schema = schema
        self.fields = []

    def label(self, desc, index=0):
        return self.schema["types"][str(desc)].get("label") or f"field_{index}"

    def decode(self, data, desc, offset=0, path=""):
        t = self.schema["types"][str(desc)]
        kind = t["kind"]
        path += "/" + (t.get("label") or str(desc))
        start = offset
        if kind in FORMATS:
            f = ">" + FORMATS[kind]
            value = struct.unpack_from(f, data, offset)[0]
            offset += struct.calcsize(f)
        elif kind == "String":
            n = struct.unpack_from(">I", data, offset)[0]
            if n > len(data) - offset - 4:
                raise ValueError(f"Invalid string at {offset}")
            raw = data[offset + 4 : offset + 4 + n]
            value = {"text": raw.decode("cp932", errors="replace"), "raw_hex": raw.hex()}
            offset += n + 4
        elif kind == "Cluster":
            value = {}
            for i, c in enumerate(t.get("children", [])):
                name = self.label(c, i)
                if name in value:
                    name += f"_{i}"
                value[name], offset = self.decode(data, c, offset, path)
        elif kind == "Array":
            rank = t["rank"]
            shape = struct.unpack_from(">" + rank * "I", data, offset)
            offset += 4 * rank
            n = math.prod(shape)
            if n > 20000000:
                raise ValueError(f"Array count exceeds bound: {path}")
            child = t["children"][0]
            ck = self.schema["types"][str(child)]["kind"]
            value = {"shape": list(shape)}
            if ck == "NumUInt8" and n > 1000:
                raw = data[offset : offset + n]
                if len(raw) != n:
                    raise ValueError("Truncated byte array")
                value.update(
                    {
                        "binary_base64": base64.b64encode(raw).decode("ascii"),
                        "data_offset": offset,
                        "data_bytes": n,
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
                )
                offset += n
            else:
                values = []
                for i in range(n):
                    v, offset = self.decode(data, child, offset, path + f"[{i}]")
                    values.append(v)
                value["values"] = values
        else:
            raise ValueError("Unsupported native kind " + kind)
        self.fields.append({"path": path, "offset": start, "bytes": offset - start, "flat_type_id": desc, "kind": kind})
        return (value, offset)

    def encode(self, value, desc):
        t = self.schema["types"][str(desc)]
        kind = t["kind"]
        if kind in FORMATS:
            return struct.pack(">" + FORMATS[kind], value)
        if kind == "String":
            raw = bytes.fromhex(value["raw_hex"])
            if raw.decode("cp932", errors="replace") != value["text"]:
                raw = value["text"].encode("cp932")
            return struct.pack(">I", len(raw)) + raw
        if kind == "Cluster":
            parts = []
            seen = set()
            for i, c in enumerate(t.get("children", [])):
                name = self.label(c, i)
                if name in seen:
                    name += f"_{i}"
                seen.add(name)
                parts.append(self.encode(value[name], c))
            return b"".join(parts)
        if kind == "Array":
            shape = value["shape"]
            n = math.prod(shape)
            if len(shape) != t["rank"]:
                raise ValueError("Array rank mismatch")
            if "binary_base64" in value:
                raw = base64.b64decode(value["binary_base64"], validate=True)
                if len(raw) != n:
                    raise ValueError("Array binary extent mismatch")
            else:
                if len(value["values"]) != n:
                    raise ValueError("Array extent mismatch")
                raw = b"".join(self.encode(v, t["children"][0]) for v in value["values"])
            return struct.pack(">" + len(shape) * "I", *shape) + raw
        raise ValueError("Unsupported native kind " + kind)


def read_full_header(path, schema_path=None):
    source = Path(path)
    blob = source.read_bytes()
    schema = load_schema(schema_path)
    codec = Codec(schema)
    roots = schema["roots"]
    sizes = schema["observed_area_sizes"]
    segments = []

    def typed(name, offset):
        value, end = codec.decode(blob, roots[name], offset)
        segments.append({"name": name, "offset": offset, "bytes": end - offset, "value": value})
        return (value, end)

    def padding(start, end):
        if end < start:
            raise ValueError("Header structure exceeds declared section")
        raw = blob[start:end]
        if any(v != 32 for v in raw):
            raise ValueError(f"Unrecognized nonspace header bytes {start}..{end}")
        segments.append({"name": "space_padding", "offset": start, "bytes": end - start, "fill_byte": 32})

    base, end = typed("base_header", 0)
    if base["File Information"]["Version"] != 11.0:
        raise ValueError("Unsupported OMM version")
    _, end = typed("control_extension", end)
    custom_start = sizes["data_header"] - sizes["custom_expression_extension"]
    padding(end, custom_start)
    _, end = typed("custom_expression_extension", custom_start)
    if end != sizes["data_header"]:
        raise ValueError("Unexpected custom-expression block extent")
    _, end = typed("wavelength_correction", end)
    if end != sizes["data_header"] + sizes["wavelength_correction"]:
        raise ValueError("Unexpected wavelength block extent")
    _, end = typed("analysis_condition", end)
    _, end = typed("control_extension2", end)
    _, end = typed("control_extension3", end)
    _, end = typed("extended_analysis_condition", end)
    hdch_start = sizes["data_header"] + sizes["wavelength_correction"] + sizes["analysis_header"]
    padding(end, hdch_start)
    _, end = typed("hdch", hdch_start)
    padding(end, sizes["total_header"])
    result = {
        "profile": schema["format"],
        "source_sha256": hashlib.sha256(blob).hexdigest(),
        "header_bytes": sizes["total_header"],
        "header_sha256": hashlib.sha256(blob[: sizes["total_header"]]).hexdigest(),
        "segments": segments,
        "fields": codec.fields,
        "coverage": {
            "total_header_bytes": sizes["total_header"],
            "covered_bytes": sum(s["bytes"] for s in segments),
            "unclassified_bytes": 0,
        },
    }
    rebuilt = encode_header(result, schema_path)
    if rebuilt != blob[: sizes["total_header"]]:
        raise ValueError("Typed-value header roundtrip mismatch")
    result["roundtrip"] = {"byte_equal": True, "sha256": hashlib.sha256(rebuilt).hexdigest()}
    return result


def encode_header(document, schema_path=None):
    schema = load_schema(schema_path)
    codec = Codec(schema)
    parts = []
    cursor = 0
    for segment in document["segments"]:
        if segment["offset"] != cursor:
            raise ValueError("Header segments must be contiguous")
        if segment["name"] == "space_padding":
            raw = bytes([segment["fill_byte"]]) * segment["bytes"]
        else:
            raw = codec.encode(segment["value"], schema["roots"][segment["name"]])
        if len(raw) != segment["bytes"]:
            raise ValueError("Edited structure changes serialized length")
        parts.append(raw)
        cursor += len(raw)
    if cursor != document["header_bytes"]:
        raise ValueError("Header extent mismatch")
    return b"".join(parts)


def section(document, name):
    return next(s["value"] for s in document["segments"] if s["name"] == name)


def layout_summary(document):
    header = section(document, "base_header")
    hdch = section(document, "hdch")
    finfo = header["File Information"]
    logical = header["Measure Condition"]["Logical Channel"]["values"]
    order = header["Channel Order Table"]["Logical Channel"]["values"]
    pairs = []
    for channel in order:
        if channel:
            value = logical[channel - 1]
            pairs.append(
                {
                    "channel": channel,
                    "transmit": value["Transmit"],
                    "receive": value["Recieve"],
                    "distance_coefficient": value["Distance Coefficient"],
                }
            )
    return {
        "source_sha256": document["source_sha256"],
        "condition_filename": finfo["Condition Filename"]["text"],
        "condition_folder": finfo["Condition File Folder"]["text"],
        "holder_image_folder": finfo["Holder Image File Folder"]["text"],
        "holder_position": header["Measure Information"]["Holder Position"],
        "hdch_condition_name": hdch["ConditionName"]["text"],
        "hdch_holder_names": {k: hdch[k]["text"] for k in ["Hdsh1", "Hdsh2", "Hdsh3"]},
        "hdch_display_map_settings": {k: v for k, v in hdch.items() if not isinstance(v, dict)},
        "map_information": header["Map Information"],
        "channel_pairs": pairs,
        "header_coverage": document["coverage"],
        "roundtrip": document["roundtrip"],
        "physical_units_in_OMM_header": None,
    }
