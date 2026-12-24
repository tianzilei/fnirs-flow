"""Dataset discovery and participant metadata endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from fnirs_flow.api.error_responses import api_error
from fnirs_flow.api.guided_access import resolve_authorized_data_root
from fnirs_flow.api.models import (
    AITaskEventCoverage,
    DatasetRead,
    DataWorkspaceState,
    DiscoverResult,
    ExampleFlowSummary,
    ParticipantTableImportRequest,
    ParticipantTableImportResult,
    ProjectDataFolderList,
)
from fnirs_flow.api.router_dependencies import bind_router_context, current_service, current_settings, current_store
from fnirs_flow.application.data_use_cases import (
    import_project_participant_table,
    list_project_data_folders,
    load_data_manifest,
    load_project_data_workspace,
    load_project_discover_result,
    resolve_project_data_path,
)
from fnirs_flow.application.flow_use_cases import load_example_flow
from fnirs_flow.application.guided_task import has_guided_task
from fnirs_flow.application.models import AtomTestRequest, AtomTestResult
from fnirs_flow.application.task_events import read_task_event_coverage
from fnirs_flow.data.native import NATIVE_ROLES
from fnirs_flow.data.registry import DatasetRegistry
from fnirs_flow.execution.recording_clusters import RecordingChannelClusters, cluster_recording_channels
from fnirs_flow.execution.recording_timeline import (
    RecordingTimeline,
    read_recording_timeline,
    validate_annotation_location,
)
from fnirs_flow.infrastructure.recording_annotations import (
    AnnotationConflictError,
    RecordingAnnotation,
    RecordingAnnotationWrite,
    delete_recording_annotation,
    list_recording_annotations,
    save_recording_annotation,
)
from fnirs_flow.infrastructure.uri import ProjectURI, create_external_data_uri, resolve_external_data_uri

router = APIRouter(dependencies=[Depends(bind_router_context)])


def _store() -> Any:
    return current_store()


def _service() -> Any:
    return current_service()


@router.get("/api/projects/{project_id}/task-events", response_model=AITaskEventCoverage)
async def project_task_events(project_id: str) -> AITaskEventCoverage:
    store = _store()
    if not store.project_exists(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    return await run_in_threadpool(read_task_event_coverage, store, project_id)


@router.get("/api/datasets", response_model=list[DatasetRead])
async def list_datasets_endpoint() -> list[DatasetRead]:
    entries = [
        DatasetRead(
            dataset_id=e.dataset_id,
            name=e.name,
            source_kind=e.source_kind,
            url=e.url,
            doi=e.doi,
            citation=e.citation,
            license=e.license,
            description=e.description,
            folder_name=e.folder_name,
        )
        for e in DatasetRegistry().all_entries()
    ]
    entries.append(
        DatasetRead(
            dataset_id="vendor-processed-hb",
            name="Vendor Processed-Hb Frozen Manifest",
            source_kind="local",
            description="Four frozen inputs plus externally bound _RE.TXT signals (experimental)",
        )
    )
    return entries


_EXAMPLE_FLOWS: dict[str, dict[str, Any]] = {
    "blank_template": {
        "label": "Blank Template",
        "flow": {
            "schema_version": "0.4.0",
            "flow_id": "blank-template",
            "name": "Blank Template",
            "description": "Start with an empty flow canvas.",
            "nodes": [],
            "flow_atoms": [],
            "edges": [],
            "adapter_registry": [],
            "metadata": {
                "tags": [],
                "order_policy": {"allow_order_violations": False, "allow_empty_edges": False},
                "checklist": {},
            },
        },
    },
    "demo_task_glm_real": {"label": "Demo Task GLM Real Data", "path": Path("configs/demo_task_glm_real.json")},
    "demo_task_flow": {"label": "Demo Task GLM", "path": Path("configs/demo_task_flow.json")},
    "demo_resting_state_flow": {"label": "Demo Resting State", "path": Path("configs/demo_resting_state_flow.json")},
    "vendor_processed_hb": {
        "label": "Vendor Processed-Hb (Experimental)",
        "path": Path("configs/vendor_processed_hb_flow.json"),
    },
}


@router.get("/api/example-flows", response_model=list[ExampleFlowSummary])
async def list_example_flows_endpoint() -> list[dict[str, str]]:
    return [{"id": i, "label": s["label"]} for i, s in _EXAMPLE_FLOWS.items()]


@router.get("/api/example-flows/{example_id}")
async def get_example_flow_endpoint(example_id: str) -> dict[str, Any]:
    spec = _EXAMPLE_FLOWS.get(example_id)
    if spec is None:
        raise HTTPException(status_code=404, detail="Example flow not found")
    if "flow" in spec:
        return cast(dict[str, Any], spec["flow"])
    try:
        return load_example_flow(spec["path"].name)
    except (OSError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=500, detail="Example flow could not be loaded") from exc


@router.post("/api/projects/{project_id}/discover-data", response_model=DiscoverResult)
async def discover_data_endpoint(
    project_id: str,
    dataset_id: str,
    data_root: str | None = Query(None),
    data_path: str | None = Query(None),
    base_revision: int | None = Query(None),
) -> Any:
    if _store().get(project_id) is None:
        raise api_error(
            404,
            "PROJECT_NOT_FOUND",
            "Project not found",
            "discovery",
            recoverable=False,
            suggested_action="Select an existing project",
        )
    settings = current_settings()
    assigned_root = _store().get_project_data_root(project_id)
    if data_root is not None:
        data_root = str(resolve_authorized_data_root(data_root, settings))
    if assigned_root or (data_root is None and has_guided_task(_store().get_flow(project_id))):
        resolve_authorized_data_root(assigned_root, settings)
    try:
        return await run_in_threadpool(
            _service().discover,
            project_id,
            dataset_id,
            data_root=data_root,
            data_path=data_path,
            base_revision=base_revision,
        )
    except FileNotFoundError as exc:
        raise api_error(
            404,
            "DATA_FOLDER_NOT_FOUND",
            str(exc),
            "discovery",
            recoverable=True,
            suggested_action="Select an existing data folder or register the dataset again",
        ) from exc
    except KeyError as exc:
        raise api_error(
            404,
            "DATASET_NOT_FOUND",
            str(exc),
            "discovery",
            recoverable=True,
            suggested_action="Choose a registered dataset ID",
        ) from exc
    except ValueError as exc:
        message = str(exc)
        if "Missing frozen processed-Hb inputs" in message:
            raise api_error(
                404,
                "DATA_FILES_MISSING",
                message,
                "discovery",
                recoverable=True,
                suggested_action="Restore the required frozen input files",
            ) from exc
        raise api_error(
            422,
            "INVALID_DATA_PATH",
            message,
            "discovery",
            recoverable=True,
            suggested_action="Use a project-relative path without '..' or absolute prefixes",
        ) from exc
    except (OSError, RuntimeError) as exc:
        raise api_error(
            500,
            "DATA_DISCOVERY_FAILED",
            str(exc),
            "discovery",
            recoverable=True,
            suggested_action="Check data access and server logs",
        ) from exc


@router.get("/api/projects/{project_id}/data-folders", response_model=ProjectDataFolderList)
async def list_project_data_folders_endpoint(project_id: str, parent: str = Query("")) -> Any:
    if _store().get(project_id) is None:
        raise api_error(
            404,
            "PROJECT_NOT_FOUND",
            "Project not found",
            "data",
            recoverable=False,
            suggested_action="Select an existing project",
        )
    try:
        return await run_in_threadpool(list_project_data_folders, _store(), project_id, parent)
    except (OSError, ValueError) as exc:
        raise api_error(
            422,
            "PROJECT_DATA_FOLDER_INVALID",
            str(exc),
            "data",
            recoverable=True,
            suggested_action="Choose a folder under the project's data directory",
        ) from exc


@router.get("/api/projects/{project_id}/discover-data", response_model=DiscoverResult)
async def get_discover_data_endpoint(project_id: str) -> Any:
    result = load_project_discover_result(_store(), project_id)
    if result is None:
        status = 404 if _store().get(project_id) is None else 409
        raise api_error(
            status,
            "PROJECT_NOT_FOUND" if status == 404 else "DATA_NOT_DISCOVERED",
            "Dataset discovery result not found",
            "discovery",
            recoverable=status == 409,
            suggested_action="Discover a dataset first",
        )
    return result


@router.get("/api/projects/{project_id}/data-workspace", response_model=DataWorkspaceState)
async def get_data_workspace_endpoint(project_id: str) -> Any:
    result = await run_in_threadpool(load_project_data_workspace, _store(), project_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Saved data workspace not found.")
    return result


_RAW_SUFFIXES = {".snirf", *NATIVE_ROLES}


def _raw_recording_sources(project_id: str) -> dict[str, ProjectURI]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    manifest = load_data_manifest(store.get_output_dir(project_id) / "compiled") or {}
    dataset_id = manifest.get("dataset_id")
    if not dataset_id:
        return {}
    recordings = {}
    for run in manifest.get("subject_session_runs", []):
        path = run.get("relative_path") or run.get("path") or ""
        if Path(path).suffix.lower() not in _RAW_SUFFIXES:
            continue
        try:
            uri = create_external_data_uri(dataset_id, path)
        except ValueError:
            continue
        recordings[uri.path.as_posix()] = uri
    return recordings


@router.get("/api/projects/{project_id}/raw-recordings", response_model=list[str])
async def list_raw_recordings_endpoint(project_id: str) -> list[str]:
    return sorted(_raw_recording_sources(project_id))


def _raw_recording_source(project_id: str, recording: str) -> tuple[ProjectURI, Path]:
    uri = _raw_recording_sources(project_id).get(recording)
    if uri is None or uri.dataset_id is None:
        raise HTTPException(status_code=404, detail="Select a recording from this project's discovered dataset.")
    root = _store().get_dataset_binding(uri.dataset_id, project_id=project_id, legacy_fallback=False)
    if root is None:
        raise HTTPException(status_code=409, detail="Relink the project's data folder before reading raw signals.")
    root = resolve_authorized_data_root(str(root), current_settings())
    source = resolve_external_data_uri(uri, {uri.dataset_id: root})
    if source is None or not source.is_file() or source.suffix.lower() not in _RAW_SUFFIXES:
        raise HTTPException(status_code=404, detail="This recording is unavailable in the linked data folder.")
    return uri, source


@router.post("/api/projects/{project_id}/atom-templates/test", response_model=AtomTestResult)
def test_atom_endpoint(project_id: str, body: AtomTestRequest, request: Request) -> AtomTestResult:
    """Explicitly run a draft, optionally on a recording in the linked dataset."""
    from fnirs_flow.api.middleware import configured_cors_origins
    from fnirs_flow.application.atom_trials import test_python_source

    origin = request.headers.get("origin")
    allowed = {str(request.base_url).rstrip("/"), *configured_cors_origins(current_settings())}
    if origin and origin not in allowed:
        raise HTTPException(status_code=403, detail="Open the editor from the local WebUI.")
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        raise HTTPException(status_code=415, detail="Use a JSON Atom test request.")
    if _store().get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    source = _raw_recording_source(project_id, body.recording)[1] if body.recording is not None else None
    try:
        return test_python_source(body.content, source, current_settings().backend_python_mne_nirs)
    except (ValueError, SyntaxError, TypeError, RecursionError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)[:1000]) from exc


@router.get("/api/projects/{project_id}/raw-recordings/timeline", response_model=RecordingTimeline)
async def raw_recording_timeline_endpoint(
    project_id: str,
    recording: str = Query(..., min_length=1, max_length=4096),
    channel: int = Query(0, ge=0),
    start_s: float = Query(0, ge=0, allow_inf_nan=False),
    end_s: float | None = Query(None, gt=0, allow_inf_nan=False),
    smoothing_s: float = Query(0, ge=0, le=60, allow_inf_nan=False),
) -> RecordingTimeline:
    _, source = _raw_recording_source(project_id, recording)
    try:
        return await run_in_threadpool(read_recording_timeline, source, recording, channel, start_s, end_s, smoothing_s)
    except (ValueError, RuntimeError, ImportError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Could not read the recording timeline. {exc}") from exc


@router.get("/api/projects/{project_id}/raw-recordings/clusters", response_model=RecordingChannelClusters)
async def recording_clusters_endpoint(
    project_id: str,
    recording: str = Query(..., min_length=1, max_length=4096),
    start_s: float = Query(0, ge=0, allow_inf_nan=False),
    end_s: float | None = Query(None, gt=0, allow_inf_nan=False),
    k: int | None = Query(None, ge=1),
) -> RecordingChannelClusters:
    _, source = _raw_recording_source(project_id, recording)
    try:
        return await run_in_threadpool(cluster_recording_channels, source, recording, start_s, end_s, k)
    except (ValueError, RuntimeError, ImportError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Could not cluster the recording's channels. {exc}") from exc


@router.get("/api/projects/{project_id}/raw-recordings/annotations", response_model=list[RecordingAnnotation])
def recording_annotations_endpoint(project_id: str, recording: str) -> list[RecordingAnnotation]:
    uri, _ = _raw_recording_source(project_id, recording)
    return list_recording_annotations(_store().runtime_dir(".recording-annotations.sqlite3"), project_id, str(uri))


@router.put("/api/projects/{project_id}/raw-recordings/annotations/{annotation_id}", response_model=RecordingAnnotation)
def save_recording_annotation_endpoint(
    project_id: str, annotation_id: UUID, data: RecordingAnnotationWrite, recording: str,
) -> RecordingAnnotation:
    uri, source = _raw_recording_source(project_id, recording)
    try:
        validate_annotation_location(source, data.channel, data.time_s)
    except (ValueError, RuntimeError, ImportError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        return save_recording_annotation(
            _store().runtime_dir(".recording-annotations.sqlite3"), project_id, str(uri), annotation_id, data,
        )
    except AnnotationConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/api/projects/{project_id}/raw-recordings/annotations/{annotation_id}", status_code=204)
def delete_recording_annotation_endpoint(
    project_id: str, annotation_id: UUID, recording: str, version: int = Query(..., ge=1),
) -> None:
    uri, _ = _raw_recording_source(project_id, recording)
    try:
        delete_recording_annotation(
            _store().runtime_dir(".recording-annotations.sqlite3"), project_id, str(uri), annotation_id, version,
        )
    except AnnotationConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/projects/{project_id}/participant-table", response_model=ParticipantTableImportResult)
async def import_participant_table_endpoint(project_id: str, data: ParticipantTableImportRequest) -> Any:
    if _store().get(project_id) is None:
        raise api_error(
            404,
            "PROJECT_NOT_FOUND",
            "Project not found",
            "participant_metadata",
            recoverable=False,
            suggested_action="Select an existing project",
        )
    try:
        table_path, relative_path = resolve_project_data_path(
            _store(), project_id, data.path, label="Participant table path", must_be_file=True
        )
        result = import_project_participant_table(
            _store(),
            project_id,
            str(table_path),
            table_kind=data.table_kind,
            id_column=data.id_column,
            include_column=data.include_column,
            group_column=data.group_column,
            label_column=data.label_column,
            site_column=data.site_column,
            scanner_column=data.scanner_column,
            covariate_columns=data.covariate_columns,
            session_column=data.session_column,
            timepoint_column=data.timepoint_column,
            pair_id_column=data.pair_id_column,
            dyad_id_column=data.dyad_id_column,
            participant_role_column=data.participant_role_column,
            delimiter=data.delimiter,
            encoding=data.encoding,
            ai_assistance=data.ai_assistance,
            table_path=relative_path,
        )
    except (OSError, ValueError) as exc:
        raise api_error(
            422,
            "PARTICIPANT_TABLE_INVALID",
            str(exc),
            "participant_metadata",
            recoverable=True,
            suggested_action="Check the table path, delimiter, encoding, and participant id column",
        ) from exc
    if result is None:
        raise api_error(
            404,
            "PROJECT_NOT_FOUND",
            "Project not found",
            "participant_metadata",
            recoverable=False,
            suggested_action="Select an existing project",
        )
    return result
