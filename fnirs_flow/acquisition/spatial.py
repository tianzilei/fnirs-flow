"""NIRS-SPM coordinate registration without MATLAB execution.

The MRI route follows get_channelpos.m: Horn similarity, an existing
normalization's affine component, and projection_CS. It does not estimate
image normalization or apply the nonlinear Tr field from an SPM sn.mat.
"""

from __future__ import annotations

import csv
import json
from copy import deepcopy
from itertools import permutations
from pathlib import Path

import numpy as np

from .signals import file_hash


def _xyz(values, name):
    points = np.asarray(values, dtype=float)
    if points.ndim != 2 or points.shape[1] != 3 or not len(points) or not np.isfinite(points).all():
        raise ValueError(f"SPATIAL_COORDINATES: {name} must be a nonempty finite N by 3 array")
    return points


def _affine(value):
    matrix = np.asarray(value, dtype=float)
    if (
        matrix.shape != (4, 4)
        or not np.isfinite(matrix).all()
        or not np.allclose(matrix[3], [0, 0, 0, 1], rtol=0, atol=1e-10)
        or np.linalg.matrix_rank(matrix[:3, :3]) < 3
    ):
        raise ValueError("SPATIAL_AFFINE: expected a finite, invertible affine 4 by 4 matrix")
    return matrix


def transform_points(points, matrix):
    points = _xyz(points, "points")
    return (np.column_stack([points, np.ones(len(points))]) @ _affine(matrix).T)[:, :3]


def fit_horn(source, target, *, correspondence="matched"):
    """Fit y = s R x + t, retaining the original NIRS-SPM scale estimator.

    Matched rows honor known landmark identities. The explicit legacy mode
    tests permutations in MATLAB perms order and records the chosen mapping.
    """
    source, target = _xyz(source, "digitizer references"), _xyz(target, "MRI references")
    if (
        source.shape != target.shape
        or len(source) < 3
        or np.linalg.matrix_rank(source - source.mean(axis=0)) < 2
        or np.linalg.matrix_rank(target - target.mean(axis=0)) < 2
    ):
        raise ValueError("HORN_REFERENCE_GEOMETRY: at least three corresponding noncollinear points required")
    if correspondence not in {"matched", "nirsspm_permute"}:
        raise ValueError("HORN_CORRESPONDENCE_MODE")
    if correspondence == "nirsspm_permute" and len(source) > 7:
        raise ValueError("HORN_PERMUTATION_LIMIT: use matched named references above seven points")
    candidates = (
        permutations(range(len(source) - 1, -1, -1))
        if correspondence == "nirsspm_permute"
        else [tuple(range(len(source)))]
    )
    cx, cy = source.mean(axis=0), target.mean(axis=0)
    yc = target - cy
    best = None
    for order in candidates:
        xc = source[list(order)] - cx
        covariance = xc.T @ yc
        trace = np.trace(covariance)
        vector = [
            covariance[1, 2] - covariance[2, 1],
            covariance[2, 0] - covariance[0, 2],
            covariance[0, 1] - covariance[1, 0],
        ]
        horn = np.empty((4, 4))
        horn[0, 0], horn[0, 1:], horn[1:, 0] = trace, vector, vector
        horn[1:, 1:] = covariance + covariance.T - trace * np.eye(3)
        w, x, y, z = np.linalg.eigh(horn)[1][:, -1]
        rotation = np.array(
            [
                [w * w + x * x - y * y - z * z, 2 * (x * y - w * z), 2 * (x * z + w * y)],
                [2 * (x * y + w * z), w * w - x * x + y * y - z * z, 2 * (y * z - w * x)],
                [2 * (x * z - w * y), 2 * (y * z + w * x), w * w - x * x - y * y + z * z],
            ]
        )
        scale = float(np.sum(yc * (xc @ rotation.T)) / np.sum(xc**2))
        translation = cy - scale * rotation @ cx
        residuals = scale * source[list(order)] @ rotation.T + translation - target
        squared_error = float(np.sum(residuals**2))
        if best is None or squared_error < best[0]:
            best = squared_error, order, scale, rotation, translation, residuals
    error, order, scale, rotation, translation, residuals = best
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("HORN_SCALE: positive finite similarity scale required")
    matrix = np.eye(4)
    matrix[:3, :3], matrix[:3, 3] = scale * rotation, translation
    return {
        "matrix": matrix.tolist(),
        "rotation": rotation.tolist(),
        "scale": scale,
        "translation_mm": translation.tolist(),
        "rms_mm": float(np.sqrt(error / len(source))),
        "residuals_mm": residuals.tolist(),
        "source_row_for_target_1based": [i + 1 for i in order],
        "correspondence": correspondence,
    }


def load_mri_normalization(path):
    """Read the exact Q chain used by NIRS-SPM, or a declared world-mm affine."""
    source = Path(path)
    if source.suffix.lower() == ".mat":
        from scipy.io import loadmat

        document = loadmat(source, simplify_cells=True)
        try:
            affine = _affine(document["Affine"])
            vf = _affine(document["VF"]["mat"])
            vg_record = document["VG"]
            if not isinstance(vg_record, dict):
                vg_record = np.atleast_1d(vg_record)[0]
            vg = _affine(vg_record["mat"])
        except KeyError as exc:
            raise ValueError("SPM_NORMALIZATION_FIELDS: Affine, VF.mat and VG.mat required") from exc
        matrix = vg @ np.linalg.inv(affine) @ np.linalg.inv(vf)
        metadata = {
            "format": "spm_normalization_mat",
            "chain": "VG.mat @ inv(Affine) @ inv(VF.mat)",
            "scope": "affine_component_as_nirsspm_get_channelpos",
            "nonlinear_parameters_present": bool(np.asarray(document.get("Tr", [])).size),
            "nonlinear_warp_applied": False,
        }
    elif source.suffix.lower() == ".json":
        document = json.loads(source.read_text(encoding="utf-8"))
        if (
            document.get("source_frame") != "mri_world"
            or document.get("target_frame") != "mni"
            or document.get("unit") != "mm"
        ):
            raise ValueError("MRI_TRANSFORM_CONVENTION: declare mri_world to mni, in mm")
        matrix = _affine(document["matrix"])
        metadata = {"format": "declared_world_affine", "nonlinear_warp_applied": False}
    else:
        raise ValueError("MRI_TRANSFORM_FORMAT: expected SPM sn.mat or declared affine JSON")
    return _affine(matrix), {**metadata, "source_sha256": file_hash(source), "matrix": matrix.tolist()}


def _channel_rows(channels):
    rows = deepcopy(channels)
    ids = [row.get("channel_id") for row in rows]
    if (
        not rows
        or any(not isinstance(i, (int, np.integer)) or isinstance(i, (bool, np.bool_)) or i < 1 for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("SPATIAL_CHANNEL_IDS: nonempty unique positive original IDs required")
    for row in rows:
        row["channel_id"] = int(row["channel_id"])
    return rows


def _project(points, reference_dir):
    from fnirs_flow.adapters.nirsspm_projection import NirsspmSurfaceProjector

    if not reference_dir:
        raise ValueError("SPATIAL_REFERENCE_DATA_REQUIRED")
    projector = NirsspmSurfaceProjector.from_reference_dir(reference_dir)
    cortex = projector.project_head_to_cortex(points.tolist())
    folder = projector.reference_dir / "nfri_functions/mat/nfri_mni_estimation"
    files = [folder / f"CrtSrfMNISm{i:04d}.mat" for i in range(1, 18)] + [folder / "BrainSurfEdgeMNI.mat"]
    return cortex, {p.name: file_hash(p) for p in files}


def register_mni(channels, reference_dir="", *, input_stage, template_id, optodes=None, project_to_cortex=True):
    """Direct MNI channel input, or optode midpoints with original pair IDs."""
    if input_stage not in {"mni_head", "mni_cortex"} or not template_id:
        raise ValueError("MNI_IDENTITY_REQUIRED: declare coordinate stage and template ID")
    rows = _channel_rows(channels)
    coordinate_key = "cortex_mni_mm" if input_stage == "mni_cortex" else "head_mni_mm"
    for row in rows:
        if coordinate_key in row:
            row["xyz_mm"] = deepcopy(row[coordinate_key])
    if optodes is not None:
        if input_stage != "mni_head":
            raise ValueError("MNI_OPTODE_STAGE: midpoint construction requires MNI head optodes")
        for row in rows:
            try:
                pair = _xyz([optodes[row["source_id"]], optodes[row["detector_id"]]], "MNI optodes")
            except KeyError as exc:
                raise ValueError(f"MNI_OPTODE_MAPPING_MISSING: {exc}") from exc
            row["xyz_mm"] = pair.mean(axis=0).tolist()
            row["position_method"] = "mni_optode_midpoint"
    points = _xyz([row["xyz_mm"] for row in rows], "MNI channel locations")
    projected = input_stage == "mni_head" and project_to_cortex
    cortex, hashes = _project(points, reference_dir) if projected else (points, {})
    stage = "mni_cortex" if projected or input_stage == "mni_cortex" else "mni_head"
    for i, row in enumerate(rows):
        if input_stage == "mni_head":
            row["head_mni_mm"] = points[i].tolist()
        if stage == "mni_cortex":
            row["cortex_mni_mm"] = cortex[i].tolist()
    return {
        "stage": stage,
        "unit": "mm",
        "input_stage": input_stage,
        "template_id": template_id,
        "method": "direct_mni_with_projection_CS" if projected else "direct_mni_preserved",
        "cortical_projection_applied": projected,
        "reference_sha256": hashes,
        "channels": rows,
    }


def register_mri(
    geometry,
    mri_references,
    mri_to_mni,
    reference_dir,
    *,
    template_id,
    correspondence="matched",
    normalization_metadata=None,
    project_to_cortex=True,
):
    """Digitizer to MRI similarity, existing MRI to MNI affine, then cortex."""
    if (
        geometry.get("stage") != "subject"
        or geometry.get("source_frame") in {None, "unknown", "mni"}
        or geometry.get("unit") != "mm"
        or not template_id
    ):
        raise ValueError("MRI_SUBJECT_IDENTITY_REQUIRED: subject-space mm geometry and template ID required")
    labels = list(geometry["references"])
    if set(labels) != set(mri_references):
        raise ValueError("MRI_REFERENCE_LABEL_MISMATCH: select identical named references in both spaces")
    fit = fit_horn(
        [geometry["references"][label]["xyz_mm"] for label in labels],
        [mri_references[label] for label in labels],
        correspondence=correspondence,
    )
    matrix = _affine(mri_to_mni)
    rows = _channel_rows(geometry["channels"])
    optodes = geometry.get("optodes", {})
    mri_optodes = {}
    if optodes:
        transformed = transform_points(list(optodes.values()), fit["matrix"])
        mri_optodes = dict(zip(optodes, transformed.tolist(), strict=True))
    mri_points = []
    for row in rows:
        if row.get("position_method", "midpoint") == "midpoint":
            try:
                point = _xyz([mri_optodes[row["source_id"]], mri_optodes[row["detector_id"]]], "MRI optodes").mean(0)
            except KeyError as exc:
                raise ValueError("MRI_OPTODE_MAPPING_MISSING") from exc
        else:
            point = transform_points([row["xyz_mm"]], fit["matrix"])[0]
        mri_points.append(point)
    head = transform_points(mri_points, matrix)
    cortex, hashes = _project(head, reference_dir) if project_to_cortex else (None, {})
    for i, row in enumerate(rows):
        row.update(mri_mm=np.asarray(mri_points[i]).tolist(), head_mni_mm=head[i].tolist())
        if cortex is not None:
            row["cortex_mni_mm"] = cortex[i].tolist()
    return {
        "stage": "mni_cortex" if project_to_cortex else "mni_head",
        "unit": "mm",
        "method": "nirsspm_horn_mri_affine_python",
        "template_id": template_id,
        "source_frame": geometry["source_frame"],
        "landmark_labels": labels,
        "horn_fit": fit,
        "normalization": {**(normalization_metadata or {}), "matrix": matrix.tolist(), "nonlinear_warp_applied": False},
        "cortical_projection_applied": bool(project_to_cortex),
        "reference_sha256": hashes,
        "optodes_mri_mm": mri_optodes,
        "channels": rows,
    }


def load_mni_coordinates(path, *, mapping=None, input_unit=""):
    """Load declared MNI JSON, labeled CSV, or ordered Nx3 text plus ID mapping."""
    source = Path(path)
    if source.suffix.lower() == ".json":
        document = json.loads(source.read_text(encoding="utf-8"))
        document = document.get("registration", document)
        if document.get("unit") != "mm" or input_unit not in {"", "mm"}:
            raise ValueError("MNI_UNIT_REQUIRED: MNI coordinate contract uses mm")
    else:
        if input_unit != "mm":
            raise ValueError("MNI_UNIT_REQUIRED: declare mm for a bare coordinate table")
        text = source.read_text(encoding="utf-8-sig")
        if not text.strip():
            raise ValueError("MNI_COORDINATES_EMPTY")
        first = text.splitlines()[0]
        if "," in first and any(key in first.split(",") for key in ("channel_id", "label", "optode_id")):
            reader = csv.DictReader(text.splitlines())
            fields = reader.fieldnames or []
            rows = list(reader)
            if not rows:
                raise ValueError("MNI_COORDINATES_EMPTY")
            if len(set(fields)) != len(fields) or any(None in row or None in row.values() for row in rows):
                raise ValueError("MNI_COORDINATE_COLUMNS_REQUIRED: unique columns and complete records required")
            columns = ("x", "y", "z") if all(a in rows[0] for a in "xyz") else ("mni_x", "mni_y", "mni_z")
            if any(column not in rows[0] for column in columns):
                raise ValueError("MNI_COORDINATE_COLUMNS_REQUIRED")
            if "channel_id" in rows[0]:
                document = {
                    "channels": [
                        {"channel_id": int(row["channel_id"]), "xyz_mm": [float(row[a]) for a in columns]}
                        for row in rows
                    ]
                }
            else:
                labels = [(row.get("optode_id") or row.get("label") or "").strip() for row in rows]
                if not all(labels) or len(set(labels)) != len(labels):
                    raise ValueError("MNI_OPTODE_DUPLICATE")
                document = {
                    "optodes": {
                        label: [float(row[a]) for a in columns] for label, row in zip(labels, rows, strict=True)
                    }
                }
            for field, key in (("coordinate_stage", "stage"), ("template_id", "template_id")):
                values = {row.get(field, "").strip() for row in rows}
                if len(values) > 1:
                    raise ValueError("MNI_IDENTITY_CONFLICT")
                if values != {""}:
                    document[key] = next(iter(values))
        else:
            points = np.loadtxt(source, delimiter="," if "," in first else None, ndmin=2)
            if mapping is None or len(mapping) != len(points):
                raise ValueError("MNI_ORDERED_MAPPING_REQUIRED: supply one original channel ID per input row")
            document = {"channels": [{**row, "xyz_mm": xyz.tolist()} for row, xyz in zip(mapping, points, strict=True)]}
        document["unit"] = "mm"
    if document.get("channels"):
        # A saved registration may contain both projected channels and an
        # optode inventory with subject/head/cortex fields. Its channel stage
        # is authoritative; do not reconstruct these channels from optodes.
        document.pop("optodes", None)
        key = "cortex_mni_mm" if document.get("stage") == "mni_cortex" else "head_mni_mm"
        _xyz([row.get(key, row.get("xyz_mm")) for row in document["channels"]], "MNI channel locations")
    elif "optodes" in document:
        if not mapping:
            raise ValueError("MNI_OPTODE_MAPPING_REQUIRED")
        _xyz(list(document["optodes"].values()), "MNI optodes")
        document["channels"] = mapping
    else:
        raise ValueError("MNI_COORDINATES_EMPTY")
    document["channels"] = _channel_rows(document["channels"])
    document["source_sha256"] = file_hash(source)
    return document


def write_registration(result, directory, *, formats=("json", "csv", "mat")):
    """Export numerical registration results; no fabricated 2D rendered maps."""
    from scipy.io import savemat

    if result.get("stage") not in {"mni_head", "mni_cortex"} or result.get("unit") != "mm":
        raise ValueError("REGISTRATION_EXPORT_STAGE")
    if not formats or set(formats) - {"json", "csv", "mat"} or len(set(formats)) != len(formats):
        raise ValueError("REGISTRATION_EXPORT_FORMATS")
    rows = _channel_rows(result["channels"])
    key = "cortex_mni_mm" if result["stage"] == "mni_cortex" else "head_mni_mm"
    xyz = _xyz([row[key] for row in rows], "registration output")
    out = Path(directory)
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / f"registration.{kind}" for kind in formats] + [out / "channel_mapping.csv"]
    if any(path.exists() for path in paths):
        raise FileExistsError("Registration export already exists")

    def numpy_value(value):
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, np.generic):
            return value.item()
        raise TypeError(f"Unsupported registration metadata: {type(value).__name__}")

    encoded = json.dumps(result, indent=2, allow_nan=False, default=numpy_value)
    if "json" in formats:
        (out / "registration.json").write_text(encoded + "\n", encoding="utf-8")
    if "csv" in formats:
        with (out / "registration.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["channel_id", "label", "mni_x", "mni_y", "mni_z", "coordinate_stage", "template_id"])
            for row, point in zip(rows, xyz, strict=True):
                writer.writerow(
                    [row["channel_id"], f"CH{row['channel_id']:02d}", *point, result["stage"], result["template_id"]]
                )
    if "mat" in formats:
        matrix = np.vstack([xyz.T, np.ones(len(rows))])
        mat_key = "ch_MNI_mm" if result["stage"] == "mni_cortex" else "ch_head_MNI_mm"
        saved = {
            mat_key: matrix,
            "registration": result["method"],
            "coordinate_stage": result["stage"],
            "template_id": result["template_id"],
            "channel_id": [r["channel_id"] for r in rows],
        }
        savemat(out / "registration.mat", {"preproc_info": saved, "registration_metadata_json": encoded})
    with (out / "channel_mapping.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["row_index", "channel_id"])
        writer.writerows((i, row["channel_id"]) for i, row in enumerate(rows, start=1))
    return paths
