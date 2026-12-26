"""HTTP entry points for guided task configuration and diagnostics."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

from fnirs_flow.api.error_responses import api_error, project_capacity_error
from fnirs_flow.api.guided_access import require_guided_operator, resolve_authorized_data_root
from fnirs_flow.api.guided_actions import (
    GUIDED_READ_VERSION_HEADER,
    GUIDED_WRITE_CONTRACT_HEADER,
    guided_action_catalog,
    guided_write_contract,
)
from fnirs_flow.api.jobs import (
    STATUS_WAIT_MAX_SECONDS,
    ExecutionJobManager,
    TaskSubmissionConflict,
    status_read_request,
)
from fnirs_flow.api.router_dependencies import bind_router_context, current_job_manager, current_settings, current_store
from fnirs_flow.api.routers.packages import (
    archive_run_response,
    download_export_package_endpoint,
    export_package_response,
    prepare_export_response,
    read_export_package_response,
)
from fnirs_flow.api.routers.projects import _CREATION_KEY_PATTERN, ProjectCreateReceipt, create_project
from fnirs_flow.application.data_use_cases import discover_project_data
from fnirs_flow.application.errors import (
    ProjectDataNotReadyError,
    ProjectQuarantineError,
    ProjectRevisionConflictError,
    StaleCompiledPlanError,
)
from fnirs_flow.application.guided_contract import GUIDED_ATTEMPT_ID_PATTERN, has_guided_formal_scope
from fnirs_flow.application.guided_task import (
    GUIDED_DATASETS,
    GUIDED_SHORT_CHANNEL_ID,
    GuidedBatchPreflight,
    GuidedBindingMismatchError,
    GuidedFullPreflightRead,
    GuidedSnapshotDesign,
    GuidedTaskChoice,
    GuidedTaskConditionError,
    GuidedTaskDataUnboundError,
    GuidedTaskRecordUnavailableError,
    GuidedTaskStart,
    GuidedTaskStatus,
    get_guided_task,
    guided_snapshot_design,
    preflight_guided_records,
    read_guided_full_preflight,
    start_guided_task,
)
from fnirs_flow.application.models import (
    ConfirmedExportResult,
    ExecutionJobDetail,
    ExecutionJobRead,
    ExecutionJobReceipt,
    ExecutionJobView,
    ExecutionPreviewReceipt,
    ExportConfirmation,
    ExportPreview,
    ExportPreviewRequest,
    ExportRequest,
    ExportResult,
    ProjectCreate,
    RunArchiveRequest,
    RunArchiveResult,
    RunExportLookup,
)
from fnirs_flow.application.task_confirmation import (
    TaskApprovalRequest,
    TaskConfirmation,
    TaskConfirmationError,
    TaskConfirmationSummary,
    TaskPlan,
    TaskPlanNotPreparedError,
    TaskPlanReview,
    TaskPreparationMismatchError,
    check_confirmation,
    confirm_task_with_revision,
    get_confirmation,
    prepare_guided_task,
    read_prepared_task,
    read_task_plan,
)
from fnirs_flow.application.task_preview import TaskPreviewRead, TaskPreviewRequest, prepare_task_preview
from fnirs_flow.execution.preview_timeline import TIMELINE_ARTIFACT, PreviewTimelinePage, read_preview_timeline
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.project_bundle import ProjectBundleCapacityError
from fnirs_flow.infrastructure.project_store import ProjectStore

router = APIRouter(dependencies=[Depends(bind_router_context)])
_HISTORY_PAGE_SIZE = 6
_HISTORY_RECORD_IDS_BYTES = 512
GuidedRunIdQuery = Annotated[str, Query(min_length=1, max_length=200, pattern=GUIDED_ATTEMPT_ID_PATTERN)]


def _mark_guided_read_v1(response: Response) -> None:
    response.headers[GUIDED_READ_VERSION_HEADER] = "1"


def _accept_query(*names: str, repeated: tuple[str, ...] = ()):
    allowed = frozenset(names)

    async def check(request: Request) -> None:
        unexpected = sorted(set(request.query_params) - allowed)
        if unexpected:
            raise HTTPException(status_code=422, detail="The request has unsupported query parameters.")
        if any(len(request.query_params.getlist(name)) > 1 for name in names if name not in repeated):
            raise HTTPException(status_code=422, detail="A query parameter appears more than once.")

    return Depends(check)


def _check_guided_write(action: str):
    async def require_contract(request: Request, response: Response) -> None:
        _require_guided_enabled()
        definition = guided_action_catalog(request.app.openapi(), only=action, include_host=True)
        supplied = request.headers.get(GUIDED_WRITE_CONTRACT_HEADER)
        if not definition or not supplied or supplied != guided_write_contract(definition[0]):
            raise HTTPException(status_code=412, detail={"code": "GUIDED_WRITE_CONTRACT_MISMATCH"})
        response.headers[GUIDED_WRITE_CONTRACT_HEADER] = supplied

    return Depends(require_contract)


class GuidedBindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class GuidedProjectCreate(ProjectCreate):
    model_config = ConfigDict(extra="forbid")


class GuidedPrepareRequest(GuidedTaskChoice):
    model_config = ConfigDict(extra="forbid")


class GuidedRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(min_length=1, max_length=200, pattern=GUIDED_ATTEMPT_ID_PATTERN)
    confirmation_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1, max_length=200)


class GuidedExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str = Field(min_length=1, max_length=200, pattern=GUIDED_ATTEMPT_ID_PATTERN)


class GuidedExportConfirmation(ExportConfirmation):
    run_id: str = Field(min_length=1, max_length=200, pattern=GUIDED_ATTEMPT_ID_PATTERN)


class GuidedEmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _approved_preview(job: ExecutionJobRead) -> bool:
    return bool(job.confirmation_id and job.submission_scope.startswith("preview:")
                and job.submission_scope.removeprefix("preview:"))


class GuidedHistoryAttempt(BaseModel):
    attempt_id: str
    kind: Literal["preview", "formal"]
    status: str
    created_at: str
    completed_at: str | None
    status_url: str
    confirmation_id: str | None
    snapshot_id: str | None
    preview_id: str | None = None
    total_runs: int | None
    successful: int | None
    failed: int | None
    completed_record_ids: list[str] | None
    short_channel_completed: int | None
    snapshot_design: GuidedSnapshotDesign | None = None
    preview: ExecutionPreviewReceipt | None = None
    next_request: dict[str, Any]


class GuidedHistoryPage(BaseModel):
    project_id: str
    attempts: list[GuidedHistoryAttempt]
    next_before: str | None


ConfirmationStatus = Literal["missing", "stale", "current"]


class GuidedConfirmationStatus(BaseModel):
    status: ConfirmationStatus
    revision: int
    plan_revision: int | None
    next_action: Literal["preview"] | None = None
    next_request: dict[str, Any] | None = None


class GuidedConfirmationRead(GuidedConfirmationStatus):
    confirmation: TaskConfirmation | None


class GuidedConfirmationStatusReceipt(GuidedConfirmationStatus):
    confirmation: TaskConfirmationSummary | None
    view: Literal["receipt"] = "receipt"
    details_url: str


class GuidedPlanReceipt(TaskPlan):
    next_action: Literal["confirm"] = "confirm"
    next_request: dict[str, Any]


class GuidedPlanReviewReceipt(TaskPlanReview):
    view: Literal["receipt"]
    details_url: str
    next_action: Literal["confirm"] = "confirm"
    next_request: dict[str, Any]


def _plan_receipt(
    plan: TaskPlan, project_id: str, *, view: Literal["full", "receipt"],
) -> GuidedPlanReceipt | GuidedPlanReviewReceipt:
    task_path = f"/api/projects/{project_id}/guided-task"
    next_request = {
        "action": "confirm_task",
        "method": "POST",
        "path": f"{task_path}/confirmation",
        "body": {
            "plan_id": plan.plan_id,
            "preview_record_id": plan.preview_record_id,
            "formal_record_ids": plan.formal_record_ids,
        },
        "required_fields": ["approved_by"],
    }
    if view == "receipt":
        return GuidedPlanReviewReceipt(
            **plan.model_dump(exclude={"input_files"}), view="receipt",
            details_url=f"{task_path}/plan", next_request=next_request,
        )
    return GuidedPlanReceipt(**plan.model_dump(), next_request=next_request)


ConfirmationNextAction = Literal["preview", "read_confirmation"]


class GuidedConfirmationReceipt(BaseModel):
    confirmation: TaskConfirmation
    revision: int
    plan_revision: int
    next_action: ConfirmationNextAction
    next_request: dict[str, Any]


class GuidedConfirmationSummaryReceipt(BaseModel):
    view: Literal["receipt"]
    details_url: str
    confirmation: TaskConfirmationSummary
    revision: int
    plan_revision: int
    next_action: ConfirmationNextAction
    next_request: dict[str, Any]


def _preview_request(project_id: str, confirmation: TaskConfirmation) -> dict[str, Any]:
    return {
        "action": "start_preview",
        "method": "POST",
        "path": f"/api/projects/{project_id}/guided-task/previews",
        "body": {"record_id": confirmation.plan.preview_record_id,
                 "confirmation_id": confirmation.confirmation_id},
        "required_fields": ["idempotency_key"],
    }


def _confirmation_read_request(project_id: str, view: Literal["full", "receipt"]) -> dict[str, Any]:
    return {
        "action": "read_confirmation", "method": "GET",
        "path": f"/api/projects/{project_id}/guided-task/confirmation", "arguments": {"view": view},
    }


def _submission_read_request(project_id: str) -> dict[str, Any]:
    return {
        "action": "recover_submission", "method": "GET", "path": f"/api/projects/{project_id}/guided-task/submission",
        "arguments": {"view": "receipt"}, "required_fields": ["idempotency_key"],
    }


def _conflict(project_id: str, exc: ProjectRevisionConflictError) -> HTTPException:
    return api_error(409, "PROJECT_REVISION_CONFLICT", str(exc), "guided_task", recoverable=True,
                     suggested_action="Read the guided task and use its current revision",
                     current_revision=exc.current_revision, next_request={
                         "action": "read_task_state", "method": "GET",
                         "path": f"/api/projects/{project_id}/guided-task",
                     })


def _confirmation_error(exc: Exception, *, project_id: str | None = None) -> HTTPException:
    if isinstance(exc, ProjectBundleCapacityError):
        return project_capacity_error(exc, "guided_task")
    recovery = {}
    if project_id is not None:
        recovery["next_request"] = {
            "action": "read_task_plan", "method": "GET", "path": f"/api/projects/{project_id}/guided-task/plan",
            "arguments": {"view": "receipt"},
        }
    return api_error(409, "TASK_CONFIRMATION_STALE", str(exc), "guided_task", recoverable=True,
                     suggested_action="Read the effective plan and confirm the data and analysis again", **recovery)


def _submission_conflict(project_id: str) -> HTTPException:
    return api_error(409, "TASK_SUBMISSION_CONFLICT", "The key belongs to a different task submission.",
                     "guided_task", recoverable=True, suggested_action="Read the receipt for the original submission",
                     next_request=_submission_read_request(project_id))


def _unbound_data(exc: GuidedTaskDataUnboundError) -> HTTPException:
    return api_error(409, "TASK_DATA_UNBOUND", str(exc), "guided_task", recoverable=True,
                     suggested_action="Call the returned bind request with the current revision",
                     next_request=exc.next_request)


def _existing_submission(
    jobs: ExecutionJobManager, project_id: str, key: str, confirmation_id: str, scope: str,
    *, resolve_artifacts: bool = True,
) -> ExecutionJobRead | None:
    prior = jobs.find_submission(project_id, key, resolve_artifacts=resolve_artifacts)
    if prior is not None and (prior.confirmation_id != confirmation_id or prior.submission_scope != scope):
        raise _submission_conflict(project_id)
    return prior


@router.get("/api/guided-task")
async def guided_task_capability() -> dict[str, bool]:
    return {"enabled": os.environ.get("FNIRS_GUIDED_TASK", "1") == "1"}


@router.get("/api/guided-task/actions")
async def guided_task_actions(
    request: Request, only: str | None = None, audience: Literal["model", "host"] = "model",
) -> dict[str, object]:
    enabled = os.environ.get("FNIRS_GUIDED_TASK", "1") == "1"
    if enabled and audience == "host":
        require_guided_operator(request)
    actions = (
        guided_action_catalog(request.app.openapi(), only=only, include_host=audience == "host") if enabled else []
    )
    result: dict[str, object] = {
        "enabled": enabled, "actions": actions,
    }
    if actions and only == "create_project":
        result["creation_receipt"] = "/api/projects/creation/receipt"
    if enabled and only in {"start_preview", "start_formal", "read_preview", "read_formal"}:
        result["status_wait_max_seconds"] = STATUS_WAIT_MAX_SECONDS
    return result


def _require_guided_enabled() -> None:
    if os.environ.get("FNIRS_GUIDED_TASK", "1") != "1":
        raise HTTPException(status_code=404, detail="Guided task is disabled.")


@router.post("/api/guided-task/projects", dependencies=[Depends(require_guided_operator), _accept_query()])
async def guided_create_project(
    data: GuidedProjectCreate, request: Request,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key", pattern=_CREATION_KEY_PATTERN),
) -> ProjectCreateReceipt:
    _require_guided_enabled()
    return await create_project(data, request, idempotency_key)


def _guided_store_and_revision(project_id: str) -> tuple[ProjectStore, int]:
    _require_guided_enabled()
    store = cast(ProjectStore, current_store())
    revision = _read_project_revision(store, project_id)
    root = store.get_project_data_root(project_id)
    if root:
        resolve_authorized_data_root(root, current_settings())
    for dataset_id in GUIDED_DATASETS.values():
        binding = store.get_dataset_binding(dataset_id, project_id=project_id, legacy_fallback=False)
        if binding is not None:
            resolve_authorized_data_root(str(binding), current_settings())
    return store, revision


def _guided_store(project_id: str) -> ProjectStore:
    return _guided_store_and_revision(project_id)[0]


def _read_project_revision(store: ProjectStore, project_id: str) -> int:
    project = store.get(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project.revision


async def _read_committed_setup(store: ProjectStore, project_id: str, base_revision: int) -> GuidedTaskStatus:
    state = await run_in_threadpool(get_guided_task, store, project_id)
    if state.revision != base_revision + 1:
        raise ProjectRevisionConflictError(state.revision, base_revision + 1)
    return state


@router.get("/api/projects/{project_id}/guided-task",
            dependencies=[_accept_query("record_id", "record_ids", repeated=("record_ids",))])
@router.get("/api/projects/{project_id}/guided-task/read/v1/state", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1),
                          _accept_query("record_id", "record_ids", repeated=("record_ids",))])
async def guided_task_status(
    project_id: str, record_id: str = "", record_ids: list[str] = Query(default_factory=list),
) -> GuidedTaskStatus | GuidedBatchPreflight:
    store = _guided_store(project_id)
    try:
        if record_ids:
            if record_id:
                raise ValueError("Use record_id or record_ids for preflight.")
            return await run_in_threadpool(preflight_guided_records, store, project_id, record_ids)
        return await run_in_threadpool(get_guided_task, store, project_id, record_id)
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except GuidedTaskDataUnboundError as exc:
        raise _unbound_data(exc) from exc
    except GuidedTaskRecordUnavailableError as exc:
        record = exc.record_id
        raise api_error(
            422, "TASK_RECORD_UNAVAILABLE", str(exc),
            "guided_task", recoverable=True, record_id=record if len(record.encode()) <= 512 else None,
            suggested_action="Read the bound records and use the exact record ID for the intended recording",
            next_request={"action": "read_task_state", "method": "GET",
                          "path": f"/api/projects/{project_id}/guided-task", "arguments": {}},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/projects/{project_id}/guided-task/read/v1/preflight", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1)])
async def guided_full_preflight(project_id: str) -> GuidedFullPreflightRead:
    store = _guided_store(project_id)
    try:
        return await run_in_threadpool(read_guided_full_preflight, store, project_id)
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/projects/{project_id}/guided-task/read/v1/binding-preflight", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1)])
async def guided_binding_preflight(
    project_id: str,
    base_revision: Annotated[int, Query(ge=0)],
    request_sha256: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
) -> GuidedFullPreflightRead:
    store = _guided_store(project_id)
    try:
        return await run_in_threadpool(
            read_guided_full_preflight, store, project_id, expected_binding=(base_revision, request_sha256),
        )
    except GuidedBindingMismatchError as exc:
        raise api_error(409, "TASK_BINDING_MISMATCH", str(exc), "guided_task", recoverable=True,
                        suggested_action="Read the current binding before proceeding", current_revision=exc.revision,
                        next_request={"action": "read_task_state", "method": "GET",
                                      "path": f"/api/projects/{project_id}/guided-task"}) from exc
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/projects/{project_id}/guided-task", response_model=GuidedTaskStatus,
             dependencies=[_accept_query()])
@router.post("/api/projects/{project_id}/guided-task/write/v1/start", response_model=GuidedTaskStatus,
             include_in_schema=False, dependencies=[_check_guided_write("start_guided_task"), _accept_query()])
async def guided_task_start(project_id: str, request: GuidedTaskStart) -> GuidedTaskStatus:
    store = _guided_store(project_id)
    try:
        await run_in_threadpool(start_guided_task, store, project_id, request)
        return await _read_committed_setup(store, project_id, request.revision)
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/projects/{project_id}/guided-task/bind", response_model=GuidedTaskStatus,
             dependencies=[_accept_query()])
@router.post("/api/projects/{project_id}/guided-task/write/v1/bind", response_model=GuidedTaskStatus,
             include_in_schema=False, dependencies=[_check_guided_write("bind_task_data"), _accept_query()])
async def guided_bind(project_id: str, request: GuidedBindRequest) -> GuidedTaskStatus:
    store = _guided_store(project_id)
    try:
        state = await run_in_threadpool(get_guided_task, store, project_id)
        if not state.active:
            raise api_error(409, "TASK_NOT_STARTED", "Start the guided task before binding data.", "guided_task",
                            recoverable=True, suggested_action="Read the current state and use its start request",
                            next_request=state.next_request)
        root = resolve_authorized_data_root(store.get_project_data_root(project_id), current_settings())
        await run_in_threadpool(discover_project_data, store, project_id, state.dataset_id,
                                data_root=root, base_revision=request.revision, guided_bind=True)
        return await _read_committed_setup(store, project_id, request.revision)
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/projects/{project_id}/guided-task/prepare", dependencies=[_accept_query("view")])
@router.post("/api/projects/{project_id}/guided-task/write/v1/prepare", include_in_schema=False,
             dependencies=[_check_guided_write("prepare_task"), _accept_query("view")])
async def guided_prepare(
    project_id: str, choice: GuidedPrepareRequest, view: Literal["full", "receipt"] = "full",
) -> GuidedPlanReceipt | GuidedPlanReviewReceipt:
    store = _guided_store(project_id)
    try:
        plan = await run_in_threadpool(prepare_guided_task, store, project_id, choice)
        return _plan_receipt(plan, project_id, view=view)
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except GuidedTaskDataUnboundError as exc:
        raise _unbound_data(exc) from exc
    except GuidedTaskConditionError as exc:
        conditions = exc.allowed_conditions
        details: dict[str, Any] = {
            "next_request": {"action": "read_task_state", "method": "GET",
                             "path": f"/api/projects/{project_id}/guided-task",
                             "arguments": {"record_id": choice.record_id}},
        }
        if len(json.dumps(conditions).encode()) <= 4096:
            details["allowed_conditions"] = conditions
        raise api_error(422, "TASK_CONDITION_INVALID", str(exc), "guided_task", recoverable=True,
                        suggested_action="Read the recording's exact condition labels before preparing the task",
                        **details) from exc
    except ProjectBundleCapacityError as exc:
        raise project_capacity_error(exc, "guided_task") from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/api/projects/{project_id}/guided-task/plan", dependencies=[_accept_query("view")])
@router.get("/api/projects/{project_id}/guided-task/read/v1/plan", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1), _accept_query("view")])
async def guided_plan(
    project_id: str, view: Literal["full", "receipt"] = "full",
) -> GuidedPlanReceipt | GuidedPlanReviewReceipt:
    try:
        plan = await run_in_threadpool(read_task_plan, _guided_store(project_id), project_id)
        return _plan_receipt(plan, project_id, view=view)
    except GuidedTaskDataUnboundError as exc:
        raise _unbound_data(exc) from exc
    except TaskPlanNotPreparedError as exc:
        raise api_error(409, "TASK_PLAN_NOT_PREPARED", "The guided task has no prepared plan.",
                        "guided_task", recoverable=True, current_revision=exc.revision,
                        suggested_action="Preflight the authorized recording, then prepare the model",
                        next_request=exc.next_request) from exc
    except (ValueError, OSError) as exc:
        raise _confirmation_error(exc) from exc


class GuidedPreparationRead(BaseModel):
    project_id: str
    revision: int
    status: Literal["pending", "prepared"]
    request_sha256: str | None = None
    plan: GuidedPlanReceipt | GuidedPlanReviewReceipt | None = None


@router.get("/api/projects/{project_id}/guided-task/read/v1/preparation", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1)])
async def guided_preparation(
    project_id: str,
    base_revision: Annotated[int, Query(ge=0)],
    request_sha256: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    view: Literal["full", "receipt"] = "full",
) -> GuidedPreparationRead:
    store = _guided_store(project_id)
    try:
        plan = await run_in_threadpool(read_prepared_task, store, project_id, base_revision, request_sha256)
    except TaskPreparationMismatchError as exc:
        raise api_error(409, "TASK_PREPARATION_MISMATCH", str(exc), "guided_task", recoverable=True,
                        suggested_action="Read the current task plan before proceeding", current_revision=exc.revision,
                        next_request={"action": "read_task_plan", "method": "GET",
                                      "path": f"/api/projects/{project_id}/guided-task/plan",
                                      "arguments": {"view": view}}) from exc
    except ProjectRevisionConflictError as exc:
        raise _conflict(project_id, exc) from exc
    except GuidedTaskDataUnboundError as exc:
        raise _unbound_data(exc) from exc
    except (ValueError, OSError) as exc:
        raise _confirmation_error(exc, project_id=project_id) from exc
    if plan is None:
        return GuidedPreparationRead(project_id=project_id, revision=base_revision, status="pending")
    return GuidedPreparationRead(project_id=project_id, revision=plan.revision, status="prepared",
                                 request_sha256=request_sha256, plan=_plan_receipt(plan, project_id, view=view))


@router.get("/api/projects/{project_id}/guided-task/confirmation", dependencies=[_accept_query("view")])
@router.get("/api/projects/{project_id}/guided-task/read/v1/confirmation", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1), _accept_query("view")])
async def guided_confirmation(
    project_id: str, view: Literal["full", "receipt"] = "full",
) -> GuidedConfirmationRead | GuidedConfirmationStatusReceipt:
    store, revision = _guided_store_and_revision(project_id)
    for _ in range(2):
        initial_revision = revision
        confirmation = await run_in_threadpool(get_confirmation, store, project_id)
        status: ConfirmationStatus = "missing"
        if confirmation:
            try:
                await run_in_threadpool(check_confirmation, store, project_id, confirmation.confirmation_id)
            except TaskConfirmationError:
                status = "stale"
            else:
                status = "current"
        revision = _read_project_revision(store, project_id)
        if revision == initial_revision:
            break
    else:
        raise api_error(
            409, "PROJECT_REVISION_CONFLICT", "The project changed while checking its confirmation.", "guided_task",
            recoverable=True, suggested_action="Read the current confirmation again", current_revision=revision,
            next_request=_confirmation_read_request(project_id, view),
        )
    next_request = _preview_request(project_id, confirmation) if status == "current" and confirmation else None
    if view == "receipt":
        summary = TaskConfirmationSummary.model_validate(confirmation, from_attributes=True) if confirmation else None
        return GuidedConfirmationStatusReceipt(
            confirmation=summary,
            status=status, revision=revision, details_url=f"/api/projects/{project_id}/guided-task/confirmation",
            plan_revision=confirmation.plan.revision if confirmation else None,
            next_action="preview" if next_request else None, next_request=next_request,
        )
    return GuidedConfirmationRead(
        confirmation=confirmation, status=status, revision=revision,
        plan_revision=confirmation.plan.revision if confirmation else None,
        next_action="preview" if next_request else None, next_request=next_request,
    )


@router.post("/api/projects/{project_id}/guided-task/confirmation", dependencies=[_accept_query("view")])
@router.post("/api/projects/{project_id}/guided-task/write/v1/confirmation", include_in_schema=False,
             dependencies=[_check_guided_write("confirm_task"), _accept_query("view")])
async def guided_confirm(
    project_id: str, request: TaskApprovalRequest,
    view: Literal["full", "receipt"] = "full",
) -> GuidedConfirmationReceipt | GuidedConfirmationSummaryReceipt:
    store = _guided_store(project_id)
    try:
        confirmation, revision = await run_in_threadpool(confirm_task_with_revision, store, project_id, request)
        task_path = f"/api/projects/{project_id}/guided-task"
        next_action: ConfirmationNextAction
        if _read_project_revision(store, project_id) == revision:
            next_action = "preview"
            next_request = _preview_request(project_id, confirmation)
        else:
            next_action = "read_confirmation"
            next_request = _confirmation_read_request(project_id, view)
        if view == "receipt":
            return GuidedConfirmationSummaryReceipt(
                view="receipt", details_url=f"{task_path}/confirmation",
                confirmation=TaskConfirmationSummary.model_validate(confirmation, from_attributes=True),
                revision=revision, plan_revision=confirmation.plan.revision,
                next_action=next_action, next_request=next_request,
            )
        return GuidedConfirmationReceipt(
            confirmation=confirmation, revision=revision, plan_revision=confirmation.plan.revision,
            next_action=next_action, next_request=next_request,
        )
    except GuidedTaskDataUnboundError as exc:
        raise _unbound_data(exc) from exc
    except (ValueError, OSError) as exc:
        raise _confirmation_error(exc, project_id=project_id) from exc


@router.post("/api/projects/{project_id}/guided-task/previews", status_code=202, dependencies=[_accept_query("view")])
@router.post("/api/projects/{project_id}/guided-task/write/v1/preview", status_code=202, include_in_schema=False,
             dependencies=[_check_guided_write("start_preview"), _accept_query("view")])
async def guided_preview_start(
    project_id: str, request: TaskPreviewRequest, view: ExecutionJobView = "full",
) -> TaskPreviewRead | ExecutionJobReceipt:
    store, initial_revision = _guided_store_and_revision(project_id)
    jobs = current_job_manager()
    submission_scope = f"preview:{request.record_id}"
    try:
        prior = _existing_submission(
            jobs, project_id, request.idempotency_key, request.confirmation_id, submission_scope,
            resolve_artifacts=view == "full",
        )
        if prior is not None:
            return jobs.describe_receipt(prior) if view == "receipt" else jobs.describe_preview(prior)
        _, plan, _ = await run_in_threadpool(check_confirmation, store, project_id, request.confirmation_id)
        if request.record_id != plan.preview_record_id:
            raise TaskConfirmationError("The preview record is outside the confirmed scope.")
        scope = await run_in_threadpool(prepare_task_preview, store, project_id, request.record_id)
        job = await run_in_threadpool(
            jobs.create, project_id, preview_scope=scope, confirmation_id=request.confirmation_id,
            idempotency_key=request.idempotency_key,
            submission_scope=submission_scope, checked_confirmation_revision=initial_revision,
        )
        return jobs.describe_receipt(job) if view == "receipt" else jobs.describe_preview(job)
    except TaskConfirmationError as exc:
        raise _confirmation_error(exc, project_id=project_id) from exc
    except TaskSubmissionConflict as exc:
        raise _submission_conflict(project_id) from exc
    except GuidedTaskDataUnboundError as exc:
        raise _unbound_data(exc) from exc
    except (StaleCompiledPlanError, ProjectQuarantineError, ProjectDataNotReadyError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/projects/{project_id}/guided-task/runs", status_code=202, dependencies=[_accept_query("view")])
@router.post("/api/projects/{project_id}/guided-task/write/v1/formal", status_code=202, include_in_schema=False,
             dependencies=[_check_guided_write("start_formal"), _accept_query("view")])
async def guided_run(
    project_id: str, request: GuidedRunRequest, view: ExecutionJobView = "full",
) -> ExecutionJobDetail | ExecutionJobReceipt:
    store, initial_revision = _guided_store_and_revision(project_id)
    jobs = current_job_manager()
    submission_scope = f"formal:{request.preview_id}"
    prior = _existing_submission(
        jobs, project_id, request.idempotency_key, request.confirmation_id, submission_scope,
        resolve_artifacts=view == "full",
    )
    if prior is not None:
        return jobs.describe_receipt(prior) if view == "receipt" else jobs.describe_detail(prior)
    try:
        _, plan, _ = await run_in_threadpool(check_confirmation, store, project_id, request.confirmation_id)
        preview = jobs.get(project_id, request.preview_id, preview=True, resolve_artifacts=False)
        if (
            preview is None or preview.confirmation_id != request.confirmation_id
            or preview.submission_scope != f"preview:{plan.preview_record_id}"
        ):
            raise api_error(
                409, "TASK_PREVIEW_REQUIRED", "Complete a successful preview under this confirmation before the batch.",
                "guided_task", recoverable=True,
                suggested_action="Read the current confirmation to find the approved preview scope",
                next_request=_confirmation_read_request(project_id, "receipt"),
            )
        if preview.status != "completed" or preview.result is None or preview.result.successful != 1:
            raise api_error(
                409, "TASK_PREVIEW_REQUIRED", "Complete a successful preview under this confirmation before the batch.",
                "guided_task", recoverable=True, suggested_action="Read the preview status and diagnostics",
                next_request=status_read_request(preview, preview=True),
            )
        job = await run_in_threadpool(
            jobs.create, project_id, confirmation_id=request.confirmation_id,
            idempotency_key=request.idempotency_key, submission_scope=submission_scope,
            checked_confirmation_revision=initial_revision,
        )
        return jobs.describe_receipt(job) if view == "receipt" else jobs.describe_detail(job)
    except TaskSubmissionConflict as exc:
        raise _submission_conflict(project_id) from exc
    except (ValueError, OSError) as exc:
        raise _confirmation_error(exc, project_id=project_id) from exc


@router.get("/api/projects/{project_id}/guided-task/submission",
            dependencies=[_accept_query("idempotency_key", "view")])
@router.get("/api/projects/{project_id}/guided-task/read/v1/submission", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1), _accept_query("idempotency_key", "view")])
async def guided_submission(
    project_id: str, idempotency_key: str = Query(min_length=1, max_length=200), view: ExecutionJobView = "full",
) -> ExecutionJobDetail | ExecutionJobReceipt:
    _guided_store(project_id)
    jobs = current_job_manager()
    job = jobs.find_submission(project_id, idempotency_key, resolve_artifacts=view == "full")
    if job is None or not (
        _approved_preview(job) or has_guided_formal_scope(job.confirmation_id, job.submission_scope)
    ):
        raise api_error(404, "TASK_SUBMISSION_NOT_FOUND", "No receipt was found for this submission.",
                        "guided_task", recoverable=True,
                        suggested_action="Check the project and the original submission key",
                        next_request=_submission_read_request(project_id))
    return jobs.describe_receipt(job) if view == "receipt" else jobs.describe_detail(job)


def _guided_history(
    store: ProjectStore, jobs: ExecutionJobManager, project_id: str, before: str | None,
) -> GuidedHistoryPage:
    previews = {job.attempt_id: job for job in jobs.list(project_id, preview=True) if _approved_preview(job)}
    formal = [job for job in jobs.list(project_id, resolve_artifacts=False)
              if has_guided_formal_scope(job.confirmation_id, job.submission_scope)]
    ordered = sorted([*previews.values(), *formal], key=lambda job: (job.created_at, job.attempt_id), reverse=True)
    if before is not None:
        cursor = next((i for i, job in enumerate(ordered) if job.attempt_id == before), None)
        if cursor is None:
            raise HTTPException(status_code=404, detail="History cursor not found in this project.")
        ordered = ordered[cursor + 1:]
    page = ordered[:_HISTORY_PAGE_SIZE]
    snapshots = {}
    if any(job.snapshot_id for job in page):
        snapshots = {
            row["snapshot_id"]: row["flow"] for row in store.get_project_snapshots(project_id)
            if row.get("snapshot_id") and isinstance(row.get("flow"), dict)
        }
    attempts = []
    for job in page:
        preview = job.attempt_id in previews
        flow = snapshots.get(job.snapshot_id)
        design = guided_snapshot_design(flow) if not preview and flow else None
        next_request = jobs.formal_export_request(job) if design else None
        result = job.result
        completed_records = None
        short_channel_completed = None
        if result is not None:
            completed = [run for run in result.runs if run.status == "completed"]
            record_ids = [run.run_id for run in completed]
            if len(set(record_ids)) == len(completed) == result.successful:
                if len(json.dumps(record_ids, ensure_ascii=True)) <= _HISTORY_RECORD_IDS_BYTES:
                    completed_records = record_ids
                if design is not None and design.short_channel == "apply":
                    short_channel_completed = sum(
                        any(atom.atom_id == GUIDED_SHORT_CHANNEL_ID and atom.status == "completed"
                            for atom in run.atom_results)
                        for run in completed
                    )
        if next_request is None:
            next_request = status_read_request(job, preview=preview)
        attempts.append(GuidedHistoryAttempt(
            attempt_id=job.attempt_id, kind="preview" if preview else "formal", status=job.status,
            created_at=job.created_at, completed_at=job.completed_at or None, status_url=job.status_url,
            confirmation_id=job.confirmation_id or None, snapshot_id=job.snapshot_id or None,
            preview_id=None if preview else job.submission_scope.removeprefix("formal:"),
            total_runs=result.total_runs if result else None,
            successful=result.successful if result else None, failed=result.failed if result else None,
            completed_record_ids=completed_records, short_channel_completed=short_channel_completed,
            snapshot_design=design,
            preview=jobs.describe_receipt(job).preview if preview else None,
            next_request=next_request,
        ))
    return GuidedHistoryPage(
        project_id=project_id, attempts=attempts, next_before=page[-1].attempt_id if len(ordered) > len(page) else None,
    )


@router.get("/api/projects/{project_id}/guided-task/history", dependencies=[_accept_query("before")])
async def guided_history(
    project_id: str, before: str | None = Query(None, min_length=1, max_length=200),
) -> GuidedHistoryPage:
    return await run_in_threadpool(
        _guided_history, _guided_store(project_id), current_job_manager(), project_id, before,
    )


@router.get("/api/projects/{project_id}/guided-task/previews", response_model=list[TaskPreviewRead])
async def guided_preview_list(project_id: str) -> list[TaskPreviewRead]:
    _guided_store(project_id)
    jobs = current_job_manager()
    return [jobs.describe_preview(job) for job in jobs.list(project_id, preview=True) if _approved_preview(job)]


@router.get("/api/projects/{project_id}/guided-task/previews/{attempt_id}",
            dependencies=[_accept_query("view", "wait_seconds")])
@router.get("/api/projects/{project_id}/guided-task/read/v1/previews/{attempt_id}", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1), _accept_query("view", "wait_seconds")])
async def guided_preview_status(
    project_id: str, attempt_id: str, view: ExecutionJobView = "full",
    wait_seconds: Annotated[
        float, Query(ge=0, le=STATUS_WAIT_MAX_SECONDS, description="Wait for a locally executing preview."),
    ] = 0.0,
) -> TaskPreviewRead | ExecutionJobReceipt:
    _guided_store(project_id)
    jobs = current_job_manager()
    job = await jobs.wait_for_status(
        project_id, attempt_id, preview=True, seconds=wait_seconds, resolve_artifacts=view == "full",
    )
    if job is None or not _approved_preview(job):
        raise HTTPException(status_code=404, detail="Preview not found.")
    return jobs.describe_receipt(job) if view == "receipt" else jobs.describe_preview(job)


@router.get("/api/projects/{project_id}/guided-task/attempts/{attempt_id}",
            dependencies=[_accept_query("view", "wait_seconds")])
@router.get("/api/projects/{project_id}/guided-task/read/v1/attempts/{attempt_id}", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1), _accept_query("view", "wait_seconds")])
async def guided_formal_status_read(
    project_id: str, attempt_id: str, view: ExecutionJobView = "full",
    wait_seconds: Annotated[float, Query(ge=0, le=STATUS_WAIT_MAX_SECONDS)] = 0.0,
) -> ExecutionJobDetail | ExecutionJobReceipt:
    _guided_store(project_id)
    jobs = current_job_manager()
    job = jobs.get(project_id, attempt_id, resolve_artifacts=False)
    if job is None or not has_guided_formal_scope(job.confirmation_id, job.submission_scope):
        raise api_error(404, "GUIDED_FORMAL_RUN_NOT_FOUND", "Guided formal run not found.", "guided_task",
                        recoverable=True, suggested_action="Choose a run from this project's Guided Task history")
    job = await jobs.wait_for_status(project_id, attempt_id, seconds=wait_seconds, resolve_artifacts=view == "full")
    if job is None:
        raise HTTPException(status_code=404, detail="Guided formal run not found.")
    return jobs.describe_receipt(job) if view == "receipt" else jobs.describe_detail(job)


@router.post("/api/projects/{project_id}/guided-task/export-package", response_model=ExportResult,
             dependencies=[_accept_query()])
async def guided_export(project_id: str, request: GuidedExportRequest) -> ExportResult:
    _guided_store(project_id)
    return await export_package_response(project_id, ExportRequest(run_id=request.run_id), guided_only=True)


@router.post("/api/projects/{project_id}/guided-task/export-package/preview", response_model=ExportPreview,
             dependencies=[_accept_query()])
async def guided_package_preview(project_id: str, request: GuidedExportRequest) -> Any:
    _guided_store(project_id)
    return await prepare_export_response(
        project_id, ExportRequest(run_id=request.run_id), guided_only=True,
        review=ExportPreviewRequest(run_id=request.run_id),
    )


@router.post("/api/projects/{project_id}/guided-task/export-package/confirm", response_model=ConfirmedExportResult,
             dependencies=[_accept_query()])
async def guided_package_confirm(project_id: str, request: GuidedExportConfirmation) -> ExportResult:
    _guided_store(project_id)
    return await export_package_response(
        project_id, ExportRequest(run_id=request.run_id), guided_only=True, confirmation=request,
    )


@router.get("/api/projects/{project_id}/guided-task/export-package", dependencies=[_accept_query("run_id")])
@router.get("/api/projects/{project_id}/guided-task/read/v1/export-package", include_in_schema=False,
            dependencies=[Depends(_mark_guided_read_v1), _accept_query("run_id")])
async def guided_export_read(project_id: str, run_id: GuidedRunIdQuery) -> RunExportLookup:
    _guided_store(project_id)
    return await read_export_package_response(project_id, run_id, guided_only=True)


@router.get("/api/projects/{project_id}/guided-task/export-package/download", response_class=FileResponse,
            dependencies=[_accept_query("run_id")])
async def guided_export_download(project_id: str, run_id: GuidedRunIdQuery) -> FileResponse:
    store = _guided_store(project_id)
    receipt = await read_export_package_response(project_id, run_id, guided_only=True)
    try:
        relative_file = Path(receipt.package_path).relative_to(store.get_run_package_dir(project_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Package not found.") from exc
    return await run_in_threadpool(download_export_package_endpoint, project_id, relative_file.as_posix())


@router.post("/api/projects/{project_id}/guided-task/attempts/{attempt_id}/archive",
             dependencies=[_accept_query()])
async def guided_archive(
    project_id: str, attempt_id: str, request: RunArchiveRequest,
) -> RunArchiveResult:
    _guided_store(project_id)
    return await archive_run_response(project_id, attempt_id, request, guided_only=True)


@router.post("/api/projects/{project_id}/guided-task/previews/{attempt_id}/cancel", response_model=TaskPreviewRead,
             dependencies=[_accept_query()])
async def guided_preview_cancel(
    project_id: str, attempt_id: str, request: GuidedEmptyRequest | None = None,
) -> TaskPreviewRead:
    _guided_store(project_id)
    jobs = current_job_manager()
    job = jobs.get(project_id, attempt_id, preview=True, resolve_artifacts=False)
    if job is None or not _approved_preview(job):
        raise HTTPException(status_code=404, detail="Preview not found.")
    job = jobs.cancel(project_id, attempt_id, preview=True)
    if job is None:
        raise HTTPException(status_code=404, detail="Preview not found.")
    return jobs.describe_preview(job)


def _completed_preview_artifact(project_id: str, attempt_id: str, path: str) -> Path:
    _guided_store(project_id)
    jobs = current_job_manager()
    job = jobs.get(project_id, attempt_id, preview=True)
    if job is None or not _approved_preview(job) or job.status != "completed" or job.result is None:
        raise HTTPException(status_code=404, detail="Completed preview not found.")
    checksums = {
        artifact.checksum for run in job.result.runs for artifact in run.artifacts if artifact.relative_path == path
    }
    if not checksums:
        raise HTTPException(status_code=404, detail="Preview artifact not found.")
    root: Path = jobs.preview_output_dir(project_id, attempt_id).resolve()
    artifact_path = (root / path).resolve()
    if not artifact_path.is_relative_to(root) or not artifact_path.is_file():
        raise HTTPException(status_code=404, detail="Preview artifact not found.")
    if checksums != {sha256_file(artifact_path)}:
        raise HTTPException(status_code=409, detail="The preview artifact does not match the completed run.")
    return artifact_path


@router.get("/api/projects/{project_id}/guided-task/previews/{attempt_id}/artifact")
async def guided_preview_artifact(project_id: str, attempt_id: str, path: str) -> FileResponse:
    artifact_path = _completed_preview_artifact(project_id, attempt_id, path)
    return FileResponse(artifact_path, filename=artifact_path.name, media_type="application/octet-stream")


@router.get("/api/projects/{project_id}/guided-task/previews/{attempt_id}/timeline", response_model=PreviewTimelinePage)
async def guided_preview_timeline(
    project_id: str,
    attempt_id: str,
    start_s: float = Query(0, ge=0, allow_inf_nan=False),
    end_s: float | None = Query(None, gt=0, allow_inf_nan=False),
    offset: int = Query(0, ge=0, le=2**31 - 1),
) -> PreviewTimelinePage:
    artifact = _completed_preview_artifact(project_id, attempt_id, TIMELINE_ARTIFACT)
    try:
        return await run_in_threadpool(read_preview_timeline, artifact, start_s, end_s, offset)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
