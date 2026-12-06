"""Package export use case."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fnirs_flow.application.errors import StaleCompiledPlanError
from fnirs_flow.application.flow_use_cases import assert_compiled_plan_current
from fnirs_flow.application.models import ExportResult, ProjectRead
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.flow.snapshots import ProjectSnapshot as Snapshot
from fnirs_flow.infrastructure.filesystem import remove_macos_metadata_paths
from fnirs_flow.infrastructure.project_bundle import ProjectBundleError
from fnirs_flow.infrastructure.project_store import ProjectStore

logger = logging.getLogger(__name__)


class PackageUseCases:
    def __init__(self, *, export: Callable[..., Any]) -> None:
        self._export = export

    def export(self, repository: Any, project_id: str, **kwargs: Any) -> Any:
        return self._export(repository, project_id, **kwargs)


def load_flow_from_compiled_package(compiled_dir: Path) -> dict[str, Any]:
    """Load the original Flow, or reconstruct an editable approximation for legacy packages."""
    flow_path = compiled_dir / "flow.json"
    if flow_path.exists():
        result: dict[str, Any] = json.loads(flow_path.read_text(encoding="utf-8"))
        return result

    plan = json.loads((compiled_dir / "plan.json").read_text(encoding="utf-8"))
    dag = json.loads((compiled_dir / "execution_dag.json").read_text(encoding="utf-8"))
    atoms = []
    for index, atom in enumerate(execution_atoms(dag)):
        atom_id = atom.get("atom_id")
        atom_type = atom.get("atom_type") or "unknown"
        node: dict[str, Any] = {
            "id": atom_id,
            "type": atom_type,
            "atom_type": atom_type,
            "template_id": atom.get("template_id"),
            "operation": atom.get("operation") or atom_type,
            "category": atom.get("category") or "analysis",
            "config": atom.get("parameters", {}),
            "position": {"x": index * 180, "y": 0},
            "evidence_refs": atom.get("evidence_refs", []),
        }
        if atom.get("backend_id"):
            node["backend_binding"] = {
                "backend_id": atom["backend_id"],
                "operation": atom.get("backend_operation") or atom.get("operation", ""),
                "version_spec": atom.get("backend_version_spec") or "",
            }
        atoms.append(node)
    edges = [
        {
            "id": f"imported-edge-{index + 1}",
            "source": edge.get("source", ""),
            "target": edge.get("target", ""),
            "source_handle": edge.get("source_handle", "output"),
            "target_handle": edge.get("target_handle", "input"),
        }
        for index, edge in enumerate(dag.get("edges", []))
    ]
    return {
        "schema_version": "0.4.0",
        "flow_id": plan.get("flow_id", "imported-flow"),
        "name": plan.get("name", "Imported Flow"),
        "description": plan.get("description", "Reconstructed from a legacy package"),
        "metadata": plan.get("metadata", {}),
        "flow_atoms": atoms,
        "edges": edges,
    }


def _read_export_attempts(outdir: Path, project_id: str) -> list[dict[str, Any]]:
    from fnirs_flow.application.execution_receipts import load_run_receipt

    attempts: list[dict[str, Any]] = []
    for job_path in sorted((outdir / "attempts").glob("*/job.json")):
        try:
            job = load_run_receipt(job_path.read_bytes())
            if job.get("project_id") == project_id and job.get("attempt_id") == job_path.parent.name:
                attempts.append(job)
        except (OSError, ValueError, AttributeError):
            logger.warning("Skipping invalid execution attempt record: %s", job_path)
    return attempts


def _export_formal_run_package(
    store: ProjectStore, project_id: str, run_id: str, snapshot_id: str | None, include_history: bool,
) -> ExportResult:
    from tempfile import TemporaryDirectory

    from fnirs_flow.application.run_exports import (
        RunExportError,
        formal_run_package_dir,
        open_run_export,
        validate_formal_run_id,
    )

    validate_formal_run_id(run_id)
    with TemporaryDirectory(prefix="fnirs-export-evidence-") as directory:
        committed = Path(directory) / "project"
        try:
            committed_manifest = store.extract_committed_project(project_id, committed)
            snapshots = json.loads((committed / "project.json").read_text(encoding="utf-8")).get("snapshots", [])
        except (ProjectBundleError, OSError, ValueError, AttributeError) as exc:
            raise RunExportError(
                "RUN_EVIDENCE_INCOMPLETE", "The committed project evidence could not be read."
            ) from exc

        attempts = _read_export_attempts(committed / "outputs", project_id)
        selected = next((row for row in attempts if row["attempt_id"] == run_id), None)
        if selected is None or (selected.get("status") in {"queued", "running"} and not selected.get("result")):
            # Older job managers could finish a job in the workspace without
            # saving its terminal record. Its outputs still require a proof
            # from a committed archive or original execution revision below.
            legacy = next((row for row in _read_export_attempts(store.get_committed_output_dir(project_id), project_id)
                           if row["attempt_id"] == run_id and row.get("status") == "completed"), None)
            if legacy is not None:
                attempts = [row for row in attempts if row["attempt_id"] != run_id] + [legacy]
                selected = legacy
        if selected is None:
            raise ValueError(f"Unknown project execution attempt: {run_id}")

        with open_run_export(
            store, project_id, run_id, snapshot_id, selected,
            committed=committed, committed_reason=committed_manifest.get("reason", ""),
        ) as source:
            destination = formal_run_package_dir(store.get_run_package_dir(project_id), include_history=include_history)
            return _write_project_package(destination, project_id, "reproducibility_package",
                                          *source, snapshots, attempts, include_history, run_id=run_id, store=store)


def export_project_package(
    store: ProjectStore,
    project_id: str,
    profile_id: str = "reproducibility_package",
    *,
    snapshot_id: str | None = None,
    attempt_id: str | None = None,
    run_id: str | None = None,
    include_history: bool = False,
) -> ExportResult | None:
    """Export a compiled project as a .fnirsflow.zip package.

    Project exports use the current compilation. A formal run export uses
    only the original execution evidence for the selected batch.
    """
    if not store.project_exists(project_id):
        return None

    if run_id is not None and attempt_id is not None and run_id != attempt_id:
        raise ValueError("run_id and attempt_id identify different executions.")
    if run_id is not None:
        if profile_id != "reproducibility_package":
            raise ValueError("Run-specific export requires the reproducibility_package profile.")
        return _export_formal_run_package(store, project_id, run_id, snapshot_id, include_history)

    with store.lock_project(project_id, "export_project"):
        if not store.ensure_project_loaded(project_id):
            return None
        project = store.get(project_id)
        if project is None:
            return None
        return _export_workspace_package(store, project, profile_id, snapshot_id, attempt_id, include_history)


def _export_workspace_package(
    store: ProjectStore, project: ProjectRead, profile_id: str, snapshot_id: str | None,
    attempt_id: str | None, include_history: bool,
) -> ExportResult | None:
    project_id = project.id
    outdir = store.get_output_dir(project_id)
    snapshots = store.get_project_snapshots(project_id)
    attempts = _read_export_attempts(outdir, project_id)
    selected_attempt = next((row for row in attempts if row["attempt_id"] == attempt_id), None)
    if attempt_id is not None:
        if selected_attempt is None:
            raise ValueError(f"Unknown project execution attempt: {attempt_id}")
        if selected_attempt.get("result") and profile_id == "reproducibility_package":
            return _export_formal_run_package(store, project_id, attempt_id, snapshot_id, include_history)

    compiled_dir = outdir / "compiled"
    if not (compiled_dir / "plan.json").exists():
        return None
    assert_compiled_plan_current(store, project_id)

    if snapshot_id is None:
        current_flow = store.get_flow(project_id) or {}
        selected_snapshot = next(
            (snapshot for snapshot in reversed(snapshots) if snapshot.get("flow") == current_flow),
            None,
        )
        if selected_snapshot is None:
            selected_snapshot = Snapshot(
                snapshot_id=f"snap-export-{uuid.uuid4().hex[:12]}",
                flow=current_flow,
                revision=int(project.revision),
                created_at=datetime.now(timezone.utc).isoformat(),
                description="Package export snapshot",
            ).model_dump()
    else:
        selected_snapshot = next(
            (snapshot for snapshot in snapshots if snapshot.get("snapshot_id") == snapshot_id),
            None,
        )
        if selected_snapshot is None:
            raise ValueError(f"Unknown project snapshot: {snapshot_id}")

    from fnirs_flow.compiler.matching import flows_match

    try:
        compiled_flow = json.loads((compiled_dir / "flow.json").read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise StaleCompiledPlanError("Compiled Flow is unreadable; compile the Flow again") from exc
    snapshot_flow = selected_snapshot.get("flow")
    if not isinstance(snapshot_flow, dict) or not flows_match(snapshot_flow, compiled_flow):
        raise ValueError(
            f"Project snapshot {selected_snapshot.get('snapshot_id', '<unknown>')} "
            "does not match the compiled Flow"
        )

    if selected_attempt is not None:
        attempt_snapshot_id = selected_attempt.get("snapshot_id")
        if not attempt_snapshot_id:
            raise ValueError(f"Project execution attempt {attempt_id} has no snapshot anchor")
        if attempt_snapshot_id != selected_snapshot.get("snapshot_id"):
            raise ValueError(
                f"Project execution attempt {attempt_id} references snapshot {attempt_snapshot_id}, "
                f"not {selected_snapshot.get('snapshot_id')}"
            )

    profile_folder = f"{profile_id}-with-history" if include_history else profile_id
    revision_dir = store.get_run_package_dir(project_id) / "project" / f"revision-{project.revision:08d}"
    destination = revision_dir / profile_folder
    return _write_project_package(destination, project_id, profile_id, compiled_dir, selected_snapshot,
                                  selected_attempt, snapshots, attempts, include_history)


def _write_project_package(
    final_dir: Path, project_id: str, profile_id: str, source: Path, selected_snapshot: dict[str, Any],
    selected_attempt: dict[str, Any] | None, snapshots: list[dict[str, Any]], attempts: list[dict[str, Any]],
    include_history: bool, *, run_id: str | None = None, store: ProjectStore | None = None,
) -> ExportResult:
    import shutil
    import tempfile

    from fnirs_flow.application.run_exports import (
        check_formal_package_directory,
        reuse_published_run_package,
        verify_formal_run_package,
    )
    from fnirs_flow.exporters.package_exporter import (
        expected_single_run_content,
        export_package,
        get_package_contents,
        read_single_run_content,
    )

    try:
        if run_id and not include_history:
            assert selected_attempt is not None
            equivalent = reuse_published_run_package(
                final_dir.parent, project_id, run_id,
                lambda: expected_single_run_content(source, selected_snapshot, selected_attempt),
            )
            if equivalent is not None:
                return equivalent
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            filename = f"{project_id}-{run_id}" if run_id else project_id
            tmp_pkg = Path(tmp_dir) / f"{filename}.fnirsflow.zip"
            export_package(
                source,
                tmp_pkg,
                profile_id=profile_id,
                selected_snapshot=selected_snapshot,
                selected_attempt=selected_attempt,
                snapshot_history=snapshots if include_history else (),
                attempt_history=attempts if include_history else (),
            )
            receipt: ExportResult
            publication: AbstractContextManager[None] = nullcontext()
            if run_id:
                assert store is not None
                receipt = verify_formal_run_package(
                    tmp_pkg, tmp_pkg.lstat(), project_id, run_id, include_history=include_history,
                )
                # A committed run can be exported while its project's editor holds the write lock.
                publication = store.lock_run_package(project_id)
            else:
                receipt = ExportResult(
                    package_path=str(tmp_pkg), size_bytes=tmp_pkg.stat().st_size, profile=profile_id,
                    contents=get_package_contents(tmp_pkg), snapshot_id=selected_snapshot.get("snapshot_id"),
                )
            with publication:
                if run_id:
                    check_formal_package_directory(final_dir, final_dir.parent)
                    if not include_history:
                        existing = reuse_published_run_package(
                            final_dir.parent, project_id, run_id, lambda: read_single_run_content(tmp_pkg),
                        )
                        if existing is not None:
                            return existing
                final_dir.mkdir(parents=True, exist_ok=True)
                pkg_path = final_dir / tmp_pkg.name
                with tempfile.TemporaryDirectory(dir=final_dir, prefix=".fnirsflow-publish-") as publish:
                    staged = Path(publish) / tmp_pkg.name
                    shutil.copy2(tmp_pkg, staged)
                    staged.replace(pkg_path)
                remove_macos_metadata_paths(final_dir.parent if run_id else final_dir.parent.parent)
        return receipt.model_copy(update={"package_path": str(pkg_path)})
    except Exception as e:
        logger.error("Package export failed: %s", e)
        raise
