"""Flow normalization and edit policy for project persistence.

The policy lives in the domain layer because both the application use cases and
the bundle-backed ``ProjectStore`` must apply exactly the same rules.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from fnirs_flow.domain.errors import ProjectBundleError, ProjectReadOnlyError
from fnirs_flow.domain.paths import normalize_project_relative_path
from fnirs_flow.flow.empty_markers import normalize_empty_markers, remove_unconnected_auto_empty_markers
from fnirs_flow.flow.serialization import normalize_flow_payload
from fnirs_flow.flow.snapshots import ProjectSnapshot

_PATH_FIELD_PATTERN = re.compile(
    r"(^|_)(path|paths|file|files|dir|dirs|folder|folders|directory|csv|tsv|snirf|bids_dir|reference_dir)$"
)
GUIDED_TASK_KEY = "guided_task"
DATA_WORKSPACE_FILE = "data_workspace.json"


class ProjectOutputReader(Protocol):
    """Minimal store surface needed to read persisted project outputs."""

    def read_output_json(self, project_id: str, name: Path) -> dict[str, Any] | None: ...


def _is_import_path_atom(atom: dict[str, Any]) -> bool:
    fields = [
        str(atom.get("category", "")),
        str(atom.get("atom_type", "")),
        str(atom.get("operation", "")),
        str(atom.get("template_id", "")),
    ]
    lowered = " ".join(fields).lower()
    return "data_import" in lowered or "import" in lowered or "reader" in lowered or "input" in lowered


def _iter_path_field_values(value: Any, location: str = "$"):
    if isinstance(value, dict):
        for key, item in value.items():
            child_location = f"{location}.{key}"
            key_text = str(key)
            if isinstance(item, str) and _PATH_FIELD_PATTERN.search(key_text):
                yield child_location, item
            elif isinstance(item, (dict, list)):
                yield from _iter_path_field_values(item, child_location)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            child_location = f"{location}[{index}]"
            if isinstance(item, str) and _PATH_FIELD_PATTERN.search(location.rsplit(".", 1)[-1]):
                yield child_location, item
            elif isinstance(item, (dict, list)):
                yield from _iter_path_field_values(item, child_location)


def _validate_import_atom_project_paths(flow: dict[str, Any]) -> None:
    atoms = normalize_flow_payload(flow).get("flow_atoms", [])
    for atom_index, atom in enumerate(atoms):
        if not isinstance(atom, dict) or not _is_import_path_atom(atom):
            continue
        atom_id = str(atom.get("id") or atom.get("atom_id") or atom_index)
        for field, path_value in _iter_path_field_values(atom):
            if not path_value.strip():
                continue
            try:
                normalize_project_relative_path(path_value, label=f"Atom {atom_id} {field}")
            except ValueError as exc:
                raise ProjectBundleError(f"Import atom paths must be project-relative; {exc}") from exc


def prepare_project_flow(flow: dict[str, Any]) -> dict[str, Any]:
    """Apply the project's Flow storage policy before writing."""
    raw_metadata = flow.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    raw_policy = metadata.get("order_policy")
    policy: dict[str, Any] = raw_policy if isinstance(raw_policy, dict) else {}
    normalized_flow = (
        normalize_empty_markers(flow)
        if policy.get("allow_empty_edges") is True
        else remove_unconnected_auto_empty_markers(flow)
    )
    _validate_import_atom_project_paths(normalized_flow)
    return normalized_flow


def normalize_stored_flow(flow: dict[str, Any]) -> dict[str, Any]:
    """Read a saved Flow using the current payload shape."""
    return normalize_flow_payload(flow) if flow else flow


def guided_task_metadata(flow: dict[str, Any] | None) -> dict[str, Any] | None:
    metadata = (flow or {}).get("metadata")
    checklist = metadata.get("checklist") if isinstance(metadata, dict) else None
    guided = checklist.get(GUIDED_TASK_KEY) if isinstance(checklist, dict) else None
    return guided if isinstance(guided, dict) else None


def preserve_guided_setup(flow: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    """Keep server-owned Guided Task setup on ordinary editor writes."""
    guided = guided_task_metadata(previous)
    if guided is None:
        return flow
    metadata = flow.get("metadata")
    metadata = dict(metadata) if isinstance(metadata, dict) else {}
    checklist = metadata.get("checklist")
    checklist = dict(checklist) if isinstance(checklist, dict) else {}
    checklist[GUIDED_TASK_KEY] = guided
    return {**flow, "metadata": {**metadata, "checklist": checklist}}


def get_import_metadata(store: ProjectOutputReader, project_id: str) -> dict[str, Any]:
    return store.read_output_json(project_id, Path("import_metadata.json")) or {}


def assert_project_editable(store: ProjectOutputReader, project_id: str) -> None:
    if get_import_metadata(store, project_id).get("read_only", False):
        raise ProjectReadOnlyError("IMPORTED_PROJECT_READ_ONLY: fork the imported package before editing or compiling")


def build_project_snapshot(
    project: dict[str, Any], flow: dict[str, Any], *, snapshot_number: int,
) -> ProjectSnapshot:
    """Capture the Flow and provenance for the next snapshot."""
    revision = int(project.get("revision", 0))
    return ProjectSnapshot(
        snapshot_id=f"snap-{revision}-{snapshot_number}",
        flow=flow,
        revision=revision,
        created_at=datetime.now(timezone.utc).isoformat(),
        recommendation_decision_id=project.get("current_recommendation_decision_id"),
        recommendation_rules_version=project.get("current_recommendation_rules_version"),
    )


__all__ = [
    "ProjectOutputReader",
    "assert_project_editable",
    "build_project_snapshot",
    "get_import_metadata",
    "normalize_stored_flow",
    "prepare_project_flow",
]
