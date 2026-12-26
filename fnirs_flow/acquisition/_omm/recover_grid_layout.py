"""Recover the unique relative optode display grid from the supplied OMM map.

This is a constrained interpretation of the recorded interleaved channel map,
not a free graph embedding. It produces grid indices only, without physical
units or inferred source-detector distances.
"""

import json
from pathlib import Path


def _recover_single_grid(summary):
    """Accept layout_summary(read_full_header(...)) and return relative layout.

    For the observed Column Offset=1 convention, an odd zero-based channel-map
    column c represents a horizontal edge between (r,(c-1)/2) and (r,(c+1)/2).
    An even c represents a vertical edge between (r,c/2) and (r+1,c/2). Each
    channel's recorded T/R pair must occupy that edge's two endpoints. A port's
    position is the intersection of endpoint sets for every incident channel.
    The function requires every port to have one unique candidate and every
    channel to agree with its two assigned ports. No ambiguous solution is used.
    """
    info = summary["map_information"]
    if info["Map1 Column Offset"] != 1:
        raise ValueError("Only the observed Column Offset=1 map convention is verified")
    table = info["Map1 Channel"]
    shape = table["shape"]
    values = table["values"]
    if len(shape) != 2 or len(values) != shape[0] * shape[1] or shape[1] % 2 != 1:
        raise ValueError("Expected the observed interleaved 2D channel map")
    rows, cols = shape
    pairs = {p["channel"]: p for p in summary["channel_pairs"]}
    if len(pairs) != len(summary["channel_pairs"]):
        raise ValueError("Duplicate channel identifiers")
    edges = {}
    candidates = {}
    incidence = {}
    for index, ch in enumerate(values):
        if not ch:
            continue
        if ch not in pairs:
            raise ValueError(f"Map refers to an unrecorded channel: {ch}")
        if ch in edges:
            raise ValueError(f"Channel occurs more than once in map: {ch}")
        row, col = divmod(index, cols)
        if col % 2:
            endpoints = {(row, (col - 1) // 2), (row, (col + 1) // 2)}
            orientation = "horizontal"
        else:
            endpoints = {(row, col // 2), (row + 1, col // 2)}
            orientation = "vertical"
        if any((r < 0 or r >= rows or c < 0 or (c > cols // 2) for r, c in endpoints)):
            raise ValueError(f"Channel edge exceeds the display grid: {ch}")
        edges[ch] = {"points": endpoints, "map_row": row, "map_column": col, "orientation": orientation}
        pair = pairs[ch]
        for kind, port in [("T", pair["transmit"]), ("R", pair["receive"])]:
            key = (kind, port)
            candidates[key] = candidates.get(key, endpoints) & endpoints
            incidence.setdefault(key, []).append(ch)
    if set(edges) != set(pairs):
        raise ValueError("Channel map does not exactly cover active channel pairs")
    ambiguous = {str(key): sorted(v) for key, v in candidates.items() if len(v) != 1}
    if ambiguous:
        raise ValueError("Ports lack a unique endpoint intersection: " + json.dumps(ambiguous))
    positions = {key: next(iter(v)) for key, v in candidates.items()}
    if len(set(positions.values())) != len(positions):
        raise ValueError("Different ports occupy the same inferred display cell")
    channel_edges = []
    for ch, pair in sorted(pairs.items()):
        t = positions["T", pair["transmit"]]
        r = positions["R", pair["receive"]]
        # Each endpoint is in the incident-edge intersection. The uniqueness
        # check above guarantees they occupy both cells of this edge.
        channel_edges.append(
            {
                "channel": ch,
                "transmit": pair["transmit"],
                "receive": pair["receive"],
                "map_row": edges[ch]["map_row"],
                "map_column": edges[ch]["map_column"],
                "orientation": edges[ch]["orientation"],
                "source_grid_xy": [t[1], t[0]],
                "detector_grid_xy": [r[1], r[0]],
            }
        )
    optodes = [
        {
            "kind": kind,
            "port_index": port,
            "label": kind + str(port),
            "grid_x": positions[kind, port][1],
            "grid_y": positions[kind, port][0],
            "incident_channels": sorted(incidence[kind, port]),
            "candidate_count": 1,
        }
        for kind, port in sorted(positions, key=lambda k: (k[0] != "T", k[1]))
    ]
    return {
        "representation": "relative_optode_display_grid",
        "source_sha256": summary["source_sha256"],
        "condition_filename": summary["condition_filename"],
        "coordinate_convention": {
            "index_base": 0,
            "origin": "upper-left display grid cell",
            "x_axis": "rightward grid columns",
            "y_axis": "downward grid rows",
            "z_axis": None,
            "grid_shape_rows_columns": [rows, cols // 2 + 1],
            "coordinate_units": "grid index, not a physical length",
            "physical_length_unit": None,
            "physical_coordinates_recovered": False,
        },
        "method": {
            "channel_map": "Map1 Channel",
            "column_offset": 1,
            "odd_column": "horizontal edge: (r,(c-1)/2) to (r,(c+1)/2)",
            "even_column": "vertical edge: (r,c/2) to (r+1,c/2)",
            "assignment": "intersection of all incident edge endpoint sets per recorded T/R port",
            "rule_evidence": (
                "Recorded channel map and T/R connectivity; recovered positions independentl"
                "y match the embedded holder image. The parity rule is an inferred display c"
                "onvention, not a claimed physical metric."
            ),
        },
        "optodes": optodes,
        "channel_edges": channel_edges,
        "validation": {
            "sources": sum(o["kind"] == "T" for o in optodes),
            "detectors": sum(o["kind"] == "R" for o in optodes),
            "ports": len(optodes),
            "channels": len(channel_edges),
            "all_ports_unique": True,
            "all_channel_endpoint_pairs_match": True,
            "no_free_graph_embedding": True,
        },
        "limitations": [
            "No physical unit, anatomical coordinate frame or source-detector distance is inferred.",
            "Separated display components do not imply physical distances or equal spacing.",
            "Only this supplied interleaved map convention has been verified.",
        ],
    }


def recover_grid_layout(summary):
    """Recover each populated Map independently, preserving original port IDs.

    The original one-Map output remains structurally compatible. Multiple Maps
    yield independent component documents plus flat optode/channel inventories;
    their coordinates are local to each Map. No spacing, translation or common
    physical frame is invented between components. This verified profile
    requires Maps to partition active channels and use disjoint hardware ports.
    """
    info = summary["map_information"]
    pairs = summary["channel_pairs"]
    pair_by_id = {p["channel"]: p for p in pairs}
    if len(pair_by_id) != len(pairs):
        raise ValueError("Duplicate active channel identifiers")
    components = []
    seen_channels = set()
    seen_ports = set()
    for map_index in range(1, 6):
        map_name = f"Map{map_index}"
        key = map_name + " Channel"
        if key not in info:
            continue
        table = info[key]
        ids = [x for x in table["values"] if x]
        if not ids:
            continue
        if len(ids) != len(set(ids)):
            raise ValueError(f"Repeated channels in {map_name}")
        if any(c not in pair_by_id for c in ids):
            raise ValueError(f"Unrecorded channel in {map_name}")
        if set(ids) & seen_channels:
            raise ValueError("Maps overlap in channel identities; unsupported multi-view profile")
        local = dict(summary)
        local["channel_pairs"] = [pair_by_id[c] for c in sorted(ids)]
        local["map_information"] = {"Map1 Column Offset": info[map_name + " Column Offset"], "Map1 Channel": table}
        component = _recover_single_grid(local)
        component["map_name"] = map_name
        component["map_index"] = map_index
        component["coordinate_frame_id"] = map_name + "_local_grid"
        component["method"]["channel_map"] = key
        for optode in component["optodes"]:
            port = (optode["kind"], optode["port_index"])
            if port in seen_ports:
                raise ValueError("Hardware port occurs in multiple Maps; coordinate reconciliation unverified")
            seen_ports.add(port)
            optode["map_name"] = map_name
            optode["map_index"] = map_index
            optode["coordinate_frame_id"] = component["coordinate_frame_id"]
        for edge in component["channel_edges"]:
            edge["map_name"] = map_name
            edge["map_index"] = map_index
            edge["coordinate_frame_id"] = component["coordinate_frame_id"]
        seen_channels.update(ids)
        components.append(component)
    if not components:
        raise ValueError("No populated Map channel layout")
    if seen_channels != set(pair_by_id):
        raise ValueError("Populated Maps do not exactly cover active channel pairs")
    if len(components) == 1:
        result = dict(components[0])
        result["components"] = components
        result["validation"] = dict(result["validation"], components=1, all_active_channels_covered=True)
        return result
    optodes = [o for c in components for o in c["optodes"]]
    edges = [e for c in components for e in c["channel_edges"]]
    return {
        "representation": "independent_relative_optode_display_grids",
        "source_sha256": summary["source_sha256"],
        "condition_filename": summary["condition_filename"],
        "coordinate_convention": {
            "index_base": 0,
            "origin": "upper-left of each Map local display grid",
            "x_axis": "rightward grid columns",
            "y_axis": "downward grid rows",
            "z_axis": None,
            "grid_shape_rows_columns": None,
            "coordinate_units": "grid index, not a physical length",
            "physical_length_unit": None,
            "physical_coordinates_recovered": False,
            "maps_share_coordinate_frame": False,
            "inter_map_spacing": None,
        },
        "components": components,
        "optodes": optodes,
        "channel_edges": edges,
        "validation": {
            "sources": sum(o["kind"] == "T" for o in optodes),
            "detectors": sum(o["kind"] == "R" for o in optodes),
            "ports": len(optodes),
            "channels": len(edges),
            "components": len(components),
            "all_ports_unique": True,
            "all_channel_endpoint_pairs_match": True,
            "all_active_channels_covered": True,
            "map_channel_sets_disjoint": True,
            "map_port_sets_disjoint": True,
            "no_free_graph_embedding": True,
        },
        "limitations": [
            "Coordinates are local to each Map; no shared frame or physical inter-map spacing is inferred.",
            "No physical unit, anatomical coordinate frame or source-detector distance is inferred.",
            "Only the supplied interleaved Column Offset=1 convention is verified.",
        ],
    }


def write_optodes_tsv(document, path):
    lines = ["kind\tport_index\tlabel\tgrid_x\tgrid_y\tunits\tincident_channels\tmap_name\tcoordinate_frame_id"]
    for item in document["optodes"]:
        lines.append(
            "\t".join(
                [
                    item["kind"],
                    str(item["port_index"]),
                    item["label"],
                    str(item["grid_x"]),
                    str(item["grid_y"]),
                    "grid_index",
                    ",".join(map(str, item["incident_channels"])),
                    item.get("map_name", "Map1"),
                    item.get("coordinate_frame_id", "Map1_local_grid"),
                ]
            )
        )
    Path(path).write_text("\n".join(lines) + "\n")
