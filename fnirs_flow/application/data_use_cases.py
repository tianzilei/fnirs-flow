"""Data discovery and metadata use cases."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from fnirs_flow.application.guided_writes import save_guided_write_receipt
from fnirs_flow.application.models import DiscoverResult
from fnirs_flow.infrastructure.portability import normalize_project_relative_path
from fnirs_flow.infrastructure.project_store import ProjectStore


def discover_dataset_to_workspace(
    dataset_id: str,
    outdir: str | Path,
    *,
    data_root: str | Path | None = None,
) -> Any:
    """Discover dataset metadata independently of an interface adapter."""
    from fnirs_flow.data.discovery import discover_dataset

    return discover_dataset(dataset_id, outdir, local_root=data_root)


class DataUseCases:
    def __init__(self, *, discover: Callable[..., Any]) -> None:
        self._discover = discover

    def discover(self, repository: Any, project_id: str, dataset_id: str, **kwargs: Any) -> Any:
        return self._discover(repository, project_id, dataset_id, **kwargs)


def resolve_project_data_path(
    store: ProjectStore,
    project_id: str,
    relative_path: str,
    *,
    label: str = "Project data path",
    must_exist: bool = True,
    must_be_file: bool = False,
    must_be_dir: bool = False,
    allow_empty: bool = False,
) -> tuple[Path, str]:
    """Resolve a project-relative data path inside the project's configured data root."""
    root_value = store.get_project_data_root(project_id)
    if not root_value:
        raise ValueError("Project data folder is not configured")
    root = Path(root_value).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError("Project data folder does not exist or is not a directory")
    rel = normalize_project_relative_path(relative_path, label=label, allow_empty=allow_empty)
    candidate = root if not rel else (root / Path(*PurePosixPath(rel).parts)).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"{label} must stay inside the project data folder")
    if must_exist and not candidate.exists():
        raise FileNotFoundError(f"{label} does not exist")
    if must_be_file and not candidate.is_file():
        raise FileNotFoundError(f"{label} does not exist or is not a file")
    if must_be_dir and not candidate.is_dir():
        raise FileNotFoundError(f"{label} does not exist or is not a directory")
    return candidate, rel


def discover_project_data(
    store: ProjectStore,
    project_id: str,
    dataset_id: str,
    *,
    data_root: str | Path | None = None,
    data_path: str | None = None,
    base_revision: int | None = None,
    guided_bind: bool = False,
) -> DiscoverResult:
    """Discover a dataset for a project."""

    if dataset_id == "vendor-processed-hb":
        from fnirs_flow.data.frozen_manifest import discover_frozen_processed_hb
        from fnirs_flow.execution.processed_hb_pipeline import dry_run_processed_hb

        with store.write_transaction(project_id, "discover_processed_hb", base_revision=base_revision) as tx:
            root_value = data_root or store.get_project_data_root(project_id) or None
            if data_path is not None:
                root = resolve_project_data_path(
                    store, project_id, data_path, label="Frozen manifest folder", must_be_dir=True, allow_empty=True
                )[0]
            elif root_value is not None:
                root = Path(root_value)
            else:
                raise ValueError("Vendor processed-Hb discovery requires the project data folder or dataset folder")
            required = (
                "fnirs_signal_provenance.csv",
                "analysis_population_manifest.csv",
                "fnirs_events.tsv",
                "contrast_matrix.csv",
            )
            missing = [name for name in required if not (root / name).is_file()]
            if missing:
                raise ValueError(f"Missing frozen processed-Hb inputs: {missing}")
            processed_manifest = discover_frozen_processed_hb(
                root / required[0],
                root / required[1],
                runtime_root=root,
                events_uri=str(root / required[2]),
                contrast_matrix_uri=str(root / required[3]),
            )
            manifest_payload = processed_manifest.model_dump(mode="json")
            manifest_payload["dataset_id"] = dataset_id
            compiled_dir = tx.output_dir / "compiled"
            compiled_dir.mkdir(parents=True, exist_ok=True)
            (compiled_dir / "data_manifest.json").write_text(json.dumps(manifest_payload, indent=2), encoding="utf-8")
            from importlib.resources import files

            preset = files("fnirs_flow.resources.presets").joinpath("vendor_processed_hb_v1.json")
            (compiled_dir / "processed_hb_preset.json").write_text(preset.read_text(encoding="utf-8"), encoding="utf-8")
            store.bind_dataset(dataset_id, root, project_id=project_id)
            preview = dry_run_processed_hb(compiled_dir, data_root=root)
            result = DiscoverResult(
                dataset_id=dataset_id,
                files=sum(record["discovery_status"] == "available" for record in preview["records"]),
                runs=len(processed_manifest.runs),
                local_root=str(root),
                metadata_tables=4,
                processed_hb=preview,
            )
            store.update_state(project_id, dataset_id=dataset_id, discovered_runs=result.runs)
            tx.commit()
        return result

    from fnirs_flow.data.discovery import discover_dataset

    with store.write_transaction(project_id, "discover_data", base_revision=base_revision) as tx:
        outdir = tx.output_dir
        effective_data_root: Path | None
        if data_path is not None:
            effective_data_root = resolve_project_data_path(
                store,
                project_id,
                data_path,
                label="Dataset folder",
                must_be_dir=True,
                allow_empty=True,
            )[0]
        else:
            root_value = data_root or store.get_project_data_root(project_id) or None
            effective_data_root = Path(root_value) if root_value is not None else None
        discovered_manifest = discover_dataset(dataset_id, outdir, local_root=effective_data_root)
        if discovered_manifest.runtime_local_root:
            store.bind_dataset(
                discovered_manifest.dataset_id, Path(discovered_manifest.runtime_local_root), project_id=project_id
            )
        result = DiscoverResult(
            dataset_id=discovered_manifest.dataset_id,
            files=len(discovered_manifest.files),
            runs=len(discovered_manifest.subject_session_runs),
            local_root=discovered_manifest.runtime_local_root,
            source_url=discovered_manifest.source.url,
            metadata_tables=len(discovered_manifest.metadata_tables),
        )
        store.update_state(project_id, dataset_id=discovered_manifest.dataset_id, discovered_runs=result.runs)
        if guided_bind and base_revision is not None:
            save_guided_write_receipt(
                tx.output_dir, project_id, "bind_task_data", {"revision": base_revision, "data_path": data_path},
                revision=base_revision + 1,
            )
        tx.commit()

    return result


def list_project_data_folders(store: ProjectStore, project_id: str, parent: str = "") -> dict[str, Any]:
    """List immediate child folders under a project-relative data folder."""
    if store.get(project_id) is None:
        return {}
    parent_path, parent_rel = resolve_project_data_path(
        store,
        project_id,
        parent,
        label="Parent folder",
        must_be_dir=True,
        allow_empty=True,
    )
    folders: list[dict[str, Any]] = []
    for child in sorted(parent_path.iterdir(), key=lambda item: item.name.lower()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        relative = PurePosixPath(parent_rel, child.name).as_posix() if parent_rel else child.name
        try:
            has_children = any(
                grandchild.is_dir() and not grandchild.name.startswith(".") for grandchild in child.iterdir()
            )
        except OSError:
            has_children = False
        folders.append({"name": child.name, "path": relative, "has_children": has_children})
    return {"parent": parent_rel, "folders": folders}


def load_project_discover_result(store: ProjectStore, project_id: str) -> DiscoverResult | None:
    """Rehydrate the last dataset discovery summary from data_manifest.json."""
    if store.get(project_id) is None:
        return None
    compiled_dir = store.get_output_dir(project_id) / "compiled"
    manifest = load_data_manifest(compiled_dir)
    if not manifest:
        return None
    dataset_id = str(manifest.get("dataset_id", ""))
    binding = store.get_dataset_binding(dataset_id, project_id=project_id) if dataset_id else None
    if manifest.get("data_branch") == "vendor_processed_hb":
        from fnirs_flow.execution.processed_hb_pipeline import dry_run_processed_hb

        preview = dry_run_processed_hb(compiled_dir, data_root=binding)
        return DiscoverResult(
            dataset_id=dataset_id or "vendor-processed-hb",
            files=sum(record["discovery_status"] == "available" for record in preview["records"]),
            runs=len(manifest.get("runs", []) or []),
            local_root=str(binding or ""),
            metadata_tables=4,
            processed_hb=preview,
        )
    return DiscoverResult(
        dataset_id=dataset_id,
        files=len(manifest.get("files", []) or []),
        runs=len(manifest.get("subject_session_runs", []) or []),
        local_root=str(binding or manifest.get("runtime_local_root", "") or manifest.get("local_root", "")),
        source_url=str((manifest.get("source") or {}).get("url", "")),
        metadata_tables=len(manifest.get("metadata_tables", []) or []),
    )


def import_project_participant_table(
    store: ProjectStore,
    project_id: str,
    path: str,
    *,
    table_kind: str = "participant",
    id_column: str = "participant_id",
    include_column: str = "include",
    group_column: str = "group",
    label_column: str = "",
    site_column: str = "site",
    scanner_column: str = "scanner_id",
    covariate_columns: list[str] | None = None,
    session_column: str = "session",
    timepoint_column: str = "timepoint",
    pair_id_column: str = "pair_id",
    dyad_id_column: str = "dyad_id",
    participant_role_column: str = "participant_role",
    delimiter: str = "auto",
    encoding: str = "utf-8-sig",
    base_revision: int | None = None,
) -> dict[str, Any] | None:
    if store.get(project_id) is None:
        return None

    from fnirs_flow.data.manifest import DataManifest
    from fnirs_flow.data.participant_tables import (
        ColumnRoleMap,
        read_participant_table,
        write_participant_table_artifacts,
    )

    with store.write_transaction(
        project_id, "participant_metadata_imported", base_revision=base_revision
    ) as tx:
        outdir = tx.output_dir
        compiled_dir = outdir / "compiled"
        manifest_path = compiled_dir / "data_manifest.json"
        manifest: DataManifest | None = None
        if manifest_path.exists():
            try:
                manifest = DataManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                manifest = None
        column_role_map = ColumnRoleMap(
            id_column=id_column,
            include_column=include_column,
            group_column=group_column,
            label_column=label_column,
            site_column=site_column,
            scanner_column=scanner_column,
            covariate_columns=covariate_columns or [],
            session_column=session_column,
            timepoint_column=timepoint_column,
            pair_id_column=pair_id_column,
            dyad_id_column=dyad_id_column,
            participant_role_column=participant_role_column,
        )
        table = read_participant_table(
            path,
            table_kind="observation" if table_kind == "observation" else "participant",
            id_column=id_column,
            include_column=include_column,
            delimiter=delimiter,
            encoding=encoding,
            column_role_map=column_role_map,
        )
        bundle = write_participant_table_artifacts(table, compiled_dir, manifest=manifest)
        tx.commit()

    return {
        "table_kind": table.table_kind,
        "rows": len(table.rows),
        "columns": [column.model_dump() for column in table.columns],
        "manifest": bundle.participant_table_manifest.model_dump(),
        "column_role_map": bundle.column_role_map.model_dump(),
        "validation_report": bundle.validation_report.model_dump(),
        "preview_rows": bundle.preview_rows,
    }


def load_data_manifest(compiled_dir: Path) -> dict[str, Any] | None:
    for path in (compiled_dir / "data_manifest.json", compiled_dir.parent / "data_manifest.json"):
        if path.exists():
            try:
                result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
                return result
            except (json.JSONDecodeError, OSError):
                return None
    return None
