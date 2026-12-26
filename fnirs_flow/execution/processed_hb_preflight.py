"""Input discovery and preflight for the processed-Hb analysis branch."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from fnirs_flow.data.processed_hb_models import DataManifest
from fnirs_flow.execution.processed_hb_designs import _requested_models
from fnirs_flow.infrastructure.filesystem import sha256_file


def _load_manifest(compiled_dir: str | Path) -> DataManifest:
    path = Path(compiled_dir) / "data_manifest.json"
    return DataManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _resolve_within(root: Path, relative: str, *, allow_basename: bool = False) -> Path | None:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative:
        return None
    base = root.resolve()
    candidate = (base / path).resolve()
    if not candidate.is_relative_to(base):
        return None
    if candidate.is_file():
        return candidate
    if allow_basename and path.name != relative:
        fallback = (base / path.name).resolve()
        if fallback.is_relative_to(base) and fallback.is_file():
            return fallback
    return None


def _resolve(value: str, data_root: str | Path | None) -> Path:
    if value.startswith("external-data://"):
        _, separator, relative = value.removeprefix("external-data://").partition("/")
        if data_root and separator and relative:
            candidate = _resolve_within(Path(data_root), relative, allow_basename=True)
            if candidate is not None:
                return candidate
    else:
        path = Path(value)
        if path.is_absolute() and path.is_file():
            return path
        if data_root:
            candidate = _resolve_within(Path(data_root), value, allow_basename=True)
            if candidate is not None:
                return candidate
    raise FileNotFoundError(value)


def _resolve_manifest_artifact(value: str, compiled_dir: Path, data_root: str | Path | None) -> Path:
    path = Path(value)
    if value.startswith("external-data://"):
        return _resolve(value, data_root)
    if path.is_absolute():
        if path.is_file():
            return path
    else:
        for root in (compiled_dir, compiled_dir.parent):
            candidate = _resolve_within(root, value)
            if candidate is not None:
                return candidate
        if data_root:
            candidate = _resolve_within(Path(data_root), value, allow_basename=True)
            if candidate is not None:
                return candidate
    raise FileNotFoundError(value)


def _load_preset(compiled_dir: Path) -> tuple[dict[str, Any], Path]:
    from importlib.resources import files

    candidates = [
        compiled_dir / "processed_hb_preset.json",
        compiled_dir.parent / "configs" / "presets" / "vendor_processed_hb_v1.json",
        Path(__file__).resolve().parents[2] / "configs" / "presets" / "vendor_processed_hb_v1.json",
    ]
    for path in candidates:
        if path.exists():
            return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8"))), path
    resource = files("fnirs_flow.resources.presets").joinpath("vendor_processed_hb_v1.json")
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8"))), Path(str(resource))


def _unfrozen_preset_values(preset: dict[str, Any]) -> list[str]:
    required = {
        "time_regularization": preset.get("time_regularization", {}),
        "design_gates": preset.get("design_gates", {}),
        "solver_config": preset.get("solver_config", {}),
        "covariance_config": preset.get("covariance_config", {}),
        "qc_gates": preset.get("qc_gates", {}),
    }
    missing = []
    for section, values in required.items():
        if not isinstance(values, dict) or not values:
            missing.append(section)
            continue
        missing.extend(
            f"{section}.{key}" for key, value in values.items()
            if value is None or value == "TBD" or (isinstance(value, float) and not math.isfinite(value))
        )
    if preset.get("scientific_parameters_frozen") is not True:
        missing.append("scientific_parameters_frozen")
    if not preset.get("channel_annotation_path"):
        missing.append("channel_annotation_path")
    if type(preset.get("expected_channel_count")) is not int or preset["expected_channel_count"] <= 0:
        missing.append("expected_channel_count")
    roles = preset.get("allowed_probe_roles")
    if not isinstance(roles, list) or not roles or any(not isinstance(r, str) or not r.strip() for r in roles):
        missing.append("allowed_probe_roles")
    gates = preset.get("qc_gates")
    if isinstance(gates, dict):
        for key in ("hbt_absolute_tolerance", "event_coverage_tolerance_s", "hbt_exceedance_fraction_max",
                    "low_weight_fraction_max", "whitening_improvement_min"):
            limit: Any = gates.get(key)
            if (type(limit) not in (int, float) or not math.isfinite(limit)
                    or (key != "whitening_improvement_min" and limit < 0)
                    or (key.endswith("_fraction_max") and limit > 1)):
                missing.append("qc_gates." + key)
    return sorted(set(missing))


@dataclass(frozen=True)
class RunContext:
    """Resolved inputs shared by the execution stage of one processed-Hb run."""

    compiled: Path
    manifest: DataManifest
    preset: dict[str, Any]
    preset_path: Path
    models: list[str]
    derivatives: Path
    solver: Any
    events_path: Path
    contrast_path: Path | None


def check_frozen_preset(preset: dict[str, Any]) -> None:
    """Reject presets whose confirmatory thresholds are still placeholders."""
    missing = _unfrozen_preset_values(preset)
    if missing:
        raise ValueError("UNFROZEN_CONFIRMATORY_THRESHOLDS:" + ",".join(sorted(missing)))


def load_run_context(compiled_dir: str | Path, outdir: str | Path, data_root: str | Path | None) -> RunContext:
    """Run the loading/preflight stage before any scientific computation."""
    compiled = Path(compiled_dir)
    manifest = _load_manifest(compiled)
    preset, preset_path = _load_preset(compiled)
    check_frozen_preset(preset)
    events_path = _resolve_manifest_artifact(manifest.events_uri, compiled, data_root)
    contrast_path = (
        _resolve_manifest_artifact(manifest.contrast_matrix_uri, compiled, data_root)
        if manifest.contrast_matrix_uri
        else None
    )
    for label, path in (("events", events_path), ("contrast_matrix", contrast_path)):
        expected = manifest.frozen_input_sha256.get(label)
        if expected and (path is None or expected != sha256_file(path)):
            raise ValueError(f"FROZEN_INPUT_HASH_MISMATCH:{label}")
    return RunContext(
        compiled=compiled,
        manifest=manifest,
        preset=preset,
        preset_path=preset_path,
        models=list(_requested_models(preset)),
        derivatives=Path(outdir) / "derivatives" / "processed_hb_first_level",
        solver=preset["solver"],
        events_path=events_path,
        contrast_path=contrast_path,
    )
