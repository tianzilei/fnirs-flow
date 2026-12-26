"""Prepare the same portable processed-Hb inputs for CLI and project discovery."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from fnirs_flow.data.frozen_manifest import discover_frozen_processed_hb, ensure_processed_hb_preset
from fnirs_flow.data.processed_hb_models import DataManifest
from fnirs_flow.data.tabular import read_delimited_rows
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.portability import find_absolute_path_records
from fnirs_flow.infrastructure.uri import ProjectURI, create_external_data_uri, resolve_external_data_uri

_DATASET = "vendor-processed-hb"
_TABLES = ("fnirs_signal_provenance.csv", "analysis_population_manifest.csv")
_INPUTS = (*_TABLES, "fnirs_events.tsv", "contrast_matrix.csv")


def _external(value: str, root: Path, digest: str = "") -> ProjectURI:
    if value.startswith("external-data://"):
        return create_external_data_uri(_DATASET, ProjectURI(value).path.as_posix())
    path = Path(value)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(root)
        except ValueError:
            # A basename alone is not evidence of recording identity.
            local = (root / path.name).resolve()
            if (
                not digest or not local.is_relative_to(root) or not local.is_file()
                or sha256_file(local) != digest.lower()
            ):
                raise ValueError("Rebinding an external filename requires a matching SHA-256 digest.")
            path = Path(path.name)
    return create_external_data_uri(_DATASET, path.as_posix())


def _stage_table(source: Path, target: Path, root: Path) -> None:
    rows = read_delimited_rows(source)
    with source.open(encoding="utf-8-sig", newline="") as stream:
        fields = next(csv.reader(stream))
    if source.name == _TABLES[0] and "fnirs_signal_uri" not in fields:
        fields.append("fnirs_signal_uri")
    for row in rows:
        signal = row.get("fnirs_signal_path") or row.get("fnirs_signal_uri")
        if signal:
            expected = row.get("input_sha256") or row.get("sha256") or row.get("fnirs_signal_sha256") or ""
            uri = str(_external(signal, root, expected.strip()))
            if "fnirs_signal_path" in row:
                row["fnirs_signal_path"] = uri
            if "fnirs_signal_uri" in fields:
                row["fnirs_signal_uri"] = uri
        if row.get("artifact_mask_uri"):
            row["artifact_mask_uri"] = str(
                _external(row["artifact_mask_uri"], root, row.get("artifact_mask_sha256", "").strip())
            )
        for key in ("window_set_uri", "window_set_path"):
            if not row.get(key):
                continue
            candidate = Path(row[key])
            table_root = source.parent.resolve()
            base = table_root if candidate.is_absolute() and candidate.resolve().is_relative_to(table_root) else root
            window = _external(row[key], base, row.get("window_set_sha256", "").strip())
            local = resolve_external_data_uri(window, {_DATASET: base})
            if not local and root != table_root and not candidate.is_absolute():
                window = _external(row[key], source.parent.resolve())
                local = resolve_external_data_uri(window, {_DATASET: source.parent})
            if local and local.is_file():
                digest = sha256_file(local)
                member = Path("windows") / f"{digest}.json"
                if find_absolute_path_records(member, content=local.read_bytes()):
                    raise ValueError("A frozen window set must contain portable JSON.")
                (target.parent / "windows").mkdir(exist_ok=True)
                shutil.copyfile(local, target.parent / member)
                row[key] = f"frozen_inputs/{member.as_posix()}"
                if "window_set_sha256" not in fields:
                    fields.append("window_set_sha256")
                row["window_set_sha256"] = row.get("window_set_sha256") or digest
            else:
                row[key] = str(window)
    with target.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def stage_processed_hb_inputs(root: Path, compiled: Path, data_root: str | Path | None = None) -> DataManifest:
    """Hash the staged tables and keep signal and mask bytes outside the project."""
    missing = [name for name in _INPUTS if not (root / name).is_file()]
    if missing:
        raise ValueError(f"Missing frozen processed-Hb inputs: {missing}")
    binding = Path(data_root or root).resolve()
    compiled.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=compiled) as temporary:
        staged = Path(temporary) / "frozen_inputs"
        staged.mkdir()
        for name in _TABLES:
            _stage_table(root / name, staged / name, binding)
        for name in _INPUTS[2:]:
            shutil.copyfile(root / name, staged / name)
        manifest = discover_frozen_processed_hb(
            staged / _TABLES[0], staged / _TABLES[1], runtime_root=binding,
            events_uri=str(staged / _INPUTS[2]), contrast_matrix_uri=str(staged / _INPUTS[3]),
        )
        for run in manifest.runs:
            if run.artifact_mask_uri and not run.artifact_mask_sha256:
                mask = resolve_external_data_uri(ProjectURI(run.artifact_mask_uri), {_DATASET: binding})
                if mask and mask.is_file():
                    run.artifact_mask_sha256 = sha256_file(mask)
        manifest.signal_provenance_uri = f"frozen_inputs/{_TABLES[0]}"
        manifest.population_manifest_uri = f"frozen_inputs/{_TABLES[1]}"
        manifest.events_uri = f"frozen_inputs/{_INPUTS[2]}"
        manifest.contrast_matrix_uri = f"frozen_inputs/{_INPUTS[3]}"
        shutil.copytree(staged, compiled / "frozen_inputs", dirs_exist_ok=True)
    ensure_processed_hb_preset(compiled)
    payload = manifest.model_dump(mode="json")
    payload["dataset_id"] = _DATASET
    (compiled / "data_manifest.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return manifest
