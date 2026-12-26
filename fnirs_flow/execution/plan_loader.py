"""Compiled execution plan, DAG, and run resolution."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, cast

from fnirs_flow.execution.dag_payload import assert_atom_security, execution_atoms
from fnirs_flow.execution.engine import RunContext, _build_run_id, normalize_entity_labels
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.operation_contracts import resolve_atom_backend_id
from fnirs_flow.infrastructure.uri import ProjectURI
from fnirs_flow.settings import Settings


def load_plan(compiled_dir: Path) -> dict[str, Any]:
    path = compiled_dir / "plan.json"
    if not path.exists():
        raise FileNotFoundError(f"plan.json not found in {compiled_dir}")
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def load_dag(compiled_dir: Path) -> dict[str, Any]:
    path = compiled_dir / "execution_dag.json"
    if not path.exists():
        raise FileNotFoundError(f"execution_dag.json not found in {compiled_dir}")
    return cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))


def resolve_recording_path(value: str, relative: str, root: Path | None, dataset_id: str | None) -> str:
    """Resolve portable inputs without falling back to a previous dataset after rebinding."""
    if value.startswith("external-data://"):
        try:
            uri = ProjectURI(value)
        except ValueError:
            return ""
        if root is None or (dataset_id and dataset_id != uri.dataset_id):
            return ""
        if relative and Path(relative) != Path(*uri.path.parts):
            return ""
        relative = str(uri.path)
    if root is not None and relative:
        base = root.resolve()
        name = Path(relative)
        if name.is_absolute() or ".." in name.parts:
            return ""
        candidate = (base / name).resolve()
        return str(candidate) if candidate.is_relative_to(base) and candidate.is_file() else ""
    return value if value and Path(value).is_file() else ""


def resolve_runs(compiled_dir: Path, request: ExecutionRequest) -> list[RunContext]:
    manifest_path = compiled_dir / "data_manifest.json"
    if not manifest_path.exists():
        manifest_path = compiled_dir.parent / "data_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
    from fnirs_flow.execution.project_inputs import project_run

    if (compiled_dir / "execution_dag.json").is_file():
        project = Path(request.input_project_dir or request.project_dir)
        if kind := project_run(load_dag(compiled_dir), project, manifest):
            if any((request.participant_labels, request.session_labels, request.task_labels, request.run_labels)):
                raise ValueError("Recording filters cannot select a standalone project run.")
            return [RunContext(run_id=kind, source_file_role="project_inputs")]
    if manifest is None or manifest.get("data_branch") == "standalone":
        raise FileNotFoundError(f"data_manifest.json not found in {compiled_dir}")
    dataset_id = manifest.get("dataset_id")
    root_value = request.data_root or manifest.get("local_root", "")
    data_root = Path(root_value).resolve() if root_value else None
    runs: list[RunContext] = []
    seen_run_ids: set[str] = set()

    def resolve_data_path(value: str, relative_path: str = "") -> str:
        return resolve_recording_path(value, relative_path, data_root, dataset_id)

    filters = {
        "subject": normalize_entity_labels("subject", request.participant_labels),
        "session": normalize_entity_labels("session", request.session_labels),
        "task": normalize_entity_labels("task", request.task_labels),
        "run": normalize_entity_labels("run", request.run_labels),
    }
    for subject_run in manifest.get("subject_session_runs", []):
        if any(labels and subject_run.get(field) not in labels for field, labels in filters.items()):
            continue
        relative_path = str(subject_run.get("relative_path", ""))
        runs.append(
            RunContext(
                run_id=_build_run_id(subject_run, _seen=seen_run_ids),
                subject=subject_run.get("subject", ""),
                session=subject_run.get("session", ""),
                run=subject_run.get("run", ""),
                task=subject_run.get("task", ""),
                data_path=resolve_data_path(
                    str(subject_run.get("uri") or subject_run.get("path", "")), relative_path
                ),
                relative_path=relative_path,
                size_bytes=int(subject_run.get("size_bytes", 0)),
                modified_at=str(subject_run.get("modified_at", "")),
                events_path=resolve_data_path(
                    str(subject_run.get("events_uri") or subject_run.get("events_path", ""))
                ),
                status="pending",
            )
        )
    if not runs:
        raise ValueError("No data runs matched the execution request")
    return runs


def validate_dag(dag: dict[str, Any], settings: Settings | None = None) -> None:
    """Check backend compatibility and atom trust before scheduling work."""
    from fnirs_flow.adapters.backend_compatibility import backend_conflict
    from fnirs_flow.adapters.backend_worker_profiles import worker_profiles

    atoms = execution_atoms(dag)
    backend_ids = {resolve_atom_backend_id(atom, "mne_nirs") for atom in atoms}
    profiles = worker_profiles(settings or Settings.from_env())
    conflict = backend_conflict(backend_ids, profiles)
    if conflict is None and (in_process_conflict := backend_conflict(backend_ids)):
        environments = {
            Path(profiles[backend].inspect([])["prefix"] if backend in profiles else sys.prefix).resolve()
            for backend in ("cedalion", "mne_nirs")
        }
        if len(environments) == 1:
            conflict = in_process_conflict
    if conflict:
        raise ValueError(conflict)
    assert_atom_security(dag)
