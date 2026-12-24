"""Dataset discovery: discover public datasets and generate data manifests."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from fnirs_flow.data.manifest import (
    DataFile,
    DataManifest,
    DataSource,
    MetadataTableReference,
    SubjectSessionRun,
    write_data_manifest,
)
from fnirs_flow.data.native import NATIVE_ROLES, has_nirx_wavelengths, nirx_stem
from fnirs_flow.data.participant_tables import read_participant_table, write_participant_table_artifacts
from fnirs_flow.data.registry import DatasetEntry, DatasetRegistry
from fnirs_flow.infrastructure.filesystem import is_visible_data_file, remove_macos_metadata_paths


def _discover_mne_dataset(entry: DatasetEntry, outdir: Path) -> DataManifest:
    """Discover files for an MNE-NIRS dataset."""
    try:
        from mne.datasets import fnirs_motor

        local_root = Path(fnirs_motor.data_path())
    except (ImportError, OSError, RuntimeError):
        local_root = Path.home() / "mne_data" / entry.folder_name

    from fnirs_flow.infrastructure.uri import create_external_data_uri

    files: list[DataFile] = []
    subject_runs: list[SubjectSessionRun] = []

    if local_root.exists():
        # Find SNIRF files
        snirf_files = [path for path in local_root.rglob("*.snirf") if is_visible_data_file(path, root=local_root)]
        for f in snirf_files:
            rel_path = str(f.relative_to(local_root))
            files.append(
                DataFile(
                    path=rel_path,
                    uri=str(create_external_data_uri(entry.dataset_id, rel_path)),
                    size_bytes=f.stat().st_size,
                    modified_at=datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
                    role="raw_snirf",
                )
            )

        # Parse subject/session/run from filenames
        # Typical pattern: sub-XX_task-XX_run-XX.snirf
        for f in snirf_files:
            name = f.stem
            parts = {}
            for part in name.split("_"):
                if part.startswith("sub-"):
                    parts["subject"] = part[4:]
                elif part.startswith("ses-"):
                    parts["session"] = part[4:]
                elif part.startswith("run-"):
                    parts["run"] = part[4:]
            subject_runs.append(
                SubjectSessionRun(
                    subject=parts.get("subject", ""),
                    session=parts.get("session", ""),
                    run=parts.get("run", ""),
                    path=str(f.relative_to(local_root)),
                    uri=str(create_external_data_uri(entry.dataset_id, str(f.relative_to(local_root)))),
                    relative_path=str(f.relative_to(local_root)),
                )
            )

    return DataManifest(
        dataset_id=entry.dataset_id,
        source=DataSource(
            kind=entry.source_kind,
            url=entry.url,
            doi=entry.doi,
            citation=entry.citation,
        ),
        local_root="",
        runtime_local_root=str(local_root),
        external_data_uri_prefix=f"external-data://{entry.dataset_id}/",
        files=files,
        subject_session_runs=subject_runs,
        access_instructions=f"Data available at {entry.url}" if entry.url else "",
        license=entry.license,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def _find_workspace_root() -> Path:
    """Find the repository root from this module location."""
    return Path(__file__).resolve().parents[2]


def _parse_bids_entities(path: Path) -> dict[str, str]:
    """Parse filename entities used to match recordings and sidecars."""
    entities: dict[str, str] = {}
    for part in path.stem.split("_"):
        if "-" not in part:
            continue
        key, value = part.split("-", 1)
        entities[key] = value
    if "sub" not in entities:
        for parent in path.parents:
            if parent.name.startswith("sub-"):
                entities["sub"] = parent.name[4:]
                break
    return entities


def _find_bids_events(
    recording: Path,
    entities: dict[str, str],
    root: Path,
    event_tables: dict[Path, list[tuple[Path, dict[str, str]]]],
) -> str:
    """Resolve the nearest applicable events table under BIDS inheritance."""
    for directory in recording.parents:
        matches = [
            path.relative_to(root).as_posix()
            for path, candidate in event_tables.get(directory, ())
            if candidate.items() <= entities.items()
        ]
        if len(matches) > 1:
            raise ValueError(
                f"Ambiguous BIDS events for {recording.relative_to(root).as_posix()}: "
                + ", ".join(matches)
            )
        if matches:
            return matches[0]
        if directory == root:
            break
    return ""


def inspect_local_bids_nirs(
    entry: DatasetEntry,
    *,
    local_root_override: Path | None = None,
    include_participant_metadata: bool = True,
) -> DataManifest:
    """Discover local BIDS-NIRS files and generate a manifest."""
    local_root = (
        local_root_override.expanduser().resolve()
        if local_root_override is not None
        else (_find_workspace_root() / entry.folder_name).resolve()
    )

    from fnirs_flow.infrastructure.uri import create_external_data_uri

    files: list[DataFile] = []
    subject_runs: list[SubjectSessionRun] = []
    metadata_tables: list[MetadataTableReference] = []
    run_sources: list[Path] = []
    roles: dict[Path, str] = {}
    event_tables: defaultdict[Path, list[tuple[Path, dict[str, str]]]] = defaultdict(list)

    if local_root.exists():
        for f in sorted(p for p in local_root.rglob("*") if is_visible_data_file(p, root=local_root)):
            rel_path = str(f.relative_to(local_root))
            role = "metadata"
            if f.suffix.lower() == ".snirf":
                role = "raw_snirf"
            elif f.suffix.lower() == ".nirs":
                role = NATIVE_ROLES[".nirs"]
            elif f.suffix.lower() == ".hdr" and has_nirx_wavelengths(f):
                role = NATIVE_ROLES[".hdr"]
            elif f.suffix.lower() == ".omm":
                role = "raw_omm"
            elif f.suffix.lower() in {".ext", ".pat", ".inf"}:
                role = "vendor_sidecar"
            elif f.name.endswith("_events.tsv"):
                role = "events"
                # Only task-labelled BIDS tables can be inherited. A plain
                # <stem>_events.tsv belongs exclusively to its sibling.
                if re.fullmatch(r"(?:[a-zA-Z0-9]+-[a-zA-Z0-9+]+_)+events", f.stem):
                    candidate = _parse_bids_entities(f)
                    if "task" in candidate:
                        event_tables[f.parent].append((f, candidate))
            elif f.name.endswith("_channels.tsv"):
                role = "channels"
            elif f.name.endswith("_nirs.json"):
                role = "nirs_sidecar"

            if f.name.endswith("_nirs.snirf") or role == "raw_omm" or role in NATIVE_ROLES.values():
                roles[f] = role
                run_sources.append(f)

            files.append(
                DataFile(
                    path=rel_path,
                    uri=str(create_external_data_uri(entry.dataset_id, rel_path)),
                    size_bytes=f.stat().st_size,
                    modified_at=datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
                    role=role,
                )
            )

        participants_paths = (local_root / name for name in ("participants.tsv", "participants.csv"))
        for participants_path in (participants_paths if include_participant_metadata else ()):
            if not participants_path.is_file() or not participants_path.resolve().is_relative_to(local_root):
                continue
            participant_table = read_participant_table(participants_path)
            metadata_tables.append(
                MetadataTableReference(
                    path=participants_path.relative_to(local_root).as_posix(),
                    uri=str(
                        create_external_data_uri(
                            entry.dataset_id,
                            participants_path.relative_to(local_root).as_posix(),
                        )
                    ),
                    table_kind="participant",
                    format=participant_table.source.format,
                    id_column=participant_table.source.id_column,
                    include_column=participant_table.source.include_column,
                    encoding=participant_table.source.encoding,
                    delimiter=participant_table.source.delimiter,
                    id_normalization=participant_table.source.id_normalization,
                    size_bytes=participant_table.source.size_bytes,
                    modified_at=participant_table.source.modified_at,
                    columns=[column.model_dump() for column in participant_table.columns],
                )
            )

        native_stems = {f.with_suffix("") for f in run_sources if roles[f] == "raw_matlab_nirs"}
        for f in run_sources:
            stem = nirx_stem(f) if roles[f] == "raw_nirx" else f.stem
            if roles[f] == "raw_nirx" and f.with_name(stem) in native_stems:
                continue
            rel_path = str(f.relative_to(local_root))
            entities = _parse_bids_entities(f)
            if roles[f] in NATIVE_ROLES.values():
                # Match the exact sibling first. Never borrow events from another non-BIDS run.
                sibling = f.with_name(f.stem + "_events.tsv")
                if stem != f.stem and not sibling.is_file():
                    sibling = f.with_name(stem + "_events.tsv")
                if sibling.is_file() and sibling.resolve().is_relative_to(local_root):
                    events_path = str(sibling.relative_to(local_root))
                elif "sub" in entities and "task" in entities:
                    events_path = _find_bids_events(f, entities, local_root, event_tables) or rel_path
                else:
                    events_path = rel_path
                if not entities.get("sub") and not entities.get("run"):
                    entities["run"] = hashlib.sha256(rel_path.encode()).hexdigest()[:12]
            else:
                events_path = _find_bids_events(f, entities, local_root, event_tables)
            subject_runs.append(
                SubjectSessionRun(
                    source_file_role=roles[f],
                    subject=entities.get("sub", ""),
                    session=entities.get("ses", ""),
                    run=entities.get("run", ""),
                    task=entities.get("task", ""),
                    path=rel_path,
                    uri=str(create_external_data_uri(entry.dataset_id, rel_path)),
                    relative_path=rel_path,
                    size_bytes=f.stat().st_size,
                    modified_at=datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat(),
                    events_path=events_path,
                    events_uri=(
                        str(
                            create_external_data_uri(
                                entry.dataset_id,
                                events_path,
                            )
                        )
                        if events_path
                        else ""
                    ),
                )
            )

    return DataManifest(
        dataset_id=entry.dataset_id,
        source=DataSource(
            kind=entry.source_kind,
            url=entry.url,
            doi=entry.doi,
            citation=entry.citation,
        ),
        local_root="",
        runtime_local_root=str(local_root),
        external_data_uri_prefix=f"external-data://{entry.dataset_id}/",
        files=files,
        subject_session_runs=subject_runs,
        metadata_tables=metadata_tables,
        access_instructions=(
            f"Bind external-data://{entry.dataset_id}/ to the local BIDS-NIRS dataset directory."
        ),
        license=entry.license,
        created_at=datetime.now(timezone.utc).isoformat(),
    )


def discover_dataset(
    dataset_id: str,
    outdir: str | Path,
    *,
    local_root: str | Path | None = None,
) -> DataManifest:
    """Discover a dataset and generate data_manifest.json.

    Writes data_manifest.json and run_table.csv to ``outdir/compiled/``
    following the derivatives-style layout convention.
    """
    outdir = Path(outdir)
    compiled_dir = outdir / "compiled"
    compiled_dir.mkdir(parents=True, exist_ok=True)

    registry = DatasetRegistry()
    entry = registry.get(dataset_id)
    if entry is None:
        if local_root:
            entry = DatasetEntry(
                dataset_id=dataset_id or "project-local-data",
                name="Project local data folder",
                source_kind="local_bids_nirs",
                description="Local data folder configured on the project.",
            )
        else:
            raise ValueError(f"Unknown dataset: {dataset_id}. Available: {registry.list_ids()}")

    if entry.source_kind == "mne_nirs_dataset":
        manifest = _discover_mne_dataset(entry, compiled_dir)
    elif entry.source_kind == "local_bids_nirs":
        manifest = inspect_local_bids_nirs(
            entry,
            local_root_override=Path(local_root) if local_root else None,
        )
    else:
        manifest = DataManifest(
            dataset_id=dataset_id,
            source=DataSource(kind=entry.source_kind, url=entry.url),
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    manifest_path = write_data_manifest(manifest, compiled_dir)
    for metadata_table in manifest.metadata_tables:
        table_path = Path(manifest.runtime_local_root) / metadata_table.path
        if table_path.exists() and metadata_table.table_kind == "participant":
            table = read_participant_table(
                table_path,
                id_column=metadata_table.id_column,
                include_column=metadata_table.include_column,
                delimiter=metadata_table.delimiter,
                encoding=metadata_table.encoding,
            )
            write_participant_table_artifacts(table, compiled_dir, manifest=manifest)
            break

    # Write run_table.csv to compiled/
    run_table_path = compiled_dir / "run_table.csv"
    with open(run_table_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "subject",
                "session",
                "run",
                "task",
                "path",
                "relative_path",
                "size_bytes",
                "modified_at",
            ]
        )
        for sr in manifest.subject_session_runs:
            writer.writerow(
                [
                    sr.subject,
                    sr.session,
                    sr.run,
                    sr.task,
                    sr.uri or sr.path,
                    sr.relative_path,
                    sr.size_bytes,
                    sr.modified_at,
                ]
            )

    dag_path = compiled_dir / "execution_dag.json"
    if dag_path.is_file():
        matching = [
            node for node in json.loads(dag_path.read_text(encoding="utf-8")).get("atoms", [])
            if node.get("operation") == "dataset_discovery" and node.get("template_definition_sha256")
            and node.get("parameters", {}).get("dataset_id") == dataset_id
        ]
        if matching:
            hashes = {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (manifest_path, run_table_path)
            }
            (compiled_dir / "discovery_atom_artifacts.json").write_text(json.dumps([
                {"atom_id": node["atom_id"], "template_id": node["template_id"],
                 "template_definition_sha256": node["template_definition_sha256"], "artifacts": hashes}
                for node in matching
            ], indent=2) + "\n", encoding="utf-8")
    remove_macos_metadata_paths(compiled_dir)
    return manifest
