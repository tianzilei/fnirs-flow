"""Data discovery and metadata use cases."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from fnirs_flow.application.guided_writes import save_guided_write_receipt
from fnirs_flow.application.models import DataWorkspaceState, DiscoverResult, ParticipantTableImportResult
from fnirs_flow.data.participant_tables import PARTICIPANT_FILES
from fnirs_flow.domain.ai_models import AIAcceptedAdvice
from fnirs_flow.domain.project_flow import DATA_WORKSPACE_FILE
from fnirs_flow.infrastructure.portability import normalize_project_relative_path
from fnirs_flow.infrastructure.project_store import ProjectStore


def _write_workspace_settings(compiled_dir: Path, settings: dict[str, Any]) -> None:
    (compiled_dir / DATA_WORKSPACE_FILE).write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _dataset_path(data_root: str, dataset_root: str | Path | None) -> str | None:
    if data_root and dataset_root:
        root = Path(data_root).resolve()
        dataset = Path(dataset_root).resolve()
        if dataset.is_relative_to(root):
            return dataset.relative_to(root).as_posix() if dataset != root else ""
    return None


def _discovery_summary(
    manifest: dict[str, Any], local_root: str, dataset_path: str | None,
) -> DiscoverResult:
    tables = manifest.get("metadata_tables") or []
    return DiscoverResult(
        dataset_id=str(manifest.get("dataset_id", "")),
        files=len(manifest.get("files") or []),
        runs=len(manifest.get("subject_session_runs") or []),
        local_root=local_root,
        dataset_path=dataset_path,
        source_url=str((manifest.get("source") or {}).get("url", "")),
        metadata_tables=len(tables),
        participant_table_paths=[
            (PurePosixPath(dataset_path or "") / table["path"]).as_posix()
            for table in tables if table.get("table_kind", "participant") == "participant" and table.get("path")
        ],
    )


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
        from fnirs_flow.data.processed_hb_staging import stage_processed_hb_inputs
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
            compiled_dir = tx.output_dir / "compiled"
            processed_manifest = stage_processed_hb_inputs(root, compiled_dir)
            binding_key = store.bind_dataset(dataset_id, root, project_id=project_id, for_discovery=True)
            preview = dry_run_processed_hb(compiled_dir, data_root=root)
            selected_path = _dataset_path(store.get_project_data_root(project_id), root)
            _write_workspace_settings(compiled_dir, {
                "dataset_id": dataset_id, "dataset_path": selected_path,
                "binding_key": binding_key, "participant_table": None,
            })
            result = DiscoverResult(
                dataset_id=dataset_id,
                files=sum(record["discovery_status"] == "available" for record in preview["records"]),
                runs=len(processed_manifest.runs),
                local_root=str(root),
                dataset_path=selected_path,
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
        compiled_dir = outdir / "compiled"
        for name in PARTICIPANT_FILES:
            (compiled_dir / name).unlink(missing_ok=True)
        discovered_manifest = discover_dataset(dataset_id, outdir, local_root=effective_data_root)
        binding_key = None
        if discovered_manifest.runtime_local_root:
            binding_key = store.bind_dataset(
                discovered_manifest.dataset_id, Path(discovered_manifest.runtime_local_root),
                project_id=project_id, for_discovery=True,
            )
        selected_path = _dataset_path(store.get_project_data_root(project_id), discovered_manifest.runtime_local_root)
        _write_workspace_settings(compiled_dir, {
            "dataset_id": discovered_manifest.dataset_id, "dataset_path": selected_path, "participant_table": None,
            "binding_key": binding_key,
        })
        result = _discovery_summary(
            discovered_manifest.model_dump(mode="json"), discovered_manifest.runtime_local_root, selected_path,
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
    root = Path(store.get_project_data_root(project_id)).expanduser().resolve()

    def visible(path: Path) -> bool:
        return not path.name.startswith(".") and path.is_dir() and path.resolve().is_relative_to(root)

    folders: list[dict[str, Any]] = []
    for child in sorted(parent_path.iterdir(), key=lambda item: item.name.lower()):
        if not visible(child):
            continue
        relative = PurePosixPath(parent_rel, child.name).as_posix() if parent_rel else child.name
        try:
            has_children = any(visible(grandchild) for grandchild in child.iterdir())
        except OSError:
            has_children = False
        folders.append({"name": child.name, "path": relative, "has_children": has_children})
    return {"parent": parent_rel, "folders": folders}


def load_project_discover_result(store: ProjectStore, project_id: str) -> DiscoverResult | None:
    """Rehydrate the last dataset discovery summary from data_manifest.json."""
    workspace = load_project_data_workspace(store, project_id, include_participants=False)
    return workspace.discovery if workspace else None


def load_project_data_workspace(
    store: ProjectStore, project_id: str, *, include_participants: bool = True,
) -> DataWorkspaceState | None:
    """Read the workspace results from the same committed bundle revision."""
    if store.get(project_id) is None:
        return None
    filenames: tuple[str, ...] = ("data_manifest.json", DATA_WORKSPACE_FILE)
    if include_participants:
        filenames += tuple(name for name in PARTICIPANT_FILES if name.endswith(".json"))
    committed = store.read_committed_outputs(project_id, "compiled", filenames, allow_missing=True)
    if committed is None:
        return None
    _, outputs, _ = committed
    manifest = outputs.get("data_manifest.json") or load_data_manifest(store.get_output_dir(project_id) / "compiled")
    settings = outputs.get(DATA_WORKSPACE_FILE, {})
    if not isinstance(settings, dict):
        settings = {}
    discovery = None
    if manifest:
        dataset_id = str(manifest.get("dataset_id", ""))
        binding = store.get_dataset_binding(
            dataset_id, project_id=project_id, workspace_settings=settings,
        ) if dataset_id else None
        local_root = str(binding or manifest.get("runtime_local_root") or manifest.get("local_root") or "")
        dataset_path = settings.get("dataset_path", _dataset_path(store.get_project_data_root(project_id), local_root))
        if manifest.get("data_branch") == "vendor_processed_hb":
            from fnirs_flow.execution.processed_hb_pipeline import dry_run_processed_hb

            preview = dry_run_processed_hb(store.get_output_dir(project_id) / "compiled", data_root=binding)
            discovery = DiscoverResult(
                dataset_id=dataset_id or "vendor-processed-hb",
                files=sum(record["discovery_status"] == "available" for record in preview["records"]),
                runs=len(manifest.get("runs") or []),
                local_root=local_root,
                dataset_path=dataset_path,
                metadata_tables=4,
                processed_hb=preview,
            )
        else:
            discovery = _discovery_summary(manifest, local_root, dataset_path)
    return DataWorkspaceState(
        discovery=discovery,
        participant_table=_saved_participant_result(outputs, settings, discovery) if include_participants else None,
    )


def _saved_participant_result(
    outputs: dict[str, Any], settings: dict[str, Any], discovery: DiscoverResult | None,
) -> ParticipantTableImportResult | None:
    from fnirs_flow.data.participant_tables import describe_table_columns

    source = outputs.get("participant_table_manifest.json")
    report = outputs.get("participant_validation_report.json")
    if not source or not report or ("participant_table" in settings and settings["participant_table"] is None):
        return None
    rows = outputs.get("participant_table_preview.json", [])
    summary = settings.get("participant_table") or {}
    source_path = str(source.get("path", ""))
    candidates = [
        path for path in discovery.participant_table_paths if PurePosixPath(path).name == source_path
    ] if discovery else []
    legacy_path = candidates[0] if len(candidates) == 1 else source_path
    return ParticipantTableImportResult(
        table_kind=summary.get("table_kind", "participant"),
        rows=summary.get("rows", len(rows)),
        table_path=summary.get("table_path", legacy_path),
        preview_only=not summary and len(rows) == 25,
        columns=summary.get("columns") or [
            column.model_dump() for column in describe_table_columns(rows, list(rows[0]) if rows else [])
        ],
        manifest=source,
        column_role_map=outputs.get("column_role_map.json") or report.get("column_role_map", {}),
        validation_report=report,
        preview_rows=rows,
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
    ai_assistance: AIAcceptedAdvice | None = None,
    base_revision: int | None = None,
    table_path: str | None = None,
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
                document = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(document, dict) and "runs" in document:
                    from fnirs_flow.data.manifest import SubjectSessionRun
                    from fnirs_flow.data.processed_hb_models import DataManifest as ProcessedManifest

                    processed = ProcessedManifest.model_validate(document)
                    manifest = DataManifest(subject_session_runs=[
                        SubjectSessionRun(subject=row.subject_id) for row in processed.runs if row.analysis_included
                    ])
                else:
                    manifest = DataManifest.model_validate(document)
            except (ValueError, OSError) as exc:
                raise ValueError("Cannot match participants against an unreadable data manifest.") from exc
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
        if ai_assistance is not None:
            accepted = {
                "id_column": id_column, "group_column": group_column or None, "label_column": label_column or None,
            }
            if (
                ai_assistance.applied != accepted
                or ai_assistance.provenance.prompt_id != "participant-column-mapping-v1"
            ):
                raise ValueError("The recorded AI mapping does not match this participant table import.")
            table.source.ai_assistance = ai_assistance
        bundle = write_participant_table_artifacts(table, compiled_dir, manifest=manifest)
        reference = json.loads((compiled_dir / "participant_table_manifest.json").read_text(encoding="utf-8"))
        summary = {
            "table_kind": table.table_kind,
            "rows": len(table.rows),
            "table_path": table_path if table_path is not None else table.source.path,
            "columns": [column.model_dump() for column in table.columns],
        }
        settings_path = compiled_dir / DATA_WORKSPACE_FILE
        settings = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.is_file() else {}
        _write_workspace_settings(compiled_dir, {**settings, "participant_table": summary})
        tx.commit()

    return {
        **summary,
        "manifest": reference,
        "column_role_map": bundle.column_role_map.model_dump(),
        "validation_report": bundle.validation_report.model_dump(),
        "preview_rows": bundle.preview_rows,
    }


def load_data_manifest(compiled_dir: Path) -> dict[str, Any] | None:
    for path in (compiled_dir / "data_manifest.json", compiled_dir.parent / "data_manifest.json"):
        if path.exists():
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                return result if isinstance(result, dict) else None
            except (ValueError, OSError):
                return None
    return None
