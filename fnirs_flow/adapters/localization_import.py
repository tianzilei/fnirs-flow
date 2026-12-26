"""Import prepared localization projection CSV files as executable artifacts."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_STATUS_ALLOWLIST = {"matched", "complete_ready_to_use"}
DEFAULT_ACCURACY_CAVEAT = "not_claimed_to_reproduce_nirsspm_accuracy"

COORDINATE_COLUMN_CANDIDATES = [
    ("adjusted_projected_mni_x", "adjusted_projected_mni_y", "adjusted_projected_mni_z"),
    ("actual_projected_mni_x", "actual_projected_mni_y", "actual_projected_mni_z"),
    ("projected_mni_x", "projected_mni_y", "projected_mni_z"),
    ("mni_x", "mni_y", "mni_z"),
    ("x", "y", "z"),
]

LABEL_COLUMN_CANDIDATES = [
    "channel",
    "channel_name",
    "projection_label",
    "optode_name",
    "raw_label",
    "label",
    "name",
]

INDEX_COLUMN_CANDIDATES = ["point_index", "raw_index", "channel_index", "index"]


def import_projection_coordinate_csv(
    source_path: str | Path,
    output_dir: str | Path,
    *,
    base_dir: str | Path | None = None,
    atom_id: str = "localization_projection_import",
    coordinate_set_id: str = "",
    coordinate_columns: dict[str, str] | None = None,
    label_column: str = "",
    include_match_statuses: list[str] | None = None,
    accuracy_caveat: str = DEFAULT_ACCURACY_CAVEAT,
    method_id: str = "localization_projection_import",
    coordinate_stage: str = "unknown",
    template_id: str = "",
    channel_mapping_path: str | Path = "",
) -> dict[str, Any]:
    """Validate and standardize a prepared MNI projection coordinate CSV.

    This imports already prepared coordinate tables. It does not implement
    NIRS-SPM/NFRI spatial registration or claim NIRS-SPM-equivalent precision.
    """
    source = _resolve_source_path(source_path, base_dir)
    if not source.exists():
        raise FileNotFoundError(f"Projection coordinate CSV not found: {source}")
    if channel_mapping_path:
        channel_mapping_path = _resolve_source_path(channel_mapping_path, base_dir)
    rows, source_metadata = _read_coordinate_source(source, coordinate_stage, template_id, channel_mapping_path)
    coordinate_stage = source_metadata.get("stage", coordinate_stage)
    template_id = source_metadata.get("template_id", template_id)
    if coordinate_stage not in {"unknown", "mni_head", "mni_cortex"}:
        raise ValueError("LOCALIZATION_COORDINATE_STAGE_INVALID")
    if not rows:
        raise ValueError(f"Projection coordinate CSV has no data rows: {source}")

    headers = set(rows[0].keys())
    selected_coordinate_columns = _select_coordinate_columns(headers, coordinate_columns)
    selected_label_column = _select_first_existing(headers, [label_column] if label_column else LABEL_COLUMN_CANDIDATES)
    selected_index_column = _select_first_existing(headers, INDEX_COLUMN_CANDIDATES)
    status_allowlist = set(include_match_statuses or DEFAULT_STATUS_ALLOWLIST)
    source_stat = source.stat()
    coordinate_set = coordinate_set_id or _first_nonempty(rows, "group_id") or source.stem

    normalized_rows: list[dict[str, Any]] = []
    skipped_missing_mni = 0
    skipped_status = 0
    for source_row_index, row in enumerate(rows, start=1):
        if "match_status" in row and status_allowlist:
            status = str(row.get("match_status", "")).strip()
            if status and status not in status_allowlist:
                skipped_status += 1
                continue

        x_value = _parse_float(row.get(selected_coordinate_columns[0], ""))
        y_value = _parse_float(row.get(selected_coordinate_columns[1], ""))
        z_value = _parse_float(row.get(selected_coordinate_columns[2], ""))
        if x_value is None or y_value is None or z_value is None:
            skipped_missing_mni += 1
            continue

        label = str(row.get(selected_label_column, "")).strip() if selected_label_column else ""
        point_type = _infer_point_type(row, label)
        normalized_rows.append(
            {
                "coordinate_set_id": coordinate_set,
                "row_index": len(normalized_rows) + 1,
                "source_row_index": source_row_index,
                "point_type": point_type,
                "label": label,
                "mni_x": x_value,
                "mni_y": y_value,
                "mni_z": z_value,
                "coordinate_columns": ";".join(selected_coordinate_columns),
                "group_id": str(row.get("group_id", "")).strip(),
                "canonical_file": str(row.get("canonical_file", "")).strip(),
                "source_point_index": str(row.get(selected_index_column, "")).strip() if selected_index_column else "",
                "coordinate_method": str(row.get("coordinate_method", "")).strip(),
                "match_status": str(row.get("match_status", "")).strip(),
                "accuracy_caveat": str(row.get("accuracy_caveat", "")).strip() or accuracy_caveat,
                "source_file_size": source_stat.st_size,
                "coordinate_stage": row.get("coordinate_stage") or coordinate_stage,
                "template_id": row.get("template_id") or template_id,
                "channel_id": row.get("channel_id", ""),
                **{key: row[key] for key in ("head_sd_mm", "cortex_sd_mm") if key in row},
            }
        )

    if not normalized_rows:
        raise ValueError(
            f"Projection coordinate CSV did not contain usable MNI rows with columns {selected_coordinate_columns}"
        )

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    csv_path, json_path, manifest_path = _claim_output_paths(output_path, coordinate_set, source)

    _atomic_write_rows(csv_path, normalized_rows)
    point_type_counts = dict(Counter(str(row["point_type"]) for row in normalized_rows))
    manifest = {
        "type": "ProjectedMNIChannels",
        "coordinate_set_id": coordinate_set,
        "atom_id": atom_id,
        "method_id": method_id,
        "source_file": str(source),
        "source_file_size": source_stat.st_size,
        "source_file_modified": source_stat.st_mtime_ns,
        "source_rows": len(rows),
        "imported_rows": len(normalized_rows),
        "skipped_missing_mni": skipped_missing_mni,
        "skipped_status": skipped_status,
        "coordinate_columns": list(selected_coordinate_columns),
        "label_column": selected_label_column,
        "index_column": selected_index_column,
        "point_type_counts": point_type_counts,
        "accuracy_caveat": accuracy_caveat,
        "not_nirsspm_equivalent": True,
        "coordinate_stage": coordinate_stage,
        "template_id": template_id,
        "source_registration": source_metadata,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "artifacts": {
            "standardized_csv": str(csv_path),
            "standardized_json": str(json_path),
            "manifest": str(manifest_path),
        },
    }
    _atomic_write_text(
        json_path,
        json.dumps({**manifest, "rows": normalized_rows}, indent=2, ensure_ascii=False),
    )
    _atomic_write_text(manifest_path, json.dumps(manifest, indent=2, ensure_ascii=False))

    warnings = []
    if skipped_missing_mni:
        warnings.append(f"Skipped {skipped_missing_mni} rows without complete MNI coordinates")
    if skipped_status:
        warnings.append(f"Skipped {skipped_status} rows outside allowed match_status values")

    return {
        "output": {**manifest, "rows": normalized_rows},
        "output_handles": {
            "type": "ProjectedMNIChannels",
            "coordinate_set_id": coordinate_set,
            "rows": len(normalized_rows),
            "channels": point_type_counts.get("channel", 0),
            "optodes": point_type_counts.get("optode", 0),
            "fiducials": point_type_counts.get("fiducial", 0),
            "standardized_csv": str(csv_path),
            "standardized_json": str(json_path),
            "manifest": str(manifest_path),
            "accuracy_caveat": accuracy_caveat,
            "not_nirsspm_equivalent": True,
            "coordinate_stage": coordinate_stage,
            "template_id": template_id,
        },
        "artifact_paths": [csv_path, json_path, manifest_path],
        "warnings": warnings,
        "provenance": {
            "source_file": str(source),
            "source_file_size": source_stat.st_size,
            "source_file_modified": source_stat.st_mtime_ns,
            "coordinate_columns": list(selected_coordinate_columns),
            "method_id": method_id,
            "accuracy_caveat": accuracy_caveat,
        },
    }


def _resolve_source_path(source_path: str | Path, base_dir: str | Path | None) -> Path:
    source = Path(source_path)
    if source.is_absolute():
        return source
    if base_dir is not None:
        return Path(base_dir) / source
    return source


def _read_coordinate_source(source, stage, template_id, channel_mapping_path):
    """Preserve native registration identity; MAT rows need an explicit ID map."""
    if source.suffix.lower() == ".csv":
        rows = _read_csv_rows(source)
        metadata = {}
        for key, supplied in (("coordinate_stage", stage), ("template_id", template_id)):
            values = {row[key] for row in rows if row.get(key) and row[key] != "unknown"}
            if len(values) > 1 or (supplied not in {"", "unknown"} and values and supplied not in values):
                raise ValueError(f"LOCALIZATION_IDENTITY_CONFLICT: {key}")
            if values:
                metadata["stage" if key == "coordinate_stage" else key] = next(iter(values))
        return rows, metadata
    if source.suffix.lower() == ".json":
        document = json.loads(source.read_text(encoding="utf-8"))
        document = document.get("registration", document)
        # Legacy registration JSON lacked unit; an explicit conflicting unit
        # is never compatible with the *_mni_mm coordinate fields.
        if "unit" in document and document["unit"] != "mm":
            raise ValueError("LOCALIZATION_UNIT_CONFLICT: registration coordinates must be in mm")
        if document.get("stage") not in {"mni_head", "mni_cortex"}:
            raise ValueError("LOCALIZATION_JSON_STAGE_REQUIRED")
        if not document.get("template_id"):
            raise ValueError("LOCALIZATION_TEMPLATE_REQUIRED")
        if stage not in {"unknown", document["stage"]} or template_id not in {"", document["template_id"]}:
            raise ValueError("LOCALIZATION_IDENTITY_CONFLICT: configured stage/template differs from saved result")
        key = "cortex_mni_mm" if document["stage"] == "mni_cortex" else "head_mni_mm"
        rows = []
        seen = set()
        for channel in document["channels"]:
            channel_id = channel["channel_id"]
            if type(channel_id) is not int or channel_id < 1 or channel_id in seen:
                raise ValueError("LOCALIZATION_JSON_CHANNEL_ID_INVALID")
            seen.add(channel_id)
            xyz = channel[key]
            if not isinstance(xyz, list) or len(xyz) != 3 or any(_parse_float(v) is None for v in xyz):
                raise ValueError("LOCALIZATION_JSON_COORDINATES_INVALID")
            rows.append(
                {
                    **channel,
                    "label": f"CH{channel['channel_id']:02d}",
                    "point_type": "channel",
                    **dict(zip(("mni_x", "mni_y", "mni_z"), xyz, strict=True)),
                }
            )
        return rows, {k: v for k, v in document.items() if k != "channels"}
    if source.suffix.lower() == ".mat":
        import numpy as np
        from scipy.io import loadmat

        if not template_id or not channel_mapping_path:
            raise ValueError("LOCALIZATION_MAT_IDENTITY_REQUIRED: provide template_id and channel_mapping_path")
        if stage not in {"unknown", "mni_cortex"}:
            raise ValueError("LOCALIZATION_MAT_STAGE: preproc_info.ch_MNI_mm is cortical MNI")
        saved = loadmat(source, simplify_cells=True)["preproc_info"]
        if saved.get("template_id") and saved["template_id"] != template_id:
            raise ValueError("LOCALIZATION_IDENTITY_CONFLICT: template differs from saved MAT")
        if saved.get("coordinate_stage", "mni_cortex") != "mni_cortex":
            raise ValueError("LOCALIZATION_IDENTITY_CONFLICT: saved MAT stage is not cortical MNI")
        if np.iscomplexobj(saved["ch_MNI_mm"]):
            raise ValueError("LOCALIZATION_MAT_COORDINATES_INVALID")
        coordinates = np.asarray(saved["ch_MNI_mm"], float)
        if coordinates.ndim == 1:
            coordinates = coordinates[:, None]
        if (coordinates.ndim != 2 or coordinates.shape[0] != 4 or not coordinates.size
                or not np.isfinite(coordinates).all() or not np.allclose(coordinates[3], 1, atol=1e-12, rtol=0)):
            raise ValueError("LOCALIZATION_MAT_COORDINATES_INVALID")
        mappings = _read_csv_rows(Path(channel_mapping_path))
        indexes = [int(row["row_index"]) for row in mappings]
        ids = [int(row["channel_id"]) for row in mappings]
        if (
            sorted(indexes) != list(range(1, coordinates.shape[1] + 1))
            or len(set(ids)) != len(ids)
            or any(i < 1 for i in ids)
        ):
            raise ValueError("LOCALIZATION_MAT_MAPPING_MISMATCH")
        if "channel_id" in saved:
            if np.iscomplexobj(saved["channel_id"]):
                raise ValueError("LOCALIZATION_MAT_MAPPING_MISMATCH")
            saved_ids = np.asarray(saved["channel_id"], dtype=float).reshape(-1)
            if (
                saved_ids.shape != (coordinates.shape[1],)
                or not np.isfinite(saved_ids).all()
                or np.any(saved_ids != np.floor(saved_ids))
                or np.any(saved_ids < 1)
                or len(np.unique(saved_ids)) != len(saved_ids)
            ):
                raise ValueError("LOCALIZATION_MAT_MAPPING_MISMATCH: invalid saved channel IDs")
            if any(saved_ids[index - 1] != channel_id for index, channel_id in zip(indexes, ids, strict=True)):
                raise ValueError("LOCALIZATION_IDENTITY_CONFLICT: mapping differs from saved MAT channel IDs")
        rows = [
            {
                "label": f"CH{int(row['channel_id']):02d}",
                "channel_id": int(row["channel_id"]),
                "point_type": "channel",
                **dict(
                    zip(("mni_x", "mni_y", "mni_z"), coordinates[:3, int(row["row_index"]) - 1].tolist(), strict=True)
                ),
            }
            for row in mappings
        ]
        return rows, {
            "stage": "mni_cortex",
            "template_id": template_id,
            "registration": str(saved.get("registration", "")),
        }
    raise ValueError("LOCALIZATION_FORMAT: expected CSV, registration JSON, or native NIRS-SPM MAT")


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError(f"Projection coordinate CSV has no header: {path}")
        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError("Duplicate coordinate column")
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError("Coordinate row does not match column count")
        if any(row.get("unit", "").strip().casefold() not in {"", "mm"} for row in rows):
            raise ValueError("Expected coordinates in mm")
        return rows


def _select_coordinate_columns(
    headers: set[str],
    coordinate_columns: dict[str, str] | None,
) -> tuple[str, str, str]:
    if coordinate_columns:
        selected = (
            str(coordinate_columns.get("x", "")),
            str(coordinate_columns.get("y", "")),
            str(coordinate_columns.get("z", "")),
        )
        if len(set(selected)) != 3 or not all(selected):
            raise ValueError("Expected three distinct coordinate columns")
        missing = [column for column in selected if column not in headers]
        if missing:
            raise ValueError(f"Configured coordinate columns not found: {missing}")
        return selected

    for candidate in COORDINATE_COLUMN_CANDIDATES:
        if all(column in headers for column in candidate):
            return candidate
    raise ValueError(
        f"Projection coordinate CSV is missing recognized MNI coordinate columns. Tried: {COORDINATE_COLUMN_CANDIDATES}"
    )


def _select_first_existing(headers: set[str], candidates: list[str]) -> str:
    for candidate in candidates:
        if candidate and candidate in headers:
            return candidate
    return ""


def _first_nonempty(rows: list[dict[str, str]], column: str) -> str:
    for row in rows:
        value = str(row.get(column, "")).strip()
        if value:
            return value
    return ""


def _parse_float(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
        return parsed if math.isfinite(parsed) else None
    except ValueError:
        return None


def _infer_point_type(row: dict[str, str], label: str) -> str:
    kind = str(row.get("projection_kind", "")).lower()
    label_lower = label.lower()
    if "fiducial" in kind or "reference" in kind or label_lower in {"nz", "iz", "ar", "al", "nasion", "inion"}:
        return "fiducial"
    if (
        label_lower.startswith("nz")
        or label_lower.startswith("iz")
        or label_lower.startswith("ar")
        or label_lower.startswith("al")
    ):
        return "fiducial"
    if "channel" in kind or re.match(r"^ch\d+", label_lower):
        return "channel"
    return "optode"


def _artifact_paths(output_path: Path, stem: str) -> tuple[Path, Path, Path]:
    return (
        output_path / f"{stem}_projected_mni_channels.csv",
        output_path / f"{stem}_projected_mni_channels.json",
        output_path / f"{stem}_projection_import_manifest.json",
    )


def _claim_output_paths(output_path: Path, coordinate_set: str, source: Path) -> tuple[Path, Path, Path]:
    """Return output paths that cannot silently overwrite another source.

    Downstream group runs share one ``derivatives/localization`` directory and
    often pass the same ``group_id``/``coordinate_set_id`` for every subject.
    The first import keeps the historical names; a later import that would
    collide is disambiguated with the source file stem and a content digest.
    If even that name exists, the import fails instead of overwriting.
    """
    stem = _safe_stem(coordinate_set)
    paths = _artifact_paths(output_path, stem)
    if not any(path.exists() for path in paths):
        return paths

    digest = _file_digest(source)[:8]
    stem = _safe_stem(f"{stem}_{source.stem}_{digest}")
    paths = _artifact_paths(output_path, stem)
    if any(path.exists() for path in paths):
        raise FileExistsError(
            "LOCALIZATION_OUTPUT_CONFLICT: refusing to overwrite existing projection artifacts "
            f"for coordinate set {coordinate_set!r}: {paths[0]}. Set a unique coordinate_set_id "
            "or remove the stale artifacts."
        )
    return paths


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text to a temporary file in the same directory, then replace."""
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _atomic_write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = list(dict.fromkeys(key for row in rows for key in row))
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _safe_stem(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return safe.strip("._") or "projected_mni_channels"
