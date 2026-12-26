"""Bind group execution to reviewed participant inputs, including imported projects."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fnirs_flow.data.participant_tables import (
    ColumnRoleMap,
    ParticipantTable,
    load_participant_table_from_artifacts,
    participant_fingerprint,
    participant_requirement,
    read_participant_table,
    write_participant_table_artifacts,
)
from fnirs_flow.infrastructure.uri import ProjectURI


@dataclass
class GroupInputs:
    """Per-attempt inputs. Output directories must never select the cohort."""

    compiled_dir: Path
    table: ParticipantTable | None

    @classmethod
    def read(cls, compiled_dir: Path) -> GroupInputs:
        return cls(compiled_dir, load_participant_table_from_artifacts(compiled_dir))


def relink_participants(compiled: Path, manifest: dict[str, Any], root: Path) -> None:
    """Rebuild the private snapshot only from an explicitly relinked dataset."""
    group = compiled / "derivatives" / "group"
    evidence = group / "participant_table_manifest.json"
    required = participant_requirement(compiled)
    if not required and not evidence.is_file():
        return
    tables = [item for item in manifest.get("metadata_tables", []) if item.get("table_kind") == "participant"]
    if len(tables) != 1:
        return  # Manual re-import required. Do not guess between metadata tables.
    metadata = tables[0]
    if not metadata.get("uri"):
        raise ValueError("Re-import the original participant table before rerunning.")
    relative = ProjectURI(metadata["uri"]).path
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("Re-import the original participant table before rerunning.")
    roles = group / "column_role_map.json"
    if not required:
        # Legacy exports predate input digests. Require a matching source
        # reference and use the original roles, never a truncated preview.
        source = json.loads(evidence.read_text(encoding="utf-8"))
        required = str(source.get("participant_input_sha256") or "")
        if (not roles.is_file() or Path(source.get("path", "")).name != path.name
                or source.get("size_bytes") != path.stat().st_size):
            raise ValueError("Re-import the original participant table and column roles before rerunning.")
    table = read_participant_table(
        path, id_column=metadata.get("id_column", "participant_id"),
        include_column=metadata.get("include_column", "include"),
        encoding=metadata.get("encoding", "utf-8-sig"), delimiter=metadata.get("delimiter", "auto"),
        column_role_map=ColumnRoleMap.model_validate_json(roles.read_bytes()) if roles.is_file() else None,
    )
    if required and participant_fingerprint(table) != required:
        raise ValueError("Participant table or column roles differ from the reviewed package.")
    write_participant_table_artifacts(table, compiled, manifest=manifest)
