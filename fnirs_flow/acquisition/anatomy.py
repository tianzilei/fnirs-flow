"""NFRI spherical atlas overlap for already registered cortical channels.

The separately supplied XYZABLT point table and label dictionaries are the
NIRS-SPM v4 r1 reference data. Fractions describe atlas-point overlap within
a sphere, rather than a probability model for registration error.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np

from .reference_data import resolve_nirsspm_reference_dir
from .signals import file_hash
from .spatial import _channel_rows, _xyz

# Zero-based XYZABLT columns; label IDs in the MAT data are one-based.
ATLASES = {
    "aal": (3, "label_a"),
    "brodmann_mricro": (4, "label_b"),
    "lpba40": (5, "label_l"),
    "brodmann_talairach": (6, "label_b"),
}


def label_channels(registration, reference_dir, *, atlases, radius_mm):
    """Return every atlas label/count/fraction in an explicitly chosen sphere.

    Channel identity and cortical MNI coordinates are required. Reference
    points on the sphere boundary are included, as in NFRI SphPoints.m.
    An empty sphere remains unassigned; no nearest-label fallback is used.
    """
    from scipy.io import loadmat

    if registration.get("stage") != "mni_cortex" or registration.get("unit") != "mm":
        raise ValueError("ANATOMY_CORTEX_MM_REQUIRED")
    if not isinstance(registration.get("template_id"), str) or not registration["template_id"].strip():
        raise ValueError("ANATOMY_TEMPLATE_REQUIRED")
    if isinstance(atlases, str) or not atlases or any(name not in ATLASES for name in atlases):
        raise ValueError("ANATOMY_ATLAS_REQUIRED: choose explicit supported atlas names")
    if len(set(atlases)) != len(atlases):
        raise ValueError("ANATOMY_ATLAS_DUPLICATE")
    if isinstance(radius_mm, (bool, np.bool_)) or radius_mm is None:
        raise ValueError("ANATOMY_RADIUS_REQUIRED: supply a finite nonnegative radius in mm")
    radius = float(radius_mm)
    if not np.isfinite(radius) or radius < 0:
        raise ValueError("ANATOMY_RADIUS_REQUIRED: supply a finite nonnegative radius in mm")
    channels = _channel_rows(registration.get("channels", []))
    if any(row.get("cortex_mni_mm") is None for row in channels):
        raise ValueError("ANATOMY_CORTICAL_POSITION_REQUIRED")
    coordinates = _xyz([row.get("cortex_mni_mm") for row in channels], "cortical MNI channels")
    if not reference_dir:
        raise ValueError("ANATOMY_REFERENCE_DATA_REQUIRED")
    matdir = resolve_nirsspm_reference_dir(reference_dir) / "nfri_functions" / "mat"
    point_path = matdir / "XYZABLT.mat"
    table = np.asarray(loadmat(point_path)["XYZABLT"], dtype=float)
    if table.ndim != 2 or table.shape[1] != 7 or not len(table) or not np.isfinite(table).all():
        raise ValueError("ANATOMY_REFERENCE_TABLE: expected finite XYZABLT Nx7 table")
    reference_hashes = {point_path.name: file_hash(point_path)}
    dictionaries = {}
    for name in atlases:
        column, variable = ATLASES[name]
        path = matdir / f"{variable}.mat"
        labels = np.asarray(loadmat(path, simplify_cells=True)[variable], dtype=object).reshape(-1)
        ids = table[:, column]
        if np.any(ids != np.floor(ids)) or np.any(ids < 1) or np.any(ids > len(labels)):
            raise ValueError("ANATOMY_REFERENCE_LABEL_ID: IDs must index the one-based label dictionary")
        used = np.unique(ids).astype(int)
        if any(not isinstance(labels[i - 1], str) or not labels[i - 1].strip() for i in used):
            raise ValueError("ANATOMY_REFERENCE_LABEL_EMPTY")
        dictionaries[name] = labels
        reference_hashes[path.name] = file_hash(path)

    results = []
    for channel, point in zip(channels, coordinates, strict=True):
        # The explicit Euclidean comparison preserves MATLAB's <= boundary.
        mask = np.sqrt(np.sum((table[:, :3] - point) ** 2, axis=1)) <= radius
        total = int(mask.sum())
        overlaps = {}
        for name in atlases:
            ids, counts = np.unique(table[mask, ATLASES[name][0]].astype(int), return_counts=True)
            overlaps[name] = [
                {
                    "label_id": int(label_id),
                    "label": str(dictionaries[name][label_id - 1]),
                    "point_count": int(count),
                    "fraction": float(count / total),
                }
                for label_id, count in zip(ids, counts, strict=True)
            ]
        results.append(
            {
                "channel_id": channel["channel_id"],
                "cortex_mni_mm": point.tolist(),
                "sample_count": total,
                "status": "assigned" if total else "unassigned",
                "atlases": overlaps,
            }
        )
    return {
        "type": "AnatomicalLabelResult",
        "method": "nfri_spherical_point_overlap_python",
        "coordinate_stage": "mni_cortex",
        "unit": "mm",
        "template_id": registration["template_id"],
        "atlas_reference_id": "NIRS-SPM_v4_r1_XYZABLT",
        "registration_method": registration.get("method"),
        "radius_mm": radius,
        "atlases": list(atlases),
        "fraction_definition": "label point count / all reference points within radius (boundary included)",
        "reference_sha256": reference_hashes,
        "channels": results,
    }


def write_anatomical_labels(result, output_dir):
    """Write complete JSON plus a tidy CSV, preserving unassigned channels."""
    out = Path(output_dir)
    paths = [out / "anatomical_labels.json", out / "anatomical_labels.csv"]
    if any(path.exists() for path in paths):
        raise ValueError("ANATOMY_OUTPUT_EXISTS")
    out.mkdir(parents=True, exist_ok=True)
    paths[0].write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    fields = [
        "channel_id",
        "mni_x",
        "mni_y",
        "mni_z",
        "template_id",
        "atlas_reference_id",
        "radius_mm",
        "atlas",
        "status",
        "sample_count",
        "label_id",
        "label",
        "point_count",
        "fraction",
    ]
    with paths[1].open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for channel in result["channels"]:
            for atlas, labels in channel["atlases"].items():
                common = {
                    "channel_id": channel["channel_id"],
                    **dict(zip(["mni_x", "mni_y", "mni_z"], channel["cortex_mni_mm"], strict=True)),
                    "template_id": result["template_id"],
                    "atlas_reference_id": result["atlas_reference_id"],
                    "radius_mm": result["radius_mm"],
                    "atlas": atlas,
                    "status": channel["status"],
                    "sample_count": channel["sample_count"],
                }
                for label in labels or [{}]:
                    writer.writerow({**common, **label})
    return paths
