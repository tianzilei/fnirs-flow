"""Project package export, import, and dataset binding endpoints."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse

from fnirs_flow.api.error_responses import api_error
from fnirs_flow.api.guided_access import resolve_authorized_data_root
from fnirs_flow.api.models import (
    BundleStatus,
    ExportRequest,
    ExportResult,
    ImportStatus,
    PackageProfile,
    ProjectRead,
    RevisionLabelUpdate,
    VersionHistoryEntry,
)
from fnirs_flow.api.router_dependencies import (
    bind_router_context,
    current_settings,
    current_store,
    resolve_current_path,
)
from fnirs_flow.application.errors import ProjectLockTimeoutError, StaleCompiledPlanError
from fnirs_flow.application.guided_contract import guided_export_path
from fnirs_flow.application.models import (
    ConfirmedExportResult,
    ExportConfirmation,
    ExportPreview,
    ExportPreviewRequest,
    RunArchiveRequest,
    RunArchiveResult,
    RunExportLookup,
)
from fnirs_flow.application.package_imports import fork_imported_project, import_project_package, relink_project_package
from fnirs_flow.application.package_use_cases import ExportReviewChanged, export_project_package
from fnirs_flow.application.project_flow import get_import_metadata
from fnirs_flow.application.run_exports import (
    RunExportError,
    archive_formal_run,
    read_formal_run_package,
    run_export_request,
)
from fnirs_flow.infrastructure.project_bundle import ProjectBundleError
from fnirs_flow.infrastructure.project_store import ProjectStore

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(bind_router_context)])


def _store() -> Any:
    return current_store()


def _resolve_package_path(value: str, project_id: str) -> Path:
    return resolve_current_path(value, project_id, "Package path")


def _export_download_url(
    store: ProjectStore, project_id: str, package_path: str, *, guided_run_id: str | None = None,
) -> str | None:
    if guided_run_id is not None:
        return f"{guided_export_path(project_id)}/download?{urlencode({'run_id': guided_run_id})}"
    export_dir = store.get_run_package_dir(project_id)
    try:
        relative_file = Path(package_path).relative_to(export_dir)
    except ValueError:
        # Legacy lookups may still refer to archives saved in a project workspace.
        return None
    query = urlencode({"file": relative_file.as_posix()})
    return f"/api/projects/{project_id}/export-package/download?{query}"


def _run_evidence_error(exc: RunExportError, stage: str) -> HTTPException:
    if exc.code == "GUIDED_FORMAL_RUN_NOT_FOUND":
        return api_error(404, exc.code, str(exc), stage, recoverable=True,
                         suggested_action="Choose a formal run from this project's Guided Task history")
    if exc.code == "GUIDED_RUN_APPROVAL_REQUIRED":
        return api_error(409, exc.code, str(exc), stage, recoverable=False,
                         suggested_action="Choose a formal run with verified Guided Task approval")
    if exc.code in {"RUN_ARCHIVE_UNAVAILABLE", "RUN_ARCHIVE_INVALID"}:
        return api_error(409, exc.code, str(exc), stage, recoverable=True,
                         suggested_action="Restore the verified run archive in the project's run archive directory")
    if exc.code == "RUN_PACKAGE_CHANGED":
        return api_error(409, exc.code, str(exc), stage, recoverable=True,
                         suggested_action="Read the same run export once it is stable")
    return api_error(422, exc.code, str(exc), stage, recoverable=True,
                     suggested_action="Choose a completed formal run with its original artifacts")


@router.get("/api/projects/{project_id}/bundle", response_model=BundleStatus)
async def project_bundle_status_endpoint(project_id: str) -> Any:
    try:
        result = _store().get_bundle_status(project_id)
    except ProjectBundleError as exc:
        raise api_error(409, "PROJECT_BUNDLE_CORRUPT", str(exc), "project_open", recoverable=True,
                        suggested_action="Restore a retained revision or reopen the last valid project bundle") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return result


@router.post("/api/projects/{project_id}/bundle/restore/{revision}", response_model=ProjectRead)
async def restore_project_bundle_endpoint(project_id: str, revision: int, base_revision: int) -> Any:
    try:
        result = _store().restore_bundle_revision(project_id, revision, base_revision=base_revision)
    except ProjectBundleError as exc:
        raise api_error(404, "PROJECT_REVISION_NOT_FOUND", str(exc), "project_restore", recoverable=True,
                        suggested_action="Choose a revision listed by the project bundle status endpoint") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return result


@router.get("/api/projects/{project_id}/version-history", response_model=list[VersionHistoryEntry])
async def get_version_history_endpoint(project_id: str) -> Any:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return await run_in_threadpool(store.get_version_history, project_id)


@router.put("/api/projects/{project_id}/version-history/{revision}/label", response_model=VersionHistoryEntry)
async def label_bundle_revision_endpoint(project_id: str, revision: int, body: RevisionLabelUpdate) -> Any:
    result = await run_in_threadpool(_store().set_bundle_revision_label, project_id, revision, body.label)
    if result is None:
        raise HTTPException(status_code=404, detail="Project revision not found")
    return result


@router.post("/api/projects/{project_id}/export-package", response_model=ExportResult)
async def export_package_endpoint(project_id: str, data: ExportRequest | None = None) -> Any:
    return await export_package_response(project_id, data or ExportRequest())


@router.post("/api/projects/{project_id}/export-package/preview", response_model=ExportPreview)
async def preview_package_endpoint(project_id: str, data: ExportPreviewRequest) -> Any:
    """List the actual portable members without creating a ZIP or moving run files."""
    return await prepare_export_response(project_id, ExportRequest(run_id=data.run_id), review=data)


@router.post("/api/projects/{project_id}/export-package/confirm", response_model=ConfirmedExportResult)
async def confirm_package_endpoint(project_id: str, data: ExportConfirmation) -> Any:
    """Publish the reviewed ZIP and archive the run only after successful verification."""
    return await export_package_response(project_id, ExportRequest(run_id=data.run_id), confirmation=data)


async def export_package_response(
    project_id: str, request: ExportRequest, *, guided_only: bool = False,
    confirmation: ExportConfirmation | None = None,
) -> ExportResult:
    result = await prepare_export_response(project_id, request, guided_only=guided_only, review=confirmation)
    assert isinstance(result, ExportResult)
    return result.model_copy(update={
        "download_url": _export_download_url(
            _store(), project_id, result.package_path, guided_run_id=request.run_id if guided_only else None,
        ),
    })


async def prepare_export_response(
    project_id: str, request: ExportRequest, *, guided_only: bool = False, review: ExportPreviewRequest | None = None,
) -> ExportResult | ExportPreview:
    store = _store()
    try:
        result = await run_in_threadpool(
            export_project_package,
            store,
            project_id,
            profile_id=request.profile,
            snapshot_id=request.snapshot_id,
            attempt_id=request.attempt_id,
            run_id=request.run_id,
            include_history=request.include_history,
            review=review,
            **({"guided_only": True} if guided_only else {}),
        )
    except ExportReviewChanged as exc:
        raise api_error(409, "EXPORT_REVIEW_CHANGED", "The package contents changed. Review the updated files.",
                        "export", recoverable=True,
                        suggested_action="Review the new list before creating a ZIP") from exc
    except StaleCompiledPlanError as exc:
        raise api_error(409, "STALE_COMPILED_PLAN", str(exc), "export", recoverable=True,
                        suggested_action="Compile the current Flow again") from exc
    except RunExportError as exc:
        raise _run_evidence_error(exc, "export") from exc
    except ValueError as exc:
        raise api_error(422, "EXPORT_REQUEST_INVALID", str(exc), "export", recoverable=True,
                        suggested_action="Check the export scope and omit the legacy profile field") from exc
    except (OSError, RuntimeError) as exc:
        logger.exception("Package export failed for project %s", project_id)
        raise api_error(500, "EXPORT_FAILED", str(exc), "export", recoverable=True,
                        suggested_action="Check output permissions and server logs") from exc
    if result is None:
        status = 404 if store.get(project_id) is None else 409
        raise api_error(status, "PROJECT_NOT_FOUND" if status == 404 else "PLAN_NOT_COMPILED",
                        "Project or compiled plan not found", "export", recoverable=status == 409,
                        suggested_action="Compile the Flow first")
    return result


@router.get("/api/projects/{project_id}/export-package/download", response_class=FileResponse)
def download_export_package_endpoint(project_id: str, file: str = Query(min_length=1, max_length=1200)) -> FileResponse:
    store = _store()
    if not store.project_exists(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    relative_file = Path(file)
    if relative_file.is_absolute() or ".." in relative_file.parts or not relative_file.name.endswith(".fnirsflow.zip"):
        raise HTTPException(status_code=404, detail="Package not found")
    export_dir = store.get_run_package_dir(project_id)
    try:
        target = export_dir / relative_file
        resolved = target.resolve(strict=True)
        if (resolved != export_dir.parent.resolve() / project_id / relative_file or
                not resolved.is_file()):
            raise HTTPException(status_code=404, detail="Package not found")
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Package not found") from exc
    return FileResponse(resolved, media_type="application/zip", filename=resolved.name)


@router.get("/api/projects/{project_id}/export-package", response_model=RunExportLookup)
async def read_export_package_endpoint(
    project_id: str, run_id: str = Query(min_length=1, max_length=200), include_history: bool = False,
) -> RunExportLookup:
    return await read_export_package_response(project_id, run_id, include_history=include_history)


async def read_export_package_response(
    project_id: str, run_id: str, *, include_history: bool = False, guided_only: bool = False,
) -> RunExportLookup:
    store = _store()
    try:
        result = await run_in_threadpool(
            read_formal_run_package, store, project_id, run_id, include_history=include_history,
            **({"guided_only": True} if guided_only else {}),
        )
    except RunExportError as exc:
        if exc.code in {"GUIDED_FORMAL_RUN_NOT_FOUND", "GUIDED_RUN_APPROVAL_REQUIRED"}:
            raise _run_evidence_error(exc, "read_export") from exc
        status, action = {
            "RUN_ID_INVALID": (422, "Use the recorded formal run ID"),
            "RUN_EXPORT_NOT_FOUND": (404, "Check the selected run and whether the export completed"),
            "RUN_PACKAGE_CHANGED": (409, "Read the same run export once it is stable"),
            "RUN_PACKAGE_INVALID": (409, "Check the saved package and restore a verified copy"),
        }[exc.code]
        details = {}
        if exc.code == "RUN_PACKAGE_CHANGED" and not include_history:
            details["next_request"] = run_export_request(project_id, run_id, read=True, guided=guided_only)
        raise api_error(status, exc.code, str(exc), "read_export", recoverable=True,
                        suggested_action=action, **details) from exc
    if result is None:
        raise api_error(404, "PROJECT_NOT_FOUND", "Project not found", "read_export", recoverable=True,
                        suggested_action="Use the project that owns this run")
    return result.model_copy(update={
        "download_url": _export_download_url(
            store, project_id, result.package_path, guided_run_id=run_id if guided_only else None,
        ),
    })


@router.post(
    "/api/projects/{project_id}/attempts/{attempt_id}/archive", response_model=RunArchiveResult,
)
async def archive_run_endpoint(project_id: str, attempt_id: str, request: RunArchiveRequest) -> RunArchiveResult:
    return await archive_run_response(project_id, attempt_id, request)


async def archive_run_response(
    project_id: str, attempt_id: str, request: RunArchiveRequest, *, guided_only: bool = False,
) -> RunArchiveResult:
    try:
        result = await run_in_threadpool(
            archive_formal_run, _store(), project_id, attempt_id,
            archived_by=request.archived_by, guided_only=guided_only,
        )
    except RunExportError as exc:
        raise _run_evidence_error(exc, "archive_run") from exc
    except (ProjectBundleError, OSError, ValueError) as exc:
        raise api_error(409, "RUN_ARCHIVE_WRITE_FAILED", str(exc), "archive_run", recoverable=True,
                        suggested_action="Check project integrity and archive storage before retrying") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return result


@router.get("/api/package-profiles", response_model=list[PackageProfile])
async def list_package_profiles_endpoint() -> list[dict[str, Any]]:
    from fnirs_flow.exporters.package_exporter import list_package_profiles
    return [profile.model_dump() for profile in list_package_profiles()]


@router.post("/api/projects/{project_id}/import-package")
async def import_package_endpoint(project_id: str, package_path: str, data_root: str | None = None) -> Any:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    resolved_package_path = _resolve_package_path(package_path, project_id)
    if data_root is not None:
        data_root = str(resolve_authorized_data_root(data_root, current_settings()))
    try:
        return await run_in_threadpool(import_project_package, store, project_id, resolved_package_path,
                                       data_root=data_root)
    except ProjectLockTimeoutError:
        raise
    except (ValueError, KeyError) as exc:
        logger.warning("Import validation error: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        logger.error("Import IO error: %s", exc)
        raise HTTPException(status_code=500, detail="File system error during import") from exc
    except Exception as exc:
        logger.exception("Unexpected error during import")
        raise HTTPException(status_code=500, detail="Import failed due to an internal error") from exc


@router.post("/api/projects/{project_id}/fork")
async def fork_project_endpoint(project_id: str, fork_name: str = "") -> dict[str, Any]:
    try:
        result = await run_in_threadpool(fork_imported_project, _store(), project_id, fork_name)
    except ProjectLockTimeoutError:
        raise
    except (ValueError, KeyError) as exc:
        logger.warning("Fork validation error: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        logger.error("Fork IO error: %s", exc)
        raise HTTPException(status_code=500, detail="File system error during fork") from exc
    except Exception as exc:
        logger.exception("Unexpected error during fork")
        raise HTTPException(status_code=500, detail="Fork failed due to an internal error") from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return result


@router.post("/api/projects/{project_id}/trust-atom/{atom_id}")
async def trust_atom_endpoint(project_id: str, atom_id: str) -> Any:
    from fnirs_flow.api.transaction import ProjectTransaction
    from fnirs_flow.application.flow_use_cases import assert_compiled_plan_current, record_compiled_trust
    from fnirs_flow.exporters.package_importer import trust_atom

    store = _store()
    with ProjectTransaction(store, project_id, reason="atom_trust_updated") as tx:
        try:
            assert_compiled_plan_current(store, project_id)
        except StaleCompiledPlanError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        result = trust_atom(str(tx.output_dir), atom_id)
        if "error" in result:
            raise HTTPException(status_code=404, detail=result["error"])
        flow = store.get_flow(project_id)
        if flow and not get_import_metadata(store, project_id).get("read_only", False):
            record_compiled_trust(tx.output_dir / "compiled")
            for atom in flow.get("flow_atoms", flow.get("nodes", [])):
                if atom.get("id") == atom_id or atom.get("atom_id") == atom_id:
                    atom["security_status"] = "trusted"
                    atom.setdefault("metadata", {})["trusted_at"] = result["trusted_at"]
            store.update_flow(project_id, flow)
        tx.commit()
    return result


@router.get("/api/projects/{project_id}/import-status", response_model=ImportStatus)
async def import_status_endpoint(project_id: str) -> dict[str, Any]:
    store = _store()
    metadata = get_import_metadata(store, project_id)
    if not metadata:
        return {"imported": False, "read_only": False, "quarantined_atoms": []}
    dataset_id = str(metadata.get("dataset_id") or "")
    bound_root = store.get_dataset_binding(dataset_id, project_id=project_id) if dataset_id else None
    return {"imported": True, "read_only": metadata.get("read_only", False),
            "quarantined_atoms": metadata.get("quarantined_atoms", []), "relinked": metadata.get("relinked", False),
            "execution": metadata.get("execution"), "has_results": metadata.get("has_results", False),
            "data_root": str(bound_root) if bound_root else "", "dataset_id": dataset_id}


@router.post("/api/projects/{project_id}/relink-data")
async def relink_project_data_endpoint(project_id: str, data_root: str) -> dict[str, str]:
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    root = resolve_authorized_data_root(data_root, current_settings())
    try:
        dataset_id = await run_in_threadpool(relink_project_package, store, project_id, root)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Imported package has no data_manifest.json") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "relinked", "data_root": str(root), "dataset_id": dataset_id, "data_uri": f"external-data://{dataset_id}/"}


@router.post("/api/projects/{project_id}/bind-dataset")
async def bind_project_dataset_endpoint(project_id: str, dataset_id: str, data_root: str) -> dict[str, str]:
    from fnirs_flow.data.registry import DatasetRegistry

    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    root = resolve_authorized_data_root(data_root, current_settings())
    if DatasetRegistry().get(dataset_id) is None:
        raise HTTPException(status_code=404, detail="Unknown dataset")
    store.bind_dataset(dataset_id, root, project_id=project_id)
    return {"status": "bound", "dataset_id": dataset_id, "data_root": str(root), "data_uri": f"external-data://{dataset_id}/"}
