"""Exercise real LabVIEW typed blocks with small descriptors and controlled corruption."""

import json
import struct

import numpy as np
import pytest

from fnirs_flow.acquisition._omm import ext_parser as ext
from fnirs_flow.acquisition._omm import omm_full_header as full
from fnirs_flow.acquisition._omm import pat_csv, raw_omm
from fnirs_flow.acquisition._omm import read_inf as inf
from fnirs_flow.acquisition._omm import recover_grid_layout as grid
from tests.test_acquisition_atoms import signal  # noqa: F401
from tests.test_omm_integrity import frames  # noqa: F401


def _damage(monkeypatch, module, method):
    original = getattr(module, method)

    def corrupt(*args, **kwargs):
        data = original(*args, **kwargs)
        return data[:-1] + bytes([data[-1] ^ 1])

    monkeypatch.setattr(module, method, corrupt)


def _header(tmp_path, version=11.0, size=24, **changes):
    roots = dict.fromkeys(
        (
            "control_extension",
            "custom_expression_extension",
            "wavelength_correction",
            "analysis_condition",
            "control_extension2",
            "control_extension3",
            "extended_analysis_condition",
            "hdch",
        ),
        4,
    )
    roots.update(base_header=0)
    sizes = dict(
        data_header=16,
        custom_expression_extension=1,
        custom_expression_extension_area=1,
        wavelength_correction=1,
        analysis_header=5,
        total_header=size,
        total_bytes=size,
    )
    sizes.update(changes)
    types = [
        dict(kind="Cluster", children=[1, 2]),
        dict(kind="String"),
        dict(kind="Cluster", label="File Information", children=[3]),
        dict(kind="NumFloat64", label="Version"),
        dict(kind="NumUInt8"),
    ]
    schema = tmp_path / "schema.json"
    schema.write_text(
        json.dumps(dict(format="mini", roots=roots, observed_area_sizes=sizes, types=dict(enumerate(types))))
    )
    path = tmp_path / "condition.inf"
    path.write_bytes(struct.pack(">Id", 0, version).ljust(size, b" "))
    return path, schema


@pytest.mark.parametrize(
    "override,reason",
    [
        ({"data_header": 13}, "exceeds"),
        ({"custom_expression_extension": 2}, "custom-expression"),
        ({"wavelength_correction": 2}, "wavelength block"),
    ],
)
def test_misplaced_header_section(tmp_path, override, reason):
    with pytest.raises(ValueError, match=reason):
        full.read_full_header(*_header(tmp_path, **override))


def test_full_header_roundtrip(tmp_path, monkeypatch):
    p, s = _header(tmp_path)
    assert full.encode_header(full.read_full_header(p, s), s) == p.read_bytes()
    _damage(monkeypatch, full, "encode_header")
    with pytest.raises(ValueError, match="roundtrip mismatch"):
        full.read_full_header(p, s)


def test_inf11_independent_roundtrip(tmp_path, monkeypatch):
    path, schema = _header(tmp_path, size=11515545)
    _damage(monkeypatch, inf, "encode_inf")
    with pytest.raises(inf.UnsupportedINF, match="full-file roundtrip"):
        inf.read_inf(path, full_header_schema_path=schema)


@pytest.mark.parametrize(
    "change,reason",
    [
        ("version", "Version changed"),
        ("pad", "nonspace"),
        ("wave", "wavelength-table"),
        ("encoding", "roundtrip mismatch"),
    ],
)
def test_inf501_corruption(tmp_path, monkeypatch, change, reason):
    path, schema = _header(tmp_path, 5.01, wavelength_correction=2 if change == "wave" else 1)
    if change == "pad":
        path.write_bytes(path.read_bytes()[:-1] + b"\0")
    elif change == "version":
        layout = json.loads(schema.read_text())
        layout["types"]["0"]["children"] = [2]
        schema.write_text(json.dumps(layout))
    elif change == "encoding":
        _damage(monkeypatch, inf, "encode_inf")
    with pytest.raises(inf.UnsupportedINF, match=reason):
        inf.read_inf(path, schema)


def test_inf_encoding_length_and_channel_index(tmp_path):
    p, s = _header(tmp_path, 5.01)
    document = inf.read_inf(p, s)
    assert document["coverage"]["covered_bytes"] == 24
    base = document["segments"][0]["value"]
    base["field_0"]["text"] = "extra"
    with pytest.raises(inf.UnsupportedINF, match="serialized section length"):
        inf.encode_inf(document, s)
    base.update(
        {
            "Measure Condition": {"Logical Channel": {"values": []}},
            "Channel Order Table": {"Logical Channel": {"values": [1]}},
        }
    )
    with pytest.raises(inf.UnsupportedINF, match="nonexistent logical"):
        inf.inf_summary(document)


@pytest.mark.parametrize(
    "defect,reason", [("padding", "declared header"), ("event", "event record length"), ("encoder", "round trip")]
)
def test_extent_of_ext_areas_and_events(tmp_path, monkeypatch, defect, reason):
    fields = [
        "Measurement Param. Area Size",
        "Analysis Param. Area Size",
        "Ext. Researved Area Size",
        "Ext. Researved Area Size 2",
        "Total Header Size",
    ]
    types = [dict(kind="NumUInt32", label=x) for x in fields]
    types += [
        dict(kind="NumFloat64", label="Version"),
        dict(kind="NumUInt32", label="No. of Event Records "),
        dict(kind="Cluster", children=[5, 6], label="Index"),
        dict(kind="Cluster", children=[7]),
        dict(kind="Cluster", children=list(range(5))),
        dict(kind="NumUInt16"),
        dict(kind="Cluster", children=[10] * (16 if defect == "event" else 17)),
    ]
    schema = tmp_path / "ext.json"
    roots = dict(measurement=8, file_sizes=9, analysis=10, glm=10, custom_trend=10, event=11)
    schema.write_text(json.dumps(dict(types=dict(enumerate(types)), roots=roots)))
    p = tmp_path / "run.ext"
    analysis = 1 if defect == "padding" else 2
    p.write_bytes(struct.pack(">d6I", 11.0, 1, 32, analysis, 2, 4 - analysis, 38) + bytes(6 + 34))
    if defect == "encoder":
        assert ext.read_ext(p, schema)["event_count"] == 1
        _damage(monkeypatch, ext, "encode_ext")
    with pytest.raises(ValueError, match=reason):
        ext.read_ext(p, schema)


def test_raw_decoded_arrays_are_reversible(tmp_path, monkeypatch, signal, frames):  # noqa: F811
    path = tmp_path / "case.omm"
    path.write_bytes(
        struct.pack(">II", 3, 8) + np.repeat([780.0, 805.0, 830.0], 8).astype(">f8").tobytes() + frames.tobytes()
    )
    monkeypatch.setattr(raw_omm, "_decode_header", lambda *_: (signal.header, 0))
    rec = raw_omm.read_raw_omm(path)
    assert rec.records.tobytes() == frames.tobytes()
    _damage(monkeypatch, raw_omm, "reconstruct_record_bytes")
    with pytest.raises(ValueError, match="reconstruction"):
        raw_omm.read_raw_omm(path)


def test_text_byte_alignment_and_empty_rows(tmp_path):
    p = tmp_path / "case.pat"
    p.write_bytes(b"[Sample]\n\n \nA=B\n")
    doc = pat_csv.parse_pat(p)
    assert doc.to_bytes() == p.read_bytes()
    assert doc.parsed["unknown_nonempty_line_indices"] == []
    assert doc.parsed["entries"][0]["line_index"] == 3
    # A BOM emitted for each re-encoded line would invalidate all byte offsets.
    p.write_bytes("A=B\nC=D".encode("utf-16"))
    with pytest.raises(ValueError, match="byte coverage"):
        pat_csv.parse_pat(p, encoding="utf-16")


def test_two_independent_ports_in_one_display_cell():
    # Two squares touching at one corner. Each vertex is pinned by two edges,
    # but transmitters 2 and 3 claim the same location.
    summary = {
        "map_information": {
            "Map1 Column Offset": 1,
            "Map1 Channel": {"shape": [3, 5], "values": [1, 2, 3, 0, 0, 0, 4, 5, 6, 7, 0, 0, 0, 8, 0]},
        },
        "channel_pairs": [
            dict(channel=i, transmit=t, receive=r)
            for i, (t, r) in enumerate([(1, 1), (1, 2), (2, 2), (2, 1), (3, 3), (3, 4), (4, 4), (4, 3)], 1)
        ],
    }
    with pytest.raises(ValueError, match="same inferred display"):
        grid._recover_single_grid(summary)
