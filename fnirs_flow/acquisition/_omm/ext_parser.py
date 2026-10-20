"""Read and losslessly rebuild the supplied Shimadzu fNIRS EXT v11 sidecars.

No OMM, TXT, numerical library, LabVIEW runtime or extracted VI is needed at
runtime. The adjacent ext_schema.json contains the static LabVIEW type schema.
The source files are only read. read_ext() returns a JSON-serializable mapping;
encode_ext() serializes its decoded values and preserved padding.
"""

import hashlib
import json
import math
import struct
from pathlib import Path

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


def load_schema(path=None):
    return json.loads(Path(path or Path(__file__).with_name("ext_schema.json")).read_text())


def _string(raw):
    return {"text": raw.decode("cp932", errors="replace"), "raw_hex": raw.hex()}


def _string_bytes(value):
    raw = bytes.fromhex(value["raw_hex"])
    if raw.decode("cp932", errors="replace") == value["text"]:
        return raw
    return value["text"].encode("cp932")


class _Codec:
    def __init__(self, schema):
        self.schema = schema
        self.fields = []

    def _type(self, desc):
        return desc if isinstance(desc, dict) else self.schema["types"][str(desc)]

    def decode(self, data, desc, offset=0, path=""):
        t = self._type(desc)
        kind = t["kind"]
        path += "/" + (t.get("label") or "type_" + str(desc))
        start = offset
        if kind in _FORMATS:
            f = ">" + _FORMATS[kind]
            value = struct.unpack_from(f, data, offset)[0]
            offset += struct.calcsize(f)
        elif kind == "String":
            length = struct.unpack_from(">I", data, offset)[0]
            if length > len(data) - offset - 4:
                raise ValueError(f"Invalid string size at {offset}")
            offset += 4
            value = _string(data[offset : offset + length])
            offset += length
        elif kind == "Path":
            if data[offset : offset + 4] != b"PTH0":
                raise ValueError(f"Unsupported path identifier at {offset}")
            n = struct.unpack_from(">I", data, offset + 4)[0]
            if n < 4 or offset + 8 + n > len(data):
                raise ValueError(f"Invalid PTH0 size at {offset}")
            type_code, count = struct.unpack_from(">HH", data, offset + 8)
            end = offset + 8 + n
            cursor = offset + 12
            components = []
            for _ in range(count):
                size = data[cursor]
                cursor += 1
                if cursor + size > end:
                    raise ValueError("PTH0 component exceeds its container")
                components.append(_string(data[cursor : cursor + size]))
                cursor += size
            value = {
                "identifier": "PTH0",
                "type_code": type_code,
                "components": components,
                "trailing_hex": data[cursor:end].hex(),
            }
            offset = end
        elif kind == "TypeDef":
            value, offset = self.decode(data, t["children"][0], offset, path)
        elif kind == "Cluster":
            value = {}
            for index, child in enumerate(t.get("children", [])):
                name = self._type(child).get("label") or f"field_{index}"
                if name in value:
                    name += f"_{index}"
                value[name], offset = self.decode(data, child, offset, path)
        elif kind == "Array":
            rank = t["rank"]
            shape = struct.unpack_from(">" + rank * "I", data, offset)
            offset += 4 * rank
            size = math.prod(shape)
            if size > 1000000:
                raise ValueError(f"Array count exceeds parser bound at {start}")
            values = []
            for index in range(size):
                item, offset = self.decode(data, t["children"][0], offset, path + f"[{index}]")
                values.append(item)
            value = {"shape": list(shape), "values": values}
        else:
            raise ValueError("Unsupported static descriptor: " + kind)
        self.fields.append(
            {
                "path": path,
                "offset": start,
                "bytes": offset - start,
                "kind": kind,
                "type_id": desc if isinstance(desc, int) else None,
            }
        )
        return (value, offset)

    def encode(self, value, desc):
        t = self._type(desc)
        kind = t["kind"]
        if kind in _FORMATS:
            return struct.pack(">" + _FORMATS[kind], value)
        if kind == "String":
            raw = _string_bytes(value)
            return struct.pack(">I", len(raw)) + raw
        if kind == "Path":
            components = [_string_bytes(item) for item in value["components"]]
            if any(len(c) > 255 for c in components):
                raise ValueError("PTH0 component exceeds 255 bytes")
            payload = struct.pack(">HH", value["type_code"], len(components))
            payload += b"".join(bytes([len(c)]) + c for c in components)
            payload += bytes.fromhex(value["trailing_hex"])
            return b"PTH0" + struct.pack(">I", len(payload)) + payload
        if kind == "TypeDef":
            return self.encode(value, t["children"][0])
        if kind == "Cluster":
            seen = set()
            parts = []
            for index, child in enumerate(t.get("children", [])):
                name = self._type(child).get("label") or f"field_{index}"
                if name in seen:
                    name += f"_{index}"
                seen.add(name)
                parts.append(self.encode(value[name], child))
            return b"".join(parts)
        if kind == "Array":
            if len(value["shape"]) != t["rank"] or math.prod(value["shape"]) != len(value["values"]):
                raise ValueError("Array dimensions disagree with decoded values")
            return struct.pack(">" + t["rank"] * "I", *value["shape"]) + b"".join(
                self.encode(v, t["children"][0]) for v in value["values"]
            )
        raise ValueError("Unsupported static descriptor: " + kind)


def read_ext(path, schema_path=None):
    source = Path(path)
    data = source.read_bytes()
    schema = load_schema(schema_path)
    roots = schema["roots"]
    codec = _Codec(schema)
    segments = []
    measurement, end = codec.decode(data, roots["measurement"])
    if measurement["Index"]["Version"] != 11.0:
        raise ValueError("This parser is validated only for supplied EXT version 11")
    segments.append({"name": "measurement", "offset": 0, "bytes": end, "value": measurement})
    sizes, file_sizes_end = codec.decode(data, roots["file_sizes"], end)
    segments.append({"name": "file_sizes", "offset": end, "bytes": file_sizes_end - end, "value": sizes})
    n_measure = sizes["Measurement Param. Area Size"]
    n_analysis = sizes["Analysis Param. Area Size"]
    n_reserved = sizes["Ext. Researved Area Size"]
    n_reserved2 = sizes["Ext. Researved Area Size 2"]
    header_bytes = sizes["Total Header Size"]
    if (
        min(n_measure, n_analysis, n_reserved, n_reserved2) < 0
        or sum((n_measure, n_analysis, n_reserved, n_reserved2)) != header_bytes
    ):
        raise ValueError("Inconsistent EXT area sizes")
    if header_bytes > len(data) or file_sizes_end > n_measure:
        raise ValueError("EXT header areas exceed their carrier")

    def padding(start, stop):
        if stop < start:
            raise ValueError("Decoded fields exceed declared header area")
        raw = data[start:stop]
        segments.append(
            {
                "name": "padding",
                "offset": start,
                "bytes": len(raw),
                "all_ascii_space": all(v == 32 for v in raw),
                "raw_hex": raw.hex(),
            }
        )

    padding(file_sizes_end, n_measure)
    for name, start, stop in [
        ("analysis", n_measure, n_measure + n_analysis),
        ("glm", n_measure + n_analysis, n_measure + n_analysis + n_reserved),
        ("custom_trend", n_measure + n_analysis + n_reserved, header_bytes),
    ]:
        value, end = codec.decode(data, roots[name], start)
        segments.append({"name": name, "offset": start, "bytes": end - start, "value": value})
        padding(end, stop)
    count = measurement["Index"]["No. of Event Records "]
    if count < 0 or header_bytes + 34 * count != len(data):
        raise ValueError("Event count does not exactly cover EXT tail")
    for index in range(count):
        start = header_bytes + index * 34
        value, end = codec.decode(data, roots["event"], start, f"/events[{index}]")
        if end != start + 34:
            raise ValueError("Unexpected native event record length")
        segments.append({"name": "event", "event_index": index, "offset": start, "bytes": 34, "value": value})
    if sum(s["bytes"] for s in segments) != len(data):
        raise ValueError("Segment coverage is incomplete")
    result = {
        "format": "Shimadzu fNIRS EXT v11",
        "source_file": source.name,
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "file_bytes": len(data),
        "header_bytes": header_bytes,
        "event_count": count,
        "segments": segments,
        "fields": codec.fields,
        "coverage": {
            "total_bytes": len(data),
            "covered_bytes": len(data),
            "padding_bytes": sum(s["bytes"] for s in segments if s["name"] == "padding"),
            "unclassified_bytes": 0,
        },
    }
    rebuilt = encode_ext(result, schema_path)
    if rebuilt != data:
        raise ValueError("Decoded-value round trip differs from the source")
    result["roundtrip"] = {"byte_equal": True, "sha256": hashlib.sha256(rebuilt).hexdigest()}
    return result


def encode_ext(document, schema_path=None):
    schema = load_schema(schema_path)
    codec = _Codec(schema)
    parts = []
    cursor = 0
    for segment in document["segments"]:
        if segment["offset"] != cursor:
            raise ValueError("Segments are not contiguous and ordered")
        if segment["name"] == "padding":
            raw = bytes.fromhex(segment["raw_hex"])
        else:
            raw = codec.encode(segment["value"], schema["roots"][segment["name"]])
        if len(raw) != segment["bytes"]:
            raise ValueError("Edited segment changes serialized length")
        parts.append(raw)
        cursor += len(raw)
    if cursor != document["file_bytes"]:
        raise ValueError("Encoded extent does not equal declared file size")
    return b"".join(parts)
