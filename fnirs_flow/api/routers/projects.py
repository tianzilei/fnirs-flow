"""Project, Flow, validation, compilation, and snapshot endpoints."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from fnirs_flow.api.error_responses import api_error
from fnirs_flow.api.guided_access import resolve_authorized_data_root
from fnirs_flow.api.models import (
    CompileResult,
    FlowUpdate,
    FlowWriteResult,
    LocalFolderList,
    ProjectCreate,
    ProjectLockInfo,
    ProjectRead,
    ProjectSnapshot,
    ProjectStatus,
    SavedFlowValidation,
    ValidationResult,
)
from fnirs_flow.api.router_dependencies import bind_router_context, current_service, current_store
from fnirs_flow.application.errors import (
    ProjectCreationConflictError,
    ProjectDescriptionNotPortableError,
    ProjectReadOnlyError,
)
from fnirs_flow.application.execution_use_cases import get_project_status
from fnirs_flow.application.flow_use_cases import (
    check_flow,
    create_snapshot,
    load_project_compile_result,
    preview_flow_validation,
    validation_state,
)
from fnirs_flow.application.guided_task import guided_start_request
from fnirs_flow.application.project_flow import assert_project_editable
from fnirs_flow.infrastructure.project_bundle import ProjectBundleError

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(bind_router_context)])
_CREATION_KEY_PATTERN = r"^[A-Za-z0-9_-]{16,128}$"


class ProjectCreateReceipt(ProjectRead):
    next_request: dict[str, Any] | None = None


def _creation_receipt(project: ProjectRead) -> ProjectCreateReceipt:
    request = None
    if os.environ.get("FNIRS_GUIDED_TASK", "1") == "1":
        if project.revision == 1:
            request = guided_start_request(project.id, project.revision)
        else:
            request = {"action": "read_task_state", "method": "GET", "path": f"/api/projects/{project.id}/guided-task"}
    return ProjectCreateReceipt(**project.model_dump(), next_request=request)


def _store() -> Any:
    return current_store()


def _service() -> Any:
    return current_service()


def _local_folder_roots(configured: tuple[Path, ...]) -> list[Path]:
    return list(dict.fromkeys(root for root in configured if root.is_dir()))


def _folder_entry(path: Path) -> dict[str, Any]:
    try:
        has_children = any(
            not child.is_symlink() and child.is_dir() and not child.name.startswith(".") for child in path.iterdir()
        )
    except OSError:
        has_children = False
    return {"name": path.name or str(path), "path": str(path), "has_children": has_children}


@router.get("/api/local-folders", response_model=LocalFolderList)
async def list_local_folders(
    request: Request,
    path: str = Query("", description="Absolute local folder path to browse"),
    check_only: bool = Query(False, description="Check the folder without listing its contents"),
) -> dict[str, Any]:
    settings = request.app.state.settings
    try:
        if not path.strip():
            current = ""
            parent = ""
            roots = _local_folder_roots(settings.allowed_path_roots)
            folders = [_folder_entry(root) for root in roots]
        else:
            current_path = resolve_authorized_data_root(path, settings)
            current = str(current_path)
            parent = str(current_path.parent) if any(
                current_path.parent.is_relative_to(root) and current_path.parent != current_path
                for root in settings.allowed_path_roots
            ) else ""
            if check_only:
                with os.scandir(current_path):
                    pass
                folders = []
            else:
                folders = [
                    _folder_entry(child)
                    for child in sorted(current_path.iterdir(), key=lambda item: item.name.lower())
                    if not child.is_symlink() and child.is_dir() and not child.name.startswith(".")
                ]
    except PermissionError as exc:
        raise HTTPException(
            status_code=403,
            detail="The server cannot read this folder. Check its permissions or choose another folder.",
        ) from exc
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(status_code=422, detail="Folder does not exist or is not a directory") from exc
    except OSError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"current": current, "parent": parent, "folders": folders}


@router.get("/api/projects", response_model=list[ProjectRead])
async def list_projects() -> Any:
    return _store().list_all()


@router.post("/api/projects", response_model=ProjectCreateReceipt)
async def create_project(
    data: ProjectCreate, request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key", pattern=_CREATION_KEY_PATTERN),
) -> ProjectCreateReceipt:
    data_root = (
        str(resolve_authorized_data_root(data.data_root, request.app.state.settings)) if data.data_root.strip() else ""
    )
    try:
        project = await run_in_threadpool(
            _store().create, data.name, data.description, data_root=data_root,
            **({"creation_key": idempotency_key} if idempotency_key is not None else {}),
        )
    except ProjectCreationConflictError as exc:
        raise api_error(409, "PROJECT_CREATION_CONFLICT", str(exc), "create_project", recoverable=False,
                        suggested_action="Check the original project creation inputs and key") from exc
    except ProjectDescriptionNotPortableError as exc:
        raise api_error(
            422, "PROJECT_DESCRIPTION_NOT_PORTABLE", str(exc), "create_project", recoverable=True,
            suggested_action="Use a plain-text description and pass the local data folder as data_root",
            field="description",
            next_request={
                "action": "create_project", "method": "POST", "path": request.url.path,
                "body": {"name": data.name, "data_root": data.data_root},
            },
        ) from exc
    return _creation_receipt(project)


@router.get("/api/projects/creation/receipt", response_model=ProjectCreateReceipt)
async def read_project_creation_receipt(
    idempotency_key: str = Header(..., alias="Idempotency-Key", pattern=_CREATION_KEY_PATTERN),
) -> ProjectCreateReceipt:
    try:
        project = await run_in_threadpool(_store().get_created_project, idempotency_key)
    except ProjectCreationConflictError as exc:
        raise api_error(409, "PROJECT_CREATION_CONFLICT", str(exc), "create_project", recoverable=False,
                        suggested_action="Check the original project creation inputs and key") from exc
    if project is None:
        raise api_error(404, "PROJECT_CREATION_NOT_FOUND", "No project receipt was found for this key.",
                        "create_project", recoverable=True, suggested_action="Read again with the original key")
    return _creation_receipt(project)


@router.get("/api/projects/{project_id}", response_model=ProjectRead)
async def get_project(project_id: str) -> Any:
    project = _store().get(project_id)
    if project is None:
        raise api_error(404, "PROJECT_NOT_FOUND", "Project not found", "project", recoverable=False,
                        suggested_action="Select an existing project")
    return project


@router.get("/api/projects/{project_id}/status", response_model=ProjectStatus)
async def get_project_status_endpoint(project_id: str) -> Any:
    result = get_project_status(_store(), project_id)
    if result is None:
        raise api_error(404, "PROJECT_NOT_FOUND", "Project not found", "project", recoverable=False,
                        suggested_action="Select an existing project")
    return result


@router.get("/api/projects/{project_id}/flow", responses={200: {"headers": {
    "ETag": {"description": "Flow version to send in If-Match when saving", "schema": {"type": "string"}},
}}})
async def get_flow(project_id: str, response: Response) -> dict[str, Any]:
    state = _store().get_flow_state(project_id)
    if state is None:
        raise api_error(404, "PROJECT_NOT_FOUND", "Project not found", "flow", recoverable=False,
                        suggested_action="Select an existing project")
    flow, version = state
    response.headers["ETag"] = f'"{version}"'
    response.headers["Cache-Control"] = "no-store"
    return cast(dict[str, Any], flow)


@router.put(
    "/api/projects/{project_id}/flow",
    response_model=FlowWriteResult,
    response_model_exclude_none=True,
    description=(
        "Save the complete Flow using the ETag from GET /flow in If-Match. "
        "A missing condition returns 428; a changed Flow returns 409 and preserves the saved version."
    ),
)
async def update_flow(
    project_id: str, data: FlowUpdate, response: Response, if_match: str | None = Header(default=None)
) -> FlowWriteResult:
    try:
        assert_project_editable(_store(), project_id)
    except ProjectReadOnlyError as exc:
        raise api_error(409, "PROJECT_READ_ONLY", str(exc), "flow", recoverable=True,
                        suggested_action="Fork the imported project before editing") from exc
    if _store().get_flow_state(project_id) is None:
        raise api_error(404, "PROJECT_NOT_FOUND", "Project not found", "flow", recoverable=False,
                        suggested_action="Select an existing project")
    if not if_match or len(if_match) < 3 or not (if_match.startswith('"') and if_match.endswith('"')):
        raise api_error(428, "FLOW_VERSION_REQUIRED", "Read the Flow before saving it", "flow", recoverable=True,
                        suggested_action="Keep your draft and reload the saved Flow in another view")
    validation = None

    def validate_saved_flow(flow: dict[str, Any], revision: int) -> dict[str, Any]:
        nonlocal validation
        validation = check_flow(flow)
        return validation_state(flow, validation, revision)

    try:
        version = await run_in_threadpool(
            _store().save_flow_versioned, project_id, data.flow, if_match[1:-1],
            state_for_saved_flow=validate_saved_flow if data.update_validation else None,
        )
    except ProjectReadOnlyError as exc:
        raise api_error(409, "PROJECT_READ_ONLY", str(exc), "flow", recoverable=True,
                        suggested_action="Fork the imported project before editing") from exc
    except ProjectBundleError as exc:
        raise api_error(422, "FLOW_PATH_INVALID", str(exc), "flow", recoverable=True,
                        suggested_action="Use a project-relative path under the project's data folder") from exc
    if version is None:
        raise api_error(404, "PROJECT_NOT_FOUND", "Project not found", "flow", recoverable=False,
                        suggested_action="Select an existing project")
    response.headers["ETag"] = f'"{version}"'
    return FlowWriteResult(status="updated", flow_version=version, validation=validation)


@router.post("/api/projects/{project_id}/validate-preview", response_model=ValidationResult)
async def validate_flow_preview_endpoint(project_id: str, data: FlowUpdate) -> ValidationResult:
    saved = await run_in_threadpool(_store().get_flow_state, project_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return await run_in_threadpool(preview_flow_validation, data.flow, saved[0])


@router.get("/api/projects/{project_id}/validate", response_model=SavedFlowValidation)
async def get_saved_flow_validation(project_id: str, response: Response) -> dict[str, Any]:
    saved = await run_in_threadpool(_store().get_saved_flow_validation, project_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Project not found")
    response.headers["Cache-Control"] = "no-store"
    version, result = saved
    return {"flow_version": version, "result": result}


@router.post("/api/projects/{project_id}/validate", response_model=ValidationResult)
async def validate_flow_endpoint(project_id: str) -> Any:
    if not _store().project_exists(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    return await run_in_threadpool(_service().validate, project_id)


@router.post("/api/projects/{project_id}/compile", response_model=CompileResult)
async def compile_flow_endpoint(project_id: str, base_revision: int | None = Query(None)) -> Any:
    try:
        assert_project_editable(_store(), project_id)
    except ProjectReadOnlyError as exc:
        raise api_error(409, "PROJECT_READ_ONLY", str(exc), "compile", recoverable=True,
                        suggested_action="Fork the imported project before compiling") from exc
    try:
        result = await run_in_threadpool(_service().compile, project_id, base_revision=base_revision)
    except ProjectReadOnlyError as exc:
        raise api_error(409, "PROJECT_READ_ONLY", str(exc), "compile", recoverable=True,
                        suggested_action="Fork the imported project before compiling") from exc
    except (ValueError, KeyError) as exc:
        raise api_error(422, "COMPILE_VALIDATION_FAILED", str(exc), "compile", recoverable=True,
                        suggested_action="Fix validation errors and compile again") from exc
    except (OSError, RuntimeError) as exc:
        logger.exception("Compilation failed for project %s", project_id)
        raise api_error(500, "COMPILE_FAILED", str(exc), "compile", recoverable=True,
                        suggested_action="Check output permissions and server logs") from exc
    if result is None:
        code = "PROJECT_NOT_FOUND" if _store().get(project_id) is None else "FLOW_NOT_FOUND"
        raise api_error(404, code, "Project or Flow not found", "compile", recoverable=False,
                        suggested_action="Create or save a Flow before compiling")
    return result


@router.get("/api/projects/{project_id}/compile", response_model=CompileResult)
async def get_compile_result_endpoint(project_id: str) -> Any:
    result = load_project_compile_result(_store(), project_id)
    if result is None:
        status = 404 if _store().get(project_id) is None else 409
        raise api_error(status, "PROJECT_NOT_FOUND" if status == 404 else "PLAN_NOT_COMPILED",
                        "Compiled plan not found", "compile", recoverable=status == 409,
                        suggested_action="Compile the Flow first")
    return result


@router.post("/api/projects/{project_id}/snapshots", response_model=ProjectSnapshot)
async def create_snapshot_endpoint(project_id: str) -> Any:
    result = await run_in_threadpool(create_snapshot, _store(), project_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Flow not found")
    return result


@router.get("/api/projects/{project_id}/lock", response_model=ProjectLockInfo)
async def get_project_lock_status(project_id: str) -> ProjectLockInfo:
    if _store().get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return ProjectLockInfo(**_store().get_lock_info(project_id))
