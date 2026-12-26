"""Brainstorm format interoperability and physical probe geometry."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path

import numpy as np

from .signals import file_hash
from .spatial import _channel_rows

REFERENCES = (
    "Nz",
    "Iz",
    "AR",
    "AL",
    "Fp1",
    "Fp2",
    "Fz",
    "F3",
    "F4",
    "F7",
    "F8",
    "Cz",
    "C3",
    "C4",
    "T3",
    "T4",
    "Pz",
    "P3",
    "P4",
    "T5",
    "T6",
    "O1",
    "O2",
)
ALIASES = {
    "nasion": "Nz",
    "nas": "Nz",
    "nz": "Nz",
    "inion": "Iz",
    "iz": "Iz",
    "lpa": "AL",
    "al": "AL",
    "rpa": "AR",
    "ar": "AR",
    "left": "AL",
    "right": "AR",
}


def reference_label(label):
    return ALIASES.get(label.casefold(), next((r for r in REFERENCES if r.casefold() == label.casefold()), label))


def read_digitize(path, *, format="auto", source_unit="format", source_frame="unknown"):
    """Read documented Brainstorm POS records, labeled text, or channel MAT."""
    source = Path(path)
    kind = (
        format
        if format != "auto"
        else {".pos": "brainstorm_pos", ".mat": "brainstorm_mat"}.get(source.suffix.lower(), "text")
    )
    points = []

    def add(label, xyz, role):
        xyz = np.asarray(xyz, dtype=float)
        if not str(label or "").strip() or xyz.shape != (3,) or not np.isfinite(xyz).all():
            raise ValueError(f"DIGITIZE_POINT_INVALID: {label}")
        points.append({"label": label, "xyz_original": xyz.tolist(), "role": role})

    if kind == "brainstorm_pos":
        lines = [line.strip() for line in source.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        if not lines:
            raise ValueError("DIGITIZE_EMPTY")
        expected = int(lines.pop(0))
        if expected < 0:
            raise ValueError("BRAINSTORM_POS_COUNT: count must be nonnegative")
        sensor_count = 0
        for line in lines:
            row = re.split(r"[\s,]+", line)
            if len(row) == 5 and row[0].isdigit():
                add(row[1], row[2:], "sensor")
                sensor_count += 1
            elif len(row) in {4, 7}:
                label = row[0]
                role = (
                    "headshape" if label.isdigit() or label.upper() == "EXTRA"
                    else "hpi" if "HPI" in label.upper() or "HLC" in label.upper()
                    else "reference"
                )
                add(label, row[1:4], role)
            elif len(row) == 3:
                add(str(len(points) + 1), row, "headshape")
            else:
                raise ValueError("BRAINSTORM_POS_RECORD: expected indexed sensor, headshape, or named reference")
        # out_channel_pos exports nEEG when electrodes exist; otherwise it
        # exports nHS, including cardinal and HPI points in HeadPoints.
        count = sensor_count if sensor_count else len(points)
        if count != expected:
            raise ValueError("BRAINSTORM_POS_COUNT: point count differs from header")
        format_unit = "cm"  # out_channel_pos.m: Factor=100 from internal metres.
    elif kind == "brainstorm_mat":
        from scipy.io import loadmat

        document = loadmat(source, simplify_cells=True)
        nirs_points = {}

        def add_nirs(label, xyz):
            position = np.asarray(xyz, dtype=float)
            if label in nirs_points:
                if not np.allclose(position, nirs_points[label], atol=1e-9, rtol=0):
                    raise ValueError(f"BRAINSTORM_NIRS_POSITION_CONFLICT: {label}")
                return
            nirs_points[label] = position
            add(label, position, "sensor")

        for sensor in np.atleast_1d(document.get("Channel", [])):
            xyz = np.asarray(sensor["Loc"], dtype=float)
            if xyz.size:
                if xyz.shape != (3,) and (xyz.ndim != 2 or xyz.shape[0] != 3):
                    raise ValueError("BRAINSTORM_CHANNEL_LOCATION_AMBIGUOUS: expected 3 by N positions")
                locations = xyz.reshape(3, -1)
                label = str(sensor["Name"])
                if str(sensor.get("Type", "")).upper() == "NIRS" and locations.shape[1] == 2:
                    pair = re.fullmatch(r"(S\d+)(D\d+)(?:WL[\d.]+|Hb[ORT])?", label, re.IGNORECASE)
                    if pair is None:
                        raise ValueError(f"BRAINSTORM_NIRS_CHANNEL_NAME: cannot identify optodes in {label}")
                    source_label, detector_label = (part.upper() for part in pair.groups())
                    add_nirs(source_label, locations[:, 0])
                    add_nirs(detector_label, locations[:, 1])
                    add_nirs(source_label + detector_label, locations.mean(axis=1))
                elif locations.shape[1] == 1:
                    add(label, locations[:, 0], "sensor")
                else:
                    raise ValueError(f"BRAINSTORM_CHANNEL_LOCATION_AMBIGUOUS: {label}")
        head = document.get("HeadPoints", {})
        if not isinstance(head, dict):
            if np.asarray(head).size:
                raise ValueError("BRAINSTORM_HEADPOINTS_FORMAT: expected a MATLAB struct")
            head = {}
        xyz = np.asarray(head.get("Loc", []), dtype=float)
        if xyz.size:
            if xyz.shape != (3,) and (xyz.ndim != 2 or xyz.shape[0] != 3):
                raise ValueError("BRAINSTORM_HEADPOINTS_FORMAT: expected 3 by N positions")
            labels = np.atleast_1d(head["Label"])
            types = np.atleast_1d(head["Type"])
            for label, role, pos in zip(labels, types, xyz.reshape(3, -1).T, strict=True):
                add(
                    str(label),
                    pos,
                    {"HPI": "hpi", "CARDINAL": "reference", "EXTRA": "headshape"}.get(str(role).upper(), "sensor"),
                )
        scs = document.get("SCS", {})
        if isinstance(scs, dict):
            present = {reference_label(p["label"]) for p in points if p["role"] == "reference"}
            for label in ("NAS", "LPA", "RPA"):
                if label in scs and np.asarray(scs[label]).size and reference_label(label) not in present:
                    add(label, np.asarray(scs[label]).reshape(3), "reference")
        format_unit = "m"
    elif kind == "text":
        text = source.read_text(encoding="utf-8-sig")
        if not text.strip():
            raise ValueError("DIGITIZE_EMPTY")
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;")
        for row in csv.DictReader(text.splitlines(), dialect=dialect):
            add(row["label"], [row[axis] for axis in "xyz"], row.get("role", "sensor"))
        format_unit = None
    else:
        raise ValueError("DIGITIZE_FORMAT_UNSUPPORTED")
    unit = format_unit if source_unit == "format" else source_unit
    if kind in {"brainstorm_pos", "brainstorm_mat"} and source_unit not in {"format", format_unit}:
        raise ValueError("DIGITIZE_UNIT_CONFLICT: documented native Brainstorm format unit differs")
    if unit not in {"m", "cm", "mm"}:
        raise ValueError("DIGITIZE_UNIT_REQUIRED: declare the text coordinate unit")
    if source_frame not in {"device", "brainstorm_scs", "ctf_hpi", "mni", "unknown"}:
        raise ValueError("DIGITIZE_FRAME_UNSUPPORTED")
    for point in points:
        point["xyz_mm"] = (np.asarray(point["xyz_original"]) * {"m": 1000, "cm": 10, "mm": 1}[unit]).tolist()
    if not points:
        raise ValueError("DIGITIZE_EMPTY")
    return {
        "points": points,
        "unit": "mm",
        "source_unit": unit,
        "source_frame": source_frame,
        "source_sha256": file_hash(source),
        "format": kind,
    }


def build_geometry(
    channels,
    points=None,
    *,
    point_mapping_path="",
    reference_labels=None,
    fiducial_convention="",
    distance_source="nominal",
    distance_mm=None,
    distance_table_path="",
    channel_position_method="midpoint",
):
    if distance_source not in {"nominal", "digitized", "table", "unknown"}:
        raise ValueError("DISTANCE_SOURCE_UNSUPPORTED")
    if channel_position_method not in {"midpoint", "digitized"}:
        raise ValueError("CHANNEL_POSITION_METHOD_UNSUPPORTED")
    channels = _channel_rows(channels)
    pointset = points or {"points": [], "source_frame": "unknown"}
    if pointset.get("unit", "mm") != "mm":
        raise ValueError("GEOMETRY_UNIT_REQUIRED: convert points to mm before constructing geometry")
    if pointset["source_frame"] == "mni":
        raise ValueError("GEOMETRY_SUBJECT_FRAME_REQUIRED: physical geometry cannot be inferred from MNI points")
    mappings = {}
    if point_mapping_path:
        with Path(point_mapping_path).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                label = (row.get("label") or "").strip()
                optode = (row.get("optode_id") or "").strip()
                if not label or not optode or label in mappings:
                    raise ValueError("GEOMETRY_POINT_MAPPING: nonempty IDs and unique labels required")
                mappings[label] = optode
    optode_ids = {c[k] for c in channels for k in ("source_id", "detector_id")}
    by_optode = {}
    references = defaultdict(list)
    direct_channels = {}
    selected_refs = {reference_label(label) for label in (reference_labels or ["Nz", "Iz", "AL", "AR", "Cz"])}
    for point in pointset["points"]:
        label = mappings.get(point["label"], point["label"])
        if point["role"] == "hpi":
            continue
        xyz = np.asarray(point["xyz_mm"], dtype=float)
        if xyz.shape != (3,) or not np.isfinite(xyz).all():
            raise ValueError(f"DIGITIZE_POINT_INVALID: {label}")
        if label in optode_ids and point["role"] != "reference":
            if label in by_optode:
                raise ValueError(f"GEOMETRY_DUPLICATE_OPTODE: {label}")
            by_optode[label] = xyz.tolist()
        elif label.upper().startswith("CH") and point["role"] != "headshape":
            if label in direct_channels:
                raise ValueError(f"GEOMETRY_DUPLICATE_CHANNEL: {label}")
            direct_channels[label] = xyz.tolist()
        elif reference_label(label) in selected_refs and point["role"] != "headshape":
            references[reference_label(label)].append(xyz.tolist())
    if references and not fiducial_convention:
        raise ValueError("FIDUCIAL_CONVENTION_REQUIRED: record the anatomical landmark convention")
    distances = {}
    if distance_source == "table":
        with Path(distance_table_path).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                key = int(row["channel_id"])
                if key in distances:
                    raise ValueError("DISTANCE_TABLE_DUPLICATE_ID")
                distances[key] = float(row["distance_mm"])
    rows = []
    for channel in channels:
        s, d = (by_optode.get(channel[k]) for k in ("source_id", "detector_id"))
        measured = float(np.linalg.norm(np.array(s) - d)) if s is not None and d is not None else None
        chosen = (
            measured
            if distance_source == "digitized"
            else (distance_mm if distance_source == "nominal" else distances.get(channel["channel_id"]))
        )
        if distance_source != "unknown" and (chosen is None or not np.isfinite(chosen) or chosen <= 0):
            raise ValueError(f"DISTANCE_REQUIRED: {channel['channel_id']}")
        xyz = None
        if channel_position_method == "digitized":
            xyz = direct_channels.get(f"CH{channel['channel_id']:02d}")
            if xyz is None:
                raise ValueError(f"CHANNEL_POSITION_MISSING: {channel['channel_id']}")
        elif measured is not None:
            xyz = ((np.array(s) + d) / 2).tolist()
        rows.append(
            {
                **channel,
                "distance_mm": None if distance_source == "unknown" else float(chosen),
                "measured_distance_mm": measured,
                "nominal_distance_mm": distance_mm,
                "xyz_mm": xyz,
                "position_method": channel_position_method,
            }
        )
    return {
        "channels": rows,
        "optodes": by_optode,
        "references": {
            label: {
                "xyz_mm": np.mean(values, axis=0).tolist(),
                "samples_mm": values,
                "sd_mm": np.std(values, axis=0, ddof=1).tolist() if len(values) > 1 else None,
            }
            for label, values in references.items()
        },
        "source_frame": pointset["source_frame"],
        "unit": "mm",
        "stage": "subject",
        "distance_source": distance_source,
        "fiducial_convention": fiducial_convention,
        "point_source_sha256": pointset.get("source_sha256"),
        "mapping_sha256": file_hash(point_mapping_path) if point_mapping_path else None,
        "distance_table_sha256": file_hash(distance_table_path) if distance_table_path else None,
    }


def export_nfri_inputs(geometry, outdir):
    if any(channel["xyz_mm"] is None for channel in geometry["channels"]):
        raise ValueError("NFRI_CHANNEL_POSITION_MISSING")
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    if any((out / name).exists() for name in ("origin.csv", "others.csv")):
        raise FileExistsError("NFRI exchange files already exist")
    with (out / "origin.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Label", "X", "Y", "Z"])
        for label in REFERENCES:
            writer.writerow([label, *geometry["references"].get(label, {}).get("xyz_mm", ["", "", ""])])
    aliases = []
    with (out / "others.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        for label, xyz in geometry["optodes"].items():
            writer.writerow([label, *xyz])
        for index, channel in enumerate(geometry["channels"], start=1):
            label = f"CH{index:02d}"
            writer.writerow([label, *channel["xyz_mm"]])
            aliases.append({"export_label": label, "channel_id": channel["channel_id"]})
    return aliases


def pathlength_factors(
    wavelengths, *, mode="manual", values=None, factor_kind="DPF", source="", age_years=None, region=""
):
    waves = np.asarray(wavelengths, dtype=float)
    if not source or factor_kind not in {"DPF", "PPF"}:
        raise ValueError("PATH_FACTOR_SOURCE_REQUIRED")
    if (waves.ndim != 1 or not waves.size or not np.isfinite(waves).all()
            or np.any(waves <= 0) or len(np.unique(waves)) != len(waves)):
        raise ValueError("PATH_FACTOR_WAVELENGTHS: unique positive finite wavelengths required")
    if mode == "scholkmann_wolf_frontal":
        if (
            age_years is None
            or isinstance(age_years, (bool, np.bool_))
            or not np.isfinite(age_years)
            or not 0 <= age_years <= 50
            or region not in {"frontal", "frontotemporal"}
            or factor_kind != "DPF"
            or not ((waves >= 690) & (waves <= 832)).all()
        ):
            raise ValueError("DPF_MODEL_APPLICABILITY: explicit age, region and supported wavelengths required")
        factors = 223.3 + 0.05624 * age_years**0.8493 - 5.723e-7 * waves**3 + 0.001245 * waves**2 - 0.9025 * waves
    elif mode == "manual":
        if any(isinstance(v, (bool, np.bool_)) for v in np.asarray(values, dtype=object).flat):
            raise ValueError("PATH_FACTOR_VALUES: boolean path factors are invalid")
        factors = np.atleast_1d(np.asarray(values, dtype=float))
        if factors.shape == (1,):
            factors = np.repeat(factors, len(waves))
    else:
        raise ValueError("PATH_FACTOR_MODEL_UNSUPPORTED")
    if factors.shape != waves.shape or not np.isfinite(factors).all() or np.any(factors <= 0):
        raise ValueError("PATH_FACTOR_VALUES: positive finite value for every wavelength required")
    return {
        "wavelengths_nm": waves.tolist(),
        "values": factors.tolist(),
        "kind": factor_kind,
        "source": source,
        "model": mode,
        "age_years": age_years,
        "region": region,
    }
