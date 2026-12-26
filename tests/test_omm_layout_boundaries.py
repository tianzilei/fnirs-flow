"""Verify interleaved detector grids and big-endian EXT round trips."""

import csv
import struct

import pytest

from fnirs_flow.acquisition._omm import ext_parser as ext
from fnirs_flow.acquisition._omm import recover_grid_layout as grid


def square():
    # Four edges of a 2 by 2 checkerboard. Every port occurs twice.
    return {
        "condition_filename": "fixture.inf", "source_sha256": "fixture",
        "map_information": {"Map1 Column Offset": 1, "Map1 Channel": {"shape": [2, 3], "values": [1, 2, 3, 0, 4, 0]}},
        "channel_pairs": [dict(channel=i, transmit=t, receive=r)
                          for i, (t, r) in enumerate([(1, 1), (1, 2), (2, 2), (2, 1)], 1)],
    }


def test_grid_coordinates_are_relative_and_exported_without_relabeling(tmp_path):
    summary = square()
    result = grid.recover_grid_layout(summary)
    path = tmp_path / "optodes.tsv"
    grid.write_optodes_tsv(result, path)
    with path.open() as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    assert {row["label"]: (int(row["grid_x"]), int(row["grid_y"])) for row in rows} == {
        "T1": (0, 0), "T2": (1, 1), "R1": (0, 1), "R2": (1, 0)}
    assert all(row["units"] == "grid_index" and row["coordinate_frame_id"] == "Map1_local_grid" for row in rows)


@pytest.mark.parametrize("shape,values,reason", [
    ([2, 2], [1, 2, 3, 4], "interleaved"), ([2, 3], [1, 2, 3, 0, 9, 0], "unrecorded"),
    ([2, 3], [1, 2, 3, 0, 1, 0], "more than once"), ([2, 3], [1, 2, 3, 4, 0, 0], "exceeds"),
    ([2, 3], [1, 2, 0, 0, 4, 0], "exactly cover"), ([2, 3], [1, 2, 4, 0, 3, 0], "intersection"),
])
def test_single_map_rejects_ambiguous_edges(shape, values, reason):
    summary = square()
    summary["map_information"]["Map1 Channel"] = dict(shape=shape, values=values)
    with pytest.raises(ValueError, match=reason):
        grid._recover_single_grid(summary)


def test_map_partition_requires_unique_channels_and_ports():
    summary = square()
    summary["channel_pairs"] *= 2
    for method in (grid.recover_grid_layout, grid._recover_single_grid):
        with pytest.raises(ValueError, match="Duplicate"):
            method(summary)
    summary = square()
    info = summary["map_information"]
    info["Map1 Column Offset"] = 0
    with pytest.raises(ValueError, match="Offset"):
        grid.recover_grid_layout(summary)
    info["Map1 Column Offset"] = info["Map2 Column Offset"] = 1
    for values, reason in [([1, 1], "Repeated"), ([9], "Unrecorded"), ([1], "overlap")]:
        info["Map2 Channel"] = dict(values=values)
        with pytest.raises(ValueError, match=reason):
            grid.recover_grid_layout(summary)
    info["Map2 Channel"] = dict(shape=[2, 3], values=[5, 6, 7, 0, 8, 0])
    summary["channel_pairs"] += [dict(row, channel=row["channel"] + 4) for row in square()["channel_pairs"]]
    with pytest.raises(ValueError, match="Hardware port"):
        grid.recover_grid_layout(summary)
    info.pop("Map2 Channel")
    with pytest.raises(ValueError, match="exactly cover"):
        grid.recover_grid_layout(summary)
    info.clear()
    with pytest.raises(ValueError, match="No populated"):
        grid.recover_grid_layout(summary)


def test_ext_arrays_and_repeated_fields_round_trip():
    codec = ext._Codec({})
    field = dict(kind="NumInt16", label="value")
    item = dict(kind="Cluster", children=[field, field])
    desc = dict(kind="Array", rank=2, children=[item])
    raw = struct.pack(">IIhhhh", 2, 1, -3, 18, 5, -7)
    value, offset = codec.decode(raw, desc)
    assert offset == len(raw) and value["shape"] == [2, 1]
    assert value["values"][0] == {"value": -3, "value_1": 18}
    assert codec.encode(value, desc) == raw
    with pytest.raises(ValueError, match="dimensions"):
        codec.encode(dict(value, shape=[1, 1]), desc)
    with pytest.raises(ValueError, match="count"):
        codec.decode(struct.pack(">II", 1001, 1000), desc)
    for kind in ("Unknown", "String", "Path"):
        with pytest.raises(ValueError):
            codec.decode(b"test", dict(kind=kind))
    with pytest.raises(ValueError):
        codec.encode({}, dict(kind="Unknown"))


def test_ext_path_components_and_fixed_container_bounds():
    codec = ext._Codec({})
    desc = dict(kind="Path")
    raw = b"PTH0" + struct.pack(">IHH", 10, 1, 2) + b"\x02ab\x02cd"
    value, offset = codec.decode(raw, desc)
    assert offset == len(raw)
    assert codec.encode(value, desc) == raw
    value["components"][1]["text"] = "xy"
    assert codec.encode(value, desc) == raw[:-2] + b"xy"
    value["components"][1]["text"] *= 128
    with pytest.raises(ValueError, match="255"):
        codec.encode(value, desc)
    for damaged in [raw[:-1], raw[:-3] + b"\x03cd"]:
        with pytest.raises(ValueError, match="PTH0"):
            codec.decode(damaged, desc)
    segment = dict(name="padding", offset=0, bytes=1, raw_hex="00")
    for change, size in [(dict(offset=2), 1), (dict(raw_hex="0000"), 1), ({}, 2)]:
        with pytest.raises(ValueError):
            ext.encode_ext(dict(segments=[{**segment, **change}], file_bytes=size))
