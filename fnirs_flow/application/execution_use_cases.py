"""Execution use cases shared by interface adapters."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fnirs_flow.application.data_use_cases import load_data_manifest
from fnirs_flow.application.errors import ProjectDataNotReadyError, ProjectQuarantineError
from fnirs_flow.application.flow_use_cases import assert_compiled_plan_current, create_snapshot
from fnirs_flow.application.models import (
    ArtifactSummary,
    AtomResultSummary,
    DryRunResult,
    ExecuteResult,
    ProjectStatus,
    RunSummary,
)
from fnirs_flow.application.project_flow import get_import_metadata
from fnirs_flow.application.project_recommendations import read_recommendation_decision
from fnirs_flow.application.run_outputs import write_processed_receipts
from fnirs_flow.infrastructure.project_store import ProjectStore

logger = logging.getLogger(__name__)


def dry_run_compiled_project(
    plan_dir: str | Path,
    *,
    outdir: str | Path | None = None,
    participant_labels: list[str] | None = None,
    session_labels: list[str] | None = None,
    task_labels: list[str] | None = None,
    run_labels: list[str] | None = None,
) -> Any:
    """Dry-run compiled artifacts independently of an interface adapter."""
    from fnirs_flow.execution.engine import dry_run

    return dry_run(
        plan_dir,
        outdir=outdir,
        participant_labels=participant_labels,
        session_labels=session_labels,
        task_labels=task_labels,
        run_labels=run_labels,
    )


def execute_compiled_project(request: Any) -> Any:
    """Execute a compiled project through the unified execution facade."""
    from fnirs_flow.execution.service import ExecutionService

    return ExecutionService().execute(request)


class ExecutionUseCases:
    def __init__(self, *, dry_run: Callable[..., Any], execute: Callable[..., Any]) -> None:
        self._dry_run = dry_run
        self._execute = execute

    def dry_run(self, repository: Any, project_id: str) -> Any:
        return self._dry_run(repository, project_id)

    def execute(self, repository: Any, project_id: str, **kwargs: Any) -> Any:
        return self._execute(repository, project_id, **kwargs)


def dry_run_project(store: ProjectStore, project_id: str) -> DryRunResult | None:
    """Execute a dry-run for a project."""
    outdir = store.get_output_dir(project_id)
    assert_compiled_plan_current(store, project_id)
    compiled_dir = outdir / "compiled"
    manifest = load_data_manifest(compiled_dir) or {}
    if manifest.get("data_branch") == "vendor_processed_hb":
        from fnirs_flow.execution.processed_hb_pipeline import dry_run_processed_hb

        dataset_id = str(manifest.get("dataset_id") or "vendor-processed-hb")
        binding = store.get_dataset_binding(dataset_id, project_id=project_id)
        result = dry_run_processed_hb(compiled_dir, data_root=binding)
        planned = [
            {
                "run_id": row["fnirs_record_id"],
                "status": "planned" if row["eligible"] else "skipped",
                "subject": "",
                "session": "",
                "run": row["record_pair_id"],
                "started_at": "",
                "completed_at": "",
            }
            for row in result["records"]
        ]
        return DryRunResult(total_runs=len(planned), planned_runs=planned, summary={"processed_hb": result})
    try:
        result = dry_run_compiled_project(outdir)
        return DryRunResult(
            total_runs=result.total_runs,
            planned_runs=[r.model_dump() for r in result.planned_runs],
            summary=result.summary,
        )
    except FileNotFoundError:
        logger.warning("Dry run failed — plan not found for project %s", project_id)
        return None
    except (OSError, KeyError, ValueError):
        raise


def validate_project_execution(store: ProjectStore, project_id: str) -> bool:
    """Validate execution prerequisites without starting scientific work."""
    flow = store.get_flow(project_id)
    if flow is None or not flow:
        return False

    outdir = store.get_output_dir(project_id)
    compiled_dir = outdir / "compiled"

    # Check that compiled plan exists
    dag_path = compiled_dir / "execution_dag.json"
    if not dag_path.exists():
        return False
    from fnirs_flow.execution.dag_payload import assert_atom_security

    assert_atom_security(json.loads(dag_path.read_text(encoding="utf-8")))
    assert_compiled_plan_current(store, project_id)
    manifest = load_data_manifest(compiled_dir) or {}
    dataset_id = str(manifest.get("dataset_id", ""))
    binding = store.get_dataset_binding(dataset_id, project_id=project_id) if dataset_id else None
    _assert_project_data_ready(compiled_dir, binding)
    quarantined = get_import_metadata(store, project_id).get("quarantined_atoms", [])
    if quarantined:
        raise ProjectQuarantineError(
            "QUARANTINED_ATOMS: explicitly trust these atoms before execution: " + ", ".join(quarantined)
        )
    return True


def execute_project_runs(
    store: ProjectStore,
    project_id: str,
    *,
    attempt_id: str = "",
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    confirmation: dict[str, Any] | None = None,
    confirmed_data_root: Path | None = None,
) -> ExecuteResult | None:
    """Execute runs for a project using the unified ExecutionService."""
    from fnirs_flow.application.guided_task import has_guided_task
    from fnirs_flow.application.run_exports import archive_run_results, copy_compiled_inputs, validate_formal_run_id

    if confirmation is None and has_guided_task(store.get_flow(project_id)):
        raise ValueError("Guided projects require an approved formal run.")
    if not validate_project_execution(store, project_id):
        return None

    outdir = store.get_output_dir(project_id)
    compiled_dir = outdir / "compiled"
    manifest = load_data_manifest(compiled_dir) or {}
    # WebUI executions own a clean output tree. Never seed it from the
    # project's latest derivatives, even for two runs of the same Flow.
    run_results = outdir
    if attempt_id:
        validate_formal_run_id(attempt_id)
        run_results = outdir / "attempts" / attempt_id / "results"
        run_results.mkdir(parents=True, exist_ok=False)
        if compiled_dir.is_dir():
            copy_compiled_inputs(compiled_dir, run_results)
            if not manifest:
                from fnirs_flow.execution.project_inputs import standalone_kind

                if standalone_kind(json.loads((compiled_dir / "execution_dag.json").read_text(encoding="utf-8"))):
                    # Archive the input mode, never a fake recording or a copy of the corpus.
                    (run_results / "compiled/data_manifest.json").write_text(
                        json.dumps({"data_branch": "standalone", "subject_session_runs": []}), encoding="utf-8",
                    )

    if manifest.get("data_branch") == "vendor_processed_hb":
        from fnirs_flow.execution.processed_hb_pipeline import run_processed_hb

        snap = create_snapshot(store, project_id)
        dataset_id = str(manifest.get("dataset_id") or "vendor-processed-hb")
        binding = store.get_dataset_binding(dataset_id, project_id=project_id)
        result = run_processed_hb(run_results / "compiled", run_results, data_root=binding, cancel_check=cancel_check)
        run_rows = []
        processed_root = run_results / "derivatives" / "processed_hb_first_level"
        run_manifest_path = processed_root / "run_manifest.csv"
        import csv

        with run_manifest_path.open(newline="", encoding="utf-8-sig") as stream:
            discovered_runs = list(csv.DictReader(stream))
        artifacts = [
            ArtifactSummary(
                artifact_id=name,
                type="processed_hb_derivative",
                path=path,
                relative_path=Path(path).relative_to(run_results).as_posix(),
                exists=True,
            )
            for name, path in result["artifacts"].items()
        ]
        for row in discovered_runs:
            record_id = row["fnirs_record_id"]
            status = result["record_statuses"][record_id]
            run_rows.append(
                RunSummary(
                    run_id=record_id,
                    status=status,
                    run=row.get("record_pair_id", ""),
                    atom_results=[],
                    artifacts=artifacts if status == "completed" else [],
                )
            )
        attempt = attempt_id or f"processed-hb-{uuid.uuid4().hex[:12]}"
        response = ExecuteResult(
            attempt_id=attempt,
            snapshot_id=snap.snapshot_id if snap else "",
            total_runs=len(run_rows),
            successful=result["successful_runs"],
            failed=result["failed_runs"],
            runs=run_rows,
            failure_ids=result["failure_ids"],
        )
        write_processed_receipts(run_results, response)
        if attempt_id:
            archive_run_results(run_results, outdir, response.snapshot_id)
        store.update_state(
            project_id,
            last_attempt_id=attempt,
            last_execution_status="failed" if result["failed_runs"] or not result["successful_runs"] else "completed",
            snapshot_id=snap.snapshot_id if snap else "",
        )
        return response

    try:
        from fnirs_flow.execution.service import (
            ExecutionCancelledError,
            ExecutionRequest,
            ExecutionService,
        )

        # Auto-create ProjectSnapshot before execute if flow has changed
        snap = create_snapshot(store, project_id)

        # Capture design commit_id for provenance anchoring
        design_head = store.get_design_head(project_id)
        design_commit_id = design_head["commit_id"] if design_head else ""
        snapshot_id = snap.snapshot_id if snap else ""
        recommendation = read_recommendation_decision(store, project_id)
        flow = store.get_flow(project_id) or {}
        guide = flow.get("metadata", {}).get("checklist", {}).get("guided_task", {})
        guided = bool(attempt_id and guide.get("mode") in {"own", "example"})
        if guided and not snapshot_id:
            raise ValueError("A formal guided run needs a saved snapshot before execution.")

        # Create execution request
        manifest = load_data_manifest(outdir / "compiled") or {}
        dataset_id = str(manifest.get("dataset_id", ""))
        binding = store.get_dataset_binding(dataset_id, project_id=project_id) if dataset_id else None
        if confirmed_data_root is not None:
            binding = confirmed_data_root
        request = ExecutionRequest(
            project_dir=str(run_results),
            input_project_dir=str(outdir),
            data_root=str(binding) if binding else None,
            outdir=str(run_results),
            attempt_id=attempt_id,
            commit_id=design_commit_id,
            snapshot_id=snapshot_id,
            recommendation_decision_id=(recommendation.decision_id if recommendation else ""),
            recommendation_rules_version=(recommendation.rules_version if recommendation else ""),
        )

        # Execute via ExecutionService
        service = ExecutionService(
            progress_callback=progress_callback,
            cancel_check=cancel_check,
            preprocessing_cache_project=outdir,
        )
        execution_result = service.execute(request)
        if attempt_id:
            archive_run_results(run_results, outdir, snapshot_id, confirmation)

        response = ExecuteResult(
            attempt_id=execution_result.attempt_id,
            approved_by=confirmation.get("approved_by") if confirmation else None,
            approved_at=confirmation.get("approved_at") if confirmation else None,
            snapshot_id=snapshot_id,
            commit_id=design_commit_id,
            total_runs=execution_result.total_runs,
            successful=execution_result.successful_runs,
            failed=execution_result.failed_runs,
            runs=[
                RunSummary(
                    run_id=rr.run_id,
                    status=rr.status,
                    subject="",
                    session="",
                    run="",
                    started_at=rr.started_at,
                    completed_at=rr.completed_at,
                    atom_results=[
                        AtomResultSummary(
                            atom_id=ar.atom_id,
                            status=ar.status,
                            output_handles=ar.output_handles,
                            artifacts=[
                                ArtifactSummary(
                                    artifact_id=art.get("artifact_id", ""),
                                    type=art.get("type", ""),
                                    uri=art.get("uri", art.get("path", "")),
                                    path=art.get("path", ""),
                                    resolved_path=art.get("resolved_path", ""),
                                    relative_path=art.get("relative_path", ""),
                                    checksum=art.get("checksum", ""),
                                    exists=art.get("exists", False),
                                    atom_id=art.get("atom_id", ar.atom_id),
                                    step_id=art.get("step_id", ""),
                                )
                                for art in ar.artifacts
                            ],
                            warnings=ar.warnings,
                            error=ar.error,
                        )
                        for ar in rr.atom_results
                    ],
                    artifacts=[
                        ArtifactSummary(
                            artifact_id=art.get("artifact_id", ""),
                            type=art.get("type", ""),
                            uri=art.get("uri", art.get("path", "")),
                            path=art.get("path", ""),
                            resolved_path=art.get("resolved_path", ""),
                            relative_path=art.get("relative_path", ""),
                            checksum=art.get("checksum", ""),
                            exists=art.get("exists", False),
                            atom_id=art.get("atom_id", ""),
                            step_id=art.get("step_id", ""),
                        )
                        for art in rr.artifacts
                    ],
                )
                for rr in execution_result.run_results
            ],
            failure_ids=execution_result.failure_ids,
        )
        store.update_state(
            project_id,
            last_attempt_id=execution_result.attempt_id,
            last_execution_status=(
                "failed"
                if execution_result.failure_ids or execution_result.failed_runs or execution_result.skipped_runs
                else "completed"
            ),
        )
        return response
    except (OSError, KeyError, ValueError, RuntimeError) as e:
        if isinstance(e, ProjectDataNotReadyError):
            raise
        if isinstance(e, ExecutionCancelledError):
            store.update_state(
                project_id,
                last_attempt_id=attempt_id,
                last_execution_status="cancelled",
            )
            logger.info("Execution cancelled for project %s", project_id)
            raise
        logger.exception("Execute failed for project %s: %s", project_id, e)
        raise


def _runnable_manifest_runs(
    compiled_dir: Path, data_root: Path | None = None, *, strict: bool = False,
) -> int:
    from fnirs_flow.execution.project_inputs import project_run

    manifest = load_data_manifest(compiled_dir)
    dag_path = compiled_dir / "execution_dag.json"
    if dag_path.is_file():
        try:
            dag = json.loads(dag_path.read_text(encoding="utf-8"))
            if project_run(dag, compiled_dir.parent, manifest):
                return 1
        except (OSError, ValueError) as exc:
            if strict:
                raise ProjectDataNotReadyError(f"DATA_NOT_READY: {exc}", project_input=True) from exc
            return 0
    if manifest is None or manifest.get("data_branch") == "standalone":
        return 0
    from fnirs_flow.infrastructure.uri import ProjectURI

    local_root = data_root
    runnable = 0
    if manifest.get("data_branch") == "vendor_processed_hb":
        for run in manifest.get("runs", []):
            value = str(run.get("signal_uri", ""))
            if value.startswith("external-data://") and local_root is not None:
                relative = value.split("external-data://", 1)[1]
                relative = relative.split("/", 1)[1] if "/" in relative else relative
                candidate = local_root / relative
                if not candidate.is_file():
                    candidate = local_root / Path(relative).name
            else:
                candidate = Path(value) if value else Path()
            if value and candidate.is_file():
                runnable += 1
        return runnable
    for run in manifest.get("subject_session_runs", []):
        value = str(run.get("uri") or run.get("path", ""))
        if value.startswith("external-data://") and local_root is not None:
            try:
                candidate = local_root / Path(*ProjectURI(value).path.parts)
            except ValueError:
                continue
        else:
            candidate = Path(value) if value else Path()
        if value and candidate.is_file():
            runnable += 1
    return runnable


def _assert_project_data_ready(compiled_dir: Path, data_root: Path | None = None) -> None:
    if _runnable_manifest_runs(compiled_dir, data_root, strict=True) == 0:
        raise ProjectDataNotReadyError(
            "DATA_NOT_READY: discover or relink at least one existing data run before execution"
        )


def get_project_status(store: ProjectStore, project_id: str) -> ProjectStatus | None:
    """Derive readiness from persisted Flow and artifacts so reloads are stable."""
    project = store.get(project_id)
    if project is None:
        return None
    flow = store.get_flow(project_id) or {}
    from fnirs_flow.compiler.matching import flows_match

    flow_revision = int(project.revision)
    state = store.get_project_state(project_id)
    compiled_dir = store.get_output_dir(project_id) / "compiled"
    compiled_flow_path = compiled_dir / "flow.json"
    compiled_flow: dict[str, Any] = {}
    if compiled_flow_path.exists():
        try:
            compiled_flow = json.loads(compiled_flow_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            compiled_flow = {}
    metadata = get_import_metadata(store, project_id)
    quarantined_atoms = list(metadata.get("quarantined_atoms", []))
    dag_path = compiled_dir / "execution_dag.json"
    if dag_path.exists():
        try:
            dag = json.loads(dag_path.read_text(encoding="utf-8"))
            from fnirs_flow.execution.dag_payload import execution_atoms

            quarantined_atoms.extend(
                str(atom.get("atom_id") or atom.get("atom_type") or "<unknown>")
                for atom in execution_atoms(dag)
                if str(atom.get("security_status", "trusted")) in {"quarantined", "blocked"}
            )
        except (json.JSONDecodeError, OSError):
            pass
    quarantined_atoms = list(dict.fromkeys(quarantined_atoms))
    read_only = bool(metadata.get("read_only", False))
    compiled = bool(compiled_flow and (read_only or flows_match(compiled_flow, flow)))
    manifest = load_data_manifest(compiled_dir) or {}
    dataset_id = str(manifest.get("dataset_id", ""))
    binding = store.get_dataset_binding(dataset_id, project_id=project_id) if dataset_id else None
    runnable_runs = _runnable_manifest_runs(compiled_dir, binding) if compiled else 0
    validated_flow = state.get("validated_flow")
    validated = bool(
        flow and ((isinstance(validated_flow, dict) and flows_match(validated_flow, flow)) or (read_only and compiled))
    )
    return ProjectStatus(
        flow_saved=bool(flow),
        validated=validated,
        compiled=compiled,
        data_discovered=runnable_runs > 0,
        runnable_runs=runnable_runs,
        executed=bool(state.get("last_attempt_id")),
        flow_revision=flow_revision,
        compiled_revision=int(state.get("compiled_revision", 0)) if compiled else 0,
        last_attempt_id=state.get("last_attempt_id", ""),
        last_execution_status=state.get("last_execution_status", ""),
        read_only=read_only,
        quarantined_atoms=quarantined_atoms,
    )
