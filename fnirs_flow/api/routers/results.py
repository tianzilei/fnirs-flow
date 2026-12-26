"""Generated result workspace endpoints."""

from __future__ import annotations

import csv
import itertools
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from fnirs_flow.api.error_responses import api_error
from fnirs_flow.api.models import ProjectResults
from fnirs_flow.api.router_dependencies import bind_router_context, current_store
from fnirs_flow.api.svg_sanitizer import sanitize_svg
from fnirs_flow.application.execution_receipts import load_run_receipt
from fnirs_flow.application.project_flow import get_import_metadata
from fnirs_flow.application.run_exports import RunExportError, open_run_results, validate_formal_run_id
from fnirs_flow.execution.analysis_methods import plan_methods_text, saved_methods_file
from fnirs_flow.execution.method_files import has_execution
from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path
from fnirs_flow.infrastructure.project_bundle import ProjectBundleError
from fnirs_flow.infrastructure.qc_artifacts import iter_recording_qc_files

router = APIRouter(dependencies=[Depends(bind_router_context)])

MAX_RESULT_FILE_BYTES = 2 * 1024**2
MAX_RESULT_FIGURE_BYTES = 1024**2


def _store() -> Any:
    return current_store()


def _read_result_file(path: Path, logical_name: str, row_limit: int) -> dict[str, Any]:
    size_bytes = path.stat().st_size
    if size_bytes > MAX_RESULT_FILE_BYTES:
        return {
            "path": logical_name,
            "data": None,
            "size_bytes": size_bytes,
            "rows_truncated": True,
        }
    if path.suffix == ".txt":
        return {"path": logical_name, "data": path.read_bytes().decode("utf-8"), "size_bytes": size_bytes}
    if path.suffix == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream, strict=True)
            columns = reader.fieldnames or []
            if len(set(columns)) != len(columns):
                raise ValueError("Duplicate result columns")
            rows = list(itertools.islice(reader, row_limit + 1))
            if any(None in row or None in row.values() for row in rows):
                raise ValueError("Result row width does not match the header")
        truncated = len(rows) > row_limit
        data = rows[:row_limit]
        return {
            "path": logical_name,
            "data": data,
            "size_bytes": size_bytes,
            "returned_rows": len(data),
            "rows_truncated": truncated,
        }
    payload = json.loads(path.read_text(encoding="utf-8"))
    # JSON parsing also accepts non-finite values and overflowed exponents.
    json.dumps(payload, allow_nan=False)
    return {"path": logical_name, "data": payload, "size_bytes": size_bytes}


def _load_project_results(
    outdir: Path,
    kind: str,
    *,
    row_limit: int,
    file_limit: int,
    run_id: str | None = None,
) -> dict[str, Any]:
    paths: list[Path] = []
    processed_root = outdir / "derivatives" / "processed_hb_first_level"
    processed_tables = {
        "qc": ["residual_qc.csv", "exclusion_manifest.csv", "design_matrix_manifest.csv"],
        "channel": ["first_level_glm_estimates.csv", "first_level_contrasts.csv"],
    }
    if kind in processed_tables and processed_root.is_dir():
        for name in processed_tables[kind]:
            path = processed_root / name
            if path.exists():
                paths.append(path)
    if kind == "methods":
        if report := saved_methods_file(outdir, run_id=run_id):
            paths.append(report)
    elif kind == "qc":
        paths.extend(iter_recording_qc_files(outdir))
    else:
        for base in (outdir / "derivatives" / kind, outdir / "compiled" / "derivatives" / kind):
            if base.is_dir():
                # Prefer the structured view of each table, keeping CSV-only
                # recordings from older packages in the same directory.
                paths.extend(base.glob("*.json"))
                paths.extend(path for path in base.glob("*.csv") if not path.with_suffix(".json").is_file())
    figure_paths: list[Path] = []
    if kind == "group":
        for base in (outdir / "derivatives" / "group", outdir / "compiled" / "derivatives" / "group"):
            if base.is_dir():
                figure_paths.extend(base.glob("*.svg"))
    # A compiled import is only a fallback for missing live derivatives.
    def priority(path: Path) -> tuple[bool, Path]:
        return path.is_relative_to(outdir / "compiled"), path

    files: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(paths, key=priority):
        relative = path.relative_to(outdir).as_posix()
        logical_name = relative.removeprefix("compiled/")
        if is_macos_metadata_path(relative) or logical_name in seen:
            continue
        seen.add(logical_name)
        if len(files) >= file_limit:
            continue
        try:
            files.append(_read_result_file(path, logical_name, row_limit))
        except (OSError, ValueError, csv.Error):
            continue
    figures: list[dict[str, str]] = []
    seen_figures: set[str] = set()
    for path in sorted(figure_paths, key=priority):
        relative = path.relative_to(outdir).as_posix()
        logical_name = relative.removeprefix("compiled/")
        if is_macos_metadata_path(relative) or logical_name in seen_figures:
            continue
        seen_figures.add(logical_name)
        if len(figures) >= file_limit:
            continue
        try:
            if path.stat().st_size > MAX_RESULT_FIGURE_BYTES:
                continue
            svg = sanitize_svg(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        figures.append({"path": logical_name, "svg": svg})
    total_files = len(seen)
    truncated = total_files > len(files) or len(seen_figures) > len(figures)
    return {
        "kind": kind,
        "file_count": total_files,
        "returned_file_count": len(files),
        "truncated": truncated,
        "files": files,
        "figures": figures,
    }


def _load_formal_results(
    store: Any, project_id: str, run_id: str, kind: str, row_limit: int, file_limit: int,
) -> dict[str, Any]:
    validate_formal_run_id(run_id)
    with TemporaryDirectory(prefix="fnirs-result-view-") as temporary:
        committed = Path(temporary) / "project"
        manifest = store.extract_committed_project(project_id, committed)
        job = committed / "outputs" / "attempts" / run_id / "job.json"
        if not job.is_file():
            raise HTTPException(status_code=404, detail="Execution not found")
        attempt = load_run_receipt(job.read_bytes())
        if (attempt.get("project_id") != project_id or attempt.get("attempt_id") != run_id
                or str(attempt.get("submission_scope", "")).startswith("preview:")):
            raise HTTPException(status_code=404, detail="Execution not found")
        with open_run_results(
            store, project_id, run_id, attempt, committed=committed, committed_reason=manifest.get("reason", ""),
            methods_only=kind == "methods",
        ) as outdir:
            return _load_project_results(outdir, kind, row_limit=row_limit, file_limit=file_limit, run_id=run_id)


@router.get("/api/projects/{project_id}/results/{kind}", response_model=ProjectResults)
async def project_results_endpoint(
    project_id: str,
    kind: str,
    row_limit: int = Query(default=100, ge=1, le=1000),
    file_limit: int = Query(default=50, ge=1, le=100),
    run_id: str | None = Query(default=None, min_length=1, max_length=200),
) -> dict[str, Any]:
    if kind not in {"qc", "channel", "roi", "group", "methods"}:
        raise HTTPException(status_code=404, detail="Unknown result type")
    store = _store()
    if store.get(project_id) is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if kind == "methods" and run_id is None:
        compiled = store.get_output_dir(project_id) / "compiled"
        if get_import_metadata(store, project_id).get("read_only") and (
            has_execution(compiled) or (compiled / "derivatives").is_dir()
        ):
            try:
                return cast(dict[str, Any], await run_in_threadpool(
                    _load_project_results, compiled, kind, row_limit=row_limit, file_limit=file_limit,
                ))
            except (ValueError, OSError) as exc:
                message = "The imported methods report could not be verified."
                raise HTTPException(status_code=409, detail=message) from exc
        text = await run_in_threadpool(plan_methods_text, compiled)
        files = [{"path": "methods.txt", "data": text, "size_bytes": len(text.encode("utf-8"))}] if text else []
        return {"kind": kind, "file_count": len(files), "returned_file_count": len(files), "files": files}
    if run_id is not None:
        try:
            return await run_in_threadpool(_load_formal_results, store, project_id, run_id, kind, row_limit, file_limit)
        except RunExportError as exc:
            raise api_error(
                422 if exc.code == "RUN_ID_INVALID" else 409, exc.code, str(exc), "results", recoverable=True,
                suggested_action="Check the saved run or restore its evidence archive.",
            ) from exc
        except (OSError, ValueError, ProjectBundleError) as exc:
            raise api_error(409, "RUN_EVIDENCE_UNREADABLE", "The selected run evidence could not be read.",
                            "results", recoverable=True,
                            suggested_action="Verify the project bundle and the saved run archive.") from exc
    root = store.get_output_dir(project_id)
    if get_import_metadata(store, project_id).get("read_only"):
        # Project imports unpack the package under compiled/, including results.
        # Never combine results from the destination project and the imported ZIP.
        root = root / "compiled"
    return cast(
        dict[str, Any],
        await run_in_threadpool(
            _load_project_results,
            root,
            kind,
            row_limit=row_limit,
            file_limit=file_limit,
        ),
    )
