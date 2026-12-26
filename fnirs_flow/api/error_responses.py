"""Stable API error envelopes and concurrency exception handlers."""

from __future__ import annotations

import json
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse, Response

from fnirs_flow.api.exceptions import (
    FlowVersionConflictError,
    ProjectBusyError,
    ProjectLockTimeoutError,
    ProjectRevisionConflictError,
    ProjectTransactionError,
)
from fnirs_flow.application.errors import ProjectReadOnlyError
from fnirs_flow.infrastructure.project_bundle import ProjectBundleCapacityError

_TASK_ERROR_BYTES = 8192


async def flow_version_conflict_handler(_request: Request, error: Exception) -> JSONResponse:
    exc = cast(FlowVersionConflictError, error)
    return JSONResponse(status_code=409, content={
        "code": "FLOW_VERSION_CONFLICT", "message": str(exc), "stage": "save", "recoverable": True,
        "suggested_action": "Keep your draft; reload the saved Flow or save the draft in a fork",
        "current_version": exc.current_version, "requested_version": exc.requested_version,
    })


def api_error(
    status_code: int,
    code: str,
    message: str,
    stage: str,
    *,
    recoverable: bool,
    suggested_action: str,
    **details: object,
) -> HTTPException:
    """Build the stable error envelope used by workflow endpoints."""
    return HTTPException(
        status_code=status_code,
        detail={
            "code": code,
            "message": message,
            "stage": stage,
            "recoverable": recoverable,
            "suggested_action": suggested_action,
            **details,
        },
    )


async def project_read_only_handler(request: Request, error: Exception) -> Response:
    return await http_exception_handler(request, api_error(
        409, "PROJECT_READ_ONLY", str(error), "save", recoverable=True,
        suggested_action="Fork the imported project before editing",
    ))


def project_capacity_error(exc: ProjectBundleCapacityError, stage: str) -> HTTPException:
    return api_error(507, exc.code, str(exc), stage, recoverable=True,
                     suggested_action="Use a new project for additional analysis runs")


def _is_task_request(request: Request) -> bool:
    parts = request.url.path.split("/")
    return parts[1:3] == ["api", "guided-task"] or (
        len(parts) > 4 and parts[1:3] == ["api", "projects"] and parts[4] in {
            "guided-task", "attempts", "export-package",
        }
    )


async def task_http_error_handler(request: Request, error: Exception) -> Response:
    exc = cast(StarletteHTTPException, error)
    response = await http_exception_handler(request, exc)
    if not _is_task_request(request) or len(response.body) < _TASK_ERROR_BYTES:
        return response
    source: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
    detail = {
        field: source[field] for field in ("code", "stage", "recoverable", "current_revision")
        if field in source and len(json.dumps(source[field], ensure_ascii=False).encode()) <= 512
    }
    detail["message"] = "The service omitted the oversized diagnostic."
    if "next_request" in source:
        detail["next_request"] = source["next_request"]
    reply = JSONResponse(status_code=exc.status_code, headers=exc.headers, content={"detail": detail})
    if len(reply.body) < _TASK_ERROR_BYTES:
        return reply
    detail.pop("next_request", None)
    return JSONResponse(status_code=exc.status_code, headers=exc.headers, content={"detail": detail})


async def task_validation_handler(request: Request, error: Exception) -> JSONResponse:
    exc = cast(RequestValidationError, error)
    if not _is_task_request(request):
        return await request_validation_exception_handler(request, exc)
    errors = exc.errors()
    # Keep field diagnostics without echoing rejected bodies, submission keys or validator context.
    detail = [
        {"loc": [part[:48] if isinstance(part, str) else part for part in row["loc"][:4]],
         "type": row["type"], "msg": row["msg"][:160]}
        for row in errors[:6]
    ]
    if len(errors) > len(detail):
        detail.append({"loc": [], "type": "additional_errors", "msg": "Additional input errors were omitted."})
    return JSONResponse(status_code=422, content={"detail": detail})


async def revision_conflict_handler(_request: Request, error: Exception) -> JSONResponse:
    exc = cast(ProjectRevisionConflictError, error)
    return JSONResponse(
        status_code=409,
        content={
            "code": "PROJECT_REVISION_CONFLICT",
            "message": str(exc),
            "stage": "save",
            "recoverable": True,
            "suggested_action": "Reload the project and retry",
            "current_revision": exc.current_revision,
            "requested_revision": exc.requested_revision,
        },
    )


async def project_busy_handler(_request: Request, error: Exception) -> JSONResponse:
    exc = cast(ProjectBusyError, error)
    return JSONResponse(
        status_code=409,
        content={
            "code": "PROJECT_BUSY",
            "message": str(exc),
            "stage": "save",
            "recoverable": True,
            "suggested_action": "Wait for the current operation to complete",
        },
    )


async def lock_timeout_handler(_request: Request, error: Exception) -> JSONResponse:
    exc = cast(ProjectLockTimeoutError, error)
    return JSONResponse(
        status_code=408,
        content={
            "code": "PROJECT_LOCK_TIMEOUT",
            "message": str(exc),
            "stage": "save",
            "recoverable": True,
            "suggested_action": "Retry after the current operation completes",
        },
    )


async def transaction_error_handler(_request: Request, error: Exception) -> JSONResponse:
    exc = cast(ProjectTransactionError, error)
    return JSONResponse(
        status_code=500,
        content={
            "code": "PROJECT_TRANSACTION_FAILED",
            "message": str(exc),
            "stage": "save",
            "recoverable": True,
            "suggested_action": "Retry the operation",
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register stable transaction and concurrency handlers on an app."""
    app.add_exception_handler(StarletteHTTPException, task_http_error_handler)
    app.add_exception_handler(RequestValidationError, task_validation_handler)
    app.add_exception_handler(FlowVersionConflictError, flow_version_conflict_handler)
    app.add_exception_handler(ProjectRevisionConflictError, revision_conflict_handler)
    app.add_exception_handler(ProjectBusyError, project_busy_handler)
    app.add_exception_handler(ProjectReadOnlyError, project_read_only_handler)
    app.add_exception_handler(ProjectLockTimeoutError, lock_timeout_handler)
    app.add_exception_handler(ProjectTransactionError, transaction_error_handler)
