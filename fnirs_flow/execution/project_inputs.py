"""Plan a single run only when the graph supplies all of its own observations."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.flow.meta_parameters import META_OPERATIONS, validate_meta_config
from fnirs_flow.flow.research_parameters import CONFIGURABLE_OBSERVATIONS, STRUCTURED, typed_parameters

# These operators can consume the output of a configured root without a recording.
_REGISTRATION = "nirs_spm_spatial_registration"
_DERIVED = {"dot_spatial_inverse", "pca_head_model_warping"}


def _inputs(dag: dict[str, Any]) -> dict[str, set[str]]:
    ports: dict[str, set[str]] = defaultdict(set)
    for edge in dag.get("edges", []):
        ports[edge["target"]].add(edge.get("target_handle", ""))
    return ports


def standalone_kind(dag: dict[str, Any]) -> str | None:
    nodes = execution_atoms(dag)
    if not nodes or any(n.get("execution_scope", "run") != "run" for n in nodes):
        return None
    ops = {n.get("operation") for n in nodes}
    if ops <= META_OPERATIONS:
        return "reference"
    if ops <= META_OPERATIONS | {_REGISTRATION} and "roi_analysis_selection" in ops:
        probes = [n.get("parameters") or {} for n in nodes if n["operation"] == _REGISTRATION]
        if all(p.get("method", "nfri_without_mri") == "nfri_without_mri" and p.get("geometry_path")
               for p in probes):
            return "reference"
    if not ops <= CONFIGURABLE_OBSERVATIONS | _DERIVED:
        return None
    ports = _inputs(dag)
    sources = 0
    for node in nodes:
        op = node["operation"]
        supplied = (node.get("parameters") or {}).get("observations")
        if "input_data" in ports[node["atom_id"]]:
            continue
        if (op not in CONFIGURABLE_OBSERVATIONS or supplied is None
                or (isinstance(supplied, str) and not supplied.strip())):
            return None
        sources += 1
    return "analysis" if sources else None


def _local_file(root: Path, name: str, field: str) -> Path:
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Set {field} to a project input.")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"{field} must be a file inside the project.")
    return path


def array_reference(root: Path, value: dict[str, Any]) -> tuple[Path, str]:
    """Validate the same file descriptor during preflight and execution."""
    name, digest = value.get("array_file"), value.get("sha256")
    if (set(value) != {"array_file", "sha256"} or not isinstance(name, str)
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest)):
        raise ValueError("Provide array_file and the file's SHA-256 digest.")
    if Path(name).is_absolute() or ".." in Path(name).parts:
        raise ValueError("array_file requires a project-relative path.")
    path = _local_file(root, name, "array_file")
    if path.suffix not in {".npy", ".json"}:
        raise ValueError("Expected a .npy or .json file within this project.")
    return path, digest.lower()


def _check_arrays(value: Any, root: Path) -> None:
    # Verify the digest and load the payload only once, at the scientific handler.
    if isinstance(value, dict):
        if "array_file" in value:
            array_reference(root, value)
        else:
            for item in value.values():
                _check_arrays(item, root)
    elif isinstance(value, list):
        for item in value:
            _check_arrays(item, root)


def project_run(
    dag: dict[str, Any], project: Path, manifest: dict[str, Any] | None = None,
) -> str | None:
    """Check all source files, without importing a backend or reading scientific data."""
    kind = standalone_kind(dag)
    if not kind or (manifest and manifest.get("data_branch") == "vendor_processed_hb"):
        return None
    # Explicit recording selection is supported for reference projects. A supplied
    # cohort matrix or point cloud is fixed across subjects and must only run once.
    selected_runs = kind == "reference" and manifest is not None and manifest.get("data_branch") != "standalone"
    root = project.resolve()
    inputs = _inputs(dag)
    for node in execution_atoms(dag):
        op = node["operation"]
        p = node.get("parameters") or {}
        if kind == "reference":
            if op == _REGISTRATION:
                _local_file(root, p["geometry_path"], "geometry_path")
                reference = p.get("reference_dir")
                if not reference or not (root / Path(reference).expanduser()).is_dir():
                    raise ValueError("Set reference_dir to the NIRS-SPM reference directory.")
                continue
            validate_meta_config(op, p, inputs[node["atom_id"]])
            if op == "studyset_import":
                path = (root / p["studyset_path"]).resolve()
                if not path.is_relative_to(root):
                    raise ValueError("studyset_path must be inside the project.")
                if path.is_dir():
                    tables = ["studies.parquet", "analyses.parquet", "coordinates.parquet"]
                    if p.get("feature_group"):
                        tables.append("annotations.parquet")
                    tables.extend(f for f in ("texts.parquet", "studyset.json") if (path / f).exists())
                    for name in tables:
                        if (path / name).is_symlink() or not (path / name).is_file():
                            raise ValueError(f"studyset_path needs a local {name} file.")
                elif not path.is_file() or path.suffix.lower() != ".json":
                    raise ValueError("studyset_path needs an existing NIMADS JSON or NeuroStore directory.")
            for key in ("mask_path", "text_path"):
                if p.get(key):
                    _local_file(root, p[key], key)
        else:
            params = typed_parameters(p)
            for key in params.keys() & STRUCTURED:
                _check_arrays(params[key], root)
    return None if selected_runs else kind
