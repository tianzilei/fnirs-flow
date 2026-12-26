"""Stable artifact representations and finite result-table persistence."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Protocol

import numpy as np

from fnirs_flow.execution.artifacts import ArtifactRecord
from fnirs_flow.execution.models import AtomExecutionResult, RunExecutionResult
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.portability import portable_json_value
from fnirs_flow.infrastructure.scientific_paths import scientific_filenames
from fnirs_flow.infrastructure.uri import create_project_uri


class RunResultLike(Protocol):
    run_id: str
    channel_results: list[dict[str, Any]]
    roi_results: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    atom_results: list[Any]


def path_artifact_summary(
    path: Path,
    outdir: Path,
    *,
    artifact_type: str,
    artifact_id: str,
    atom_id: str = "",
    step_id: str = "",
    verified_sha256: str | None = None,
) -> dict[str, Any]:
    """Return the stable API/UI representation of a derivative file."""
    resolved_path = path.resolve()
    try:
        relative_path = resolved_path.relative_to(outdir.resolve()).as_posix()
    except ValueError:
        relative_path = ""
    uri = create_project_uri(f"outputs/{relative_path}") if relative_path else None
    return {
        "artifact_id": artifact_id,
        "type": artifact_type,
        "uri": str(uri) if uri else "",
        "path": str(uri) if uri else "",
        "resolved_path": str(resolved_path),
        "relative_path": relative_path,
        "checksum": verified_sha256 if verified_sha256 is not None else sha256_file(resolved_path),
        "exists": verified_sha256 is not None or resolved_path.is_file(),
        "atom_id": atom_id,
        "source_atom_ids": [atom_id] if atom_id else [],
        "step_id": step_id,
    }


def write_scientific_result(
    result: Any, node: dict[str, Any], run_dir: Path, output_dir: Path, operation: str,
    *, backend_id: str = "", lineage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist the analytical result with its compiled Atom identity."""
    atom_id = str(node["atom_id"])
    directory = output_dir / "derivatives" / "scientific" / run_dir.name
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "atom_id": atom_id,
        "operation": operation,
        "template_id": node.get("template_id"),
        "template_definition_sha256": node.get("template_definition_sha256"),
        "backend_id": backend_id,
        "compiled_parameters_sha256": canonical_json_sha256(_scientific_json_value(node.get("parameters", {}))),
        "parameter_sources": node.get("parameter_sources", {}),
        "run_id": run_dir.name,
        "lineage": lineage or {},
        "result": portable_json_value(_scientific_json_value(result)),
    }
    content = (json.dumps(payload, indent=2, allow_nan=False, sort_keys=True) + "\n").encode()
    content_id = hashlib.sha256(content).hexdigest()
    path = _publish_scientific_file(directory, content, content_id)
    return path_artifact_summary(
        path, output_dir, artifact_type="ScientificResult",
        artifact_id=f"{run_dir.name}-{atom_id}-{content_id}",
        atom_id=atom_id, step_id=operation,
    )


def publish_scientific_document(path: Path, run_id: str, output_dir: Path) -> Path:
    """Keep the exact document behind a receipt when the Atom is rerun."""
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    directory = output_dir / "derivatives" / "scientific" / run_id / "documents"
    directory.mkdir(parents=True, exist_ok=True)
    return _publish_scientific_file(directory, content, digest, path.name)


def _install_new_file(staged: Path, target: Path) -> None:
    """Publish completed bytes with exclusive creation, including on exFAT."""
    try:
        os.link(staged, target)
    except FileExistsError:
        raise
    except OSError:
        # Filesystems without hard links must reserve the name before replacing it.
        with target.open("xb"):
            pass
        try:
            staged.replace(target)
        except OSError:
            target.unlink(missing_ok=True)
            raise


def _publish_scientific_file(directory: Path, content: bytes, digest: str, document: str | None = None) -> Path:
    """Publish without replacing another execution whose digest shares the prefix."""
    with NamedTemporaryFile(dir=directory, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.close()
            for name in scientific_filenames(digest, document):
                target = directory / name
                try:
                    _install_new_file(staged, target)
                except FileExistsError:
                    if target.is_symlink() or not target.is_file() or sha256_file(target) != digest:
                        continue
                return target
            raise ValueError(f"Scientific output filename collision in {directory}")
        finally:
            staged.unlink(missing_ok=True)


def _scientific_json_value(value: Any) -> Any:
    from fnirs_flow.execution.backend_worker_router import WorkerValue

    if type(value).__module__.startswith(("cedalion.dot.", "cedalion.models.glm.", "cedalion.dataclasses.geometry")):
        from enum import Enum

        from fnirs_flow.adapters.cedalion_contracts import scientific_view

        if isinstance(value, Enum):
            return value.name
        return _scientific_json_value(scientific_view(value))
    if isinstance(value, WorkerValue):
        if value.preview is None:
            raise ValueError(f"Backend worker value {value.type_name} has no scientific artifact representation")
        return _scientific_json_value(value.preview)
    if hasattr(value, "get_data") and hasattr(value, "ch_names"):
        data = np.ascontiguousarray(value.get_data(), dtype="<f8")
        return {
            "kind": "recording", "channel_names": list(value.ch_names), "shape": list(data.shape),
            "sampling_rate_hz": float(value.info["sfreq"]),
            "samples_float64_le_sha256": hashlib.sha256(data.data).hexdigest(),
            "first_sample": int(value.first_samp),
            "channel_types": value.get_channel_types(),
            "bad_channels": list(value.info["bads"]),
            "channel_geometry": [_scientific_json_value(channel["loc"]) for channel in value.info["chs"]],
            "annotations": {
                "onset_s": value.annotations.onset.tolist(),
                "duration_s": value.annotations.duration.tolist(),
                "description": value.annotations.description.tolist(),
            },
        }
    if hasattr(value, "columns") and hasattr(value, "to_dict"):
        return _scientific_json_value(value.to_dict(orient="records"))
    if hasattr(value, "dims") and hasattr(value, "coords") and hasattr(value, "data"):
        plain = value.pint.dequantify() if hasattr(value, "pint") else value
        return {
            "dimensions": list(plain.dims), "units": plain.attrs.get("units"),
            "coordinates": {name: _scientific_json_value(coord.values) for name, coord in plain.coords.items()},
            "values": _scientific_json_value(plain.values),
        }
    if isinstance(value, Path):
        if value.is_file():
            return {"filename": value.name, "sha256": sha256_file(value)}
        return value.name
    if isinstance(value, (np.ndarray, np.generic)):
        return _scientific_json_value(value.tolist())
    if isinstance(value, dict):
        converted = {str(key): _scientific_json_value(item) for key, item in value.items()}
        if len(converted) != len(value):
            raise ValueError("Scientific result keys collide when converted to JSON strings.")
        return converted
    if isinstance(value, (tuple, list)):
        return [_scientific_json_value(item) for item in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def write_run_result_tables(run_result: RunResultLike, outdir: Path) -> None:
    """Persist finite channel and ROI tables for one completed run."""
    tables = (("channel", run_result.channel_results), ("roi", run_result.roi_results))
    payloads = {}
    for kind, rows in tables:
        for row_index, row in enumerate(rows):
            for key, value in row.items():
                if isinstance(value, float) and not math.isfinite(value):
                    raise ValueError(f"Non-finite {kind} result at row {row_index}, field '{key}'")
        # Check nested arrays/objects as well, before publishing either table.
        payloads[kind] = json.dumps(rows, indent=2, allow_nan=False)
    for kind, rows in tables:
        if not rows:
            continue
        result_dir = outdir / "derivatives" / kind
        result_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{run_result.run_id}_{kind}_results"
        json_path = result_dir / f"{stem}.json"
        csv_path = result_dir / f"{stem}.csv"
        json_path.write_text(payloads[kind], encoding="utf-8")
        fieldnames = list(dict.fromkeys(key for row in rows for key in row))
        with csv_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        for path in (json_path, csv_path):
            source_atom_ids = sorted({str(row.get("source_atom_id", "")) for row in rows if row.get("source_atom_id")})
            artifact = path_artifact_summary(
                path, outdir, artifact_type="ROIResults" if kind == "roi" else "ChannelResults",
                artifact_id=f"{run_result.run_id}-{kind}-{path.suffix.lstrip('.')}",
                atom_id=",".join(source_atom_ids), step_id=f"{kind}_output",
            )
            artifact["source_atom_ids"] = source_atom_ids
            run_result.artifacts.append(artifact)
            for atom_id in source_atom_ids:
                atom_result = next((item for item in run_result.atom_results if item.atom_id == atom_id), None)
                if atom_result is not None:
                    atom_result.artifacts.append({**artifact, "atom_id": atom_id})


def collect_group_result_artifacts(outdir: Path) -> list[dict[str, Any]]:
    """Collect the bounded set of supported group result artifacts."""
    group_dir = outdir / "derivatives" / "group"
    if not group_dir.is_dir():
        return []
    specs = {
        "analysis_table.csv": ("GroupAnalysisTable", "group_design_matrix"),
        "group_design_matrix.csv": ("GroupDesignMatrix", "group_design_matrix"),
        "group_design_spec.json": ("GroupDesignSpec", "group_design_matrix"),
        "group_design_validation.json": ("GroupDesignValidation", "group_design_matrix"),
        "group_summary.csv": ("GroupSummaryTable", "group_summary"),
        "group_summary.json": ("GroupSummaryJson", "group_summary"),
        "channel_group_summary.csv": ("ChannelGroupSummaryTable", "group_summary"),
        "channel_group_summary.json": ("ChannelGroupSummaryJson", "group_summary"),
        "group_glm_results.csv": ("GroupGLMResultsTable", "group_level_glm"),
        "group_glm_results.json": ("GroupGLMResultsJson", "group_level_glm"),
        "group_feature_summary.json": ("GroupFeatureSummary", "group_level_glm"),
        "group_glm_validation.json": ("GroupGLMValidation", "group_level_glm"),
        "contrast_matrix.csv": ("ContrastMatrixTable", "group_contrast"),
        "contrast_results.csv": ("ContrastResultsTable", "group_contrast"),
        "contrast_results.json": ("ContrastResultsJson", "group_contrast"),
        "effect_sizes.csv": ("ContrastEffectSizesTable", "group_contrast"),
        "effect_sizes.json": ("ContrastEffectSizesJson", "group_contrast"),
        "multiple_comparison_results.csv": ("MultipleComparisonResultsTable", "group_contrast"),
        "multiple_comparison_results.json": ("MultipleComparisonResultsJson", "group_contrast"),
        "group_contrasts.json": ("GroupContrastSpec", "group_contrast"),
        "contrast_effects.svg": ("ContrastEffectFigure", "group_contrast"),
    }
    return [
        path_artifact_summary(
            group_dir / filename,
            outdir,
            artifact_type=artifact_type,
            artifact_id=f"group-{Path(filename).stem}-{Path(filename).suffix.lstrip('.')}",
            atom_id=atom_id,
            step_id=atom_id,
        )
        for filename, (artifact_type, atom_id) in specs.items()
        if (group_dir / filename).exists()
    ]


def append_adapter_artifacts(
    run_result: RunExecutionResult,
    atom_result: AtomExecutionResult | None,
    records: list[ArtifactRecord],
    outdir: Path,
) -> None:
    """Attach newly emitted adapter artifacts to their atom and run."""
    existing_run = {(str(item.get("artifact_id", "")), str(item.get("path", ""))) for item in run_result.artifacts}
    existing_atom = (
        {(str(item.get("artifact_id", "")), str(item.get("path", ""))) for item in atom_result.artifacts}
        if atom_result is not None
        else set()
    )
    for record in records:
        path = Path(record.path).resolve() if record.path else None
        relative_path = ""
        if path is not None:
            try:
                relative_path = path.relative_to(outdir.resolve()).as_posix()
            except ValueError:
                pass
        uri = create_project_uri(f"outputs/{relative_path}") if relative_path else None
        artifact = {
            "artifact_id": record.artifact_id,
            "type": record.artifact_type,
            "uri": str(uri) if uri else "",
            "path": str(uri) if uri else "",
            "resolved_path": str(path) if path is not None else "",
            "relative_path": relative_path,
            "checksum": record.sha256,
            "exists": path.is_file() if path is not None else False,
            "atom_id": atom_result.atom_id if atom_result is not None else "",
            "step_id": record.step_id,
        }
        identity = (record.artifact_id, str(artifact["path"]))
        if atom_result is not None and identity not in existing_atom:
            atom_result.artifacts.append(artifact)
            existing_atom.add(identity)
        if identity not in existing_run:
            run_result.artifacts.append(artifact)
            existing_run.add(identity)
