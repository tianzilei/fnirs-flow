"""Coordinate plan loading, run scheduling, shared stages, and publication."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from fnirs_flow.execution.analysis_methods import METHODS_FILE, write_execution_methods
from fnirs_flow.execution.artifact_writer import path_artifact_summary
from fnirs_flow.execution.artifacts import ArtifactStore
from fnirs_flow.execution.concurrency import resolve_concurrency
from fnirs_flow.execution.engine import RunContext, ensure_derivatives_layout
from fnirs_flow.execution.execution_reports import AttemptArtifacts, attach_group_artifacts
from fnirs_flow.execution.failures import FailureStore
from fnirs_flow.execution.group_executor import GroupExecutor, finalize_group_model_atoms
from fnirs_flow.execution.group_inputs import GroupInputs
from fnirs_flow.execution.method_files import publish_methods
from fnirs_flow.execution.models import ExecutionRequest, ExecutionResult, RunExecutionResult
from fnirs_flow.execution.plan_loader import validate_dag
from fnirs_flow.execution.project_data_export import execute_data_exports, execute_project_report_atoms
from fnirs_flow.execution.provenance import ProvenanceRecord
from fnirs_flow.execution.run_executor import RunExecutor
from fnirs_flow.execution.run_scheduler import execute_runs
from fnirs_flow.infrastructure.filesystem import remove_macos_metadata_paths
from fnirs_flow.settings import Settings


class ExecutionServiceHost(Protocol):
    _active_project_dir: Path | None
    _active_attempt_id: str
    _active_blas_threads: int
    runtime_settings: Settings
    preprocessing_cache_project: Path | None
    group_executor: GroupExecutor
    run_executor: RunExecutor

    def _check_cancelled(self) -> None: ...

    def _emit_progress(self, event_type: str, **details: Any) -> None: ...

    def _load_plan(self, compiled_dir: Path) -> dict[str, Any]: ...

    def _load_dag(self, compiled_dir: Path) -> dict[str, Any]: ...

    def _resolve_runs(
        self,
        compiled_dir: Path,
        request: ExecutionRequest,
    ) -> list[RunContext]: ...

    @staticmethod
    def _extract_group_config(plan: dict[str, Any], dag: dict[str, Any]) -> dict[str, Any]: ...

    def _collect_group_result_artifacts(self, outdir: Path) -> list[dict[str, Any]]: ...

    @staticmethod
    def _register_shared_stage(
        stage: RunExecutionResult, registered_ids: set[str], artifact_store: ArtifactStore,
        provenance: ProvenanceRecord, failure_store: FailureStore,
    ) -> None: ...

    def _write_execution_summary(
        self,
        result: ExecutionResult,
        logdir: Path,
    ) -> None: ...

    def _write_dependency_provenance(
        self,
        compiled_dir: Path,
        logdir: Path,
        dag: dict[str, Any],
        run_results: list[RunExecutionResult] | None = None,
    ) -> None: ...


class ExecutionOrchestrator:
    def __init__(self, service: ExecutionServiceHost) -> None:
        self.service = service

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        """Execute a full analysis pipeline.

        This is the main entry point that CLI, API, and WebUI all call.
        """
        project_dir = Path(request.project_dir)
        self.service._active_project_dir = Path(request.input_project_dir or project_dir).resolve()
        compiled_dir = project_dir / "compiled"
        required = ("plan.json", "execution_dag.json")
        if not all((compiled_dir / name).is_file() for name in required) and all(
            (project_dir / name).is_file() for name in required
        ):
            compiled_dir = project_dir

        # Load plan and DAG
        plan = self.service._load_plan(compiled_dir)
        dag = self.service._load_dag(compiled_dir)
        validate_dag(dag, self.service.runtime_settings)
        plan_data = plan.get("plan", plan) if "plan" in plan else plan

        # Resolve data runs
        runs = self.service._resolve_runs(
            compiled_dir,
            request,
        )
        concurrency = resolve_concurrency(self.service.runtime_settings, run_count=len(runs))
        self.service._active_blas_threads = concurrency.blas_threads

        # Set up output directories
        outdir = Path(request.outdir) if request.outdir else project_dir
        dirs = ensure_derivatives_layout(outdir)

        attempt_id = request.attempt_id or f"attempt-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}"
        self.service._active_attempt_id = attempt_id
        started_at = datetime.now(timezone.utc).isoformat()
        self.service._emit_progress("execution_started", total_runs=len(runs))

        artifacts = AttemptArtifacts(request, concurrency)
        group_inputs = GroupInputs.read(compiled_dir)
        group_atom_results = self.service.group_executor.execute_atoms(dag, outdir, inputs=group_inputs)
        run_results = execute_runs(
            runs, plan_data, dag, outdir, concurrency, self.service.run_executor,
            attempt_id=attempt_id, project_dir=str(self.service._active_project_dir),
            continue_on_failure=request.continue_on_failure,
            check_cancelled=self.service._check_cancelled, emit_progress=self.service._emit_progress,
            runtime_settings=self.service.runtime_settings,
            preprocessing_cache_project=self.service.preprocessing_cache_project,
        )
        for run_ctx, run_result in zip(runs, run_results, strict=True):
            artifacts.collect_run(run_ctx, run_result)

        group_path = self.service.group_executor.generate_summary(
            run_results,
            outdir,
            group_config=type(self.service)._extract_group_config(plan_data, dag),
            inputs=group_inputs,
        )
        finalize_group_model_atoms(group_atom_results, outdir)
        group_artifacts = self.service._collect_group_result_artifacts(outdir)
        attach_group_artifacts(group_artifacts, group_atom_results, group_path)
        project_atom_results = execute_data_exports(
            dag, outdir, attempt_id, run_results, group_atom_results, self.service._check_cancelled,
        )

        # A project-level package exporter must see this attempt's report.
        methods = outdir / METHODS_FILE
        methods_artifacts = []

        def write_report() -> None:
            write_execution_methods(methods, dag, run_results, group_atom_results, group_path, attempt_id)
            methods_artifacts.append(path_artifact_summary(
                methods, outdir, artifact_type="AnalysisMethodsText",
                artifact_id=f"{attempt_id}-methods", step_id="analysis_methods",
            ))

        receipt = publish_methods(methods, compiled_dir, write_report)
        if receipt["status"] != "published":
            methods_artifacts.clear()
        project_atom_results.extend(
            execute_project_report_atoms(
                dag, compiled_dir, outdir, attempt_id, run_results, self.service._check_cancelled, methods=receipt,
            )
        )

        stage_runs = []
        for scope, atom_results in (("group", group_atom_results), ("project", project_atom_results)):
            if atom_results:
                stage_runs.append(RunExecutionResult(
                    run_id=scope,
                    status="failed" if any(item.status != "completed" for item in atom_results) else "completed",
                    atom_results=atom_results,
                    artifacts=[artifact for atom in atom_results for artifact in atom.artifacts],
                    started_at=started_at, completed_at=datetime.now(timezone.utc).isoformat(),
                ))
        registered_ids = {record.artifact_id for record in artifacts.artifact_store.all()}
        for stage in stage_runs:
            self.service._register_shared_stage(
                stage, registered_ids, artifacts.artifact_store, artifacts.provenance, artifacts.failure_store,
            )

        # Summarize
        successful = sum(1 for r in run_results if r.status == "completed")
        skipped = sum(1 for r in run_results if r.status == "skipped")
        failure_ids = [r.run_id for r in [*run_results, *stage_runs] if r.status == "failed"]
        failed = sum(r.status == "failed" for r in run_results)
        completed_at = datetime.now(timezone.utc).isoformat()
        shared_artifacts = {item["artifact_id"]: item for item in group_artifacts}
        for stage in stage_runs:
            for item in stage.artifacts:
                shared_artifacts[item["artifact_id"]] = item

        result = ExecutionResult(
            attempt_id=attempt_id,
            total_runs=len(runs),
            successful_runs=successful,
            failed_runs=failed,
            skipped_runs=skipped,
            run_results=[*run_results, *stage_runs],
            artifacts=[artifact for run in run_results for artifact in run.artifacts] + list(shared_artifacts.values()),
            failure_ids=failure_ids,
            started_at=started_at,
            completed_at=completed_at,
            concurrency=concurrency.as_dict(),
        )

        if group_path:
            result.reports.append(str(group_path))
        result.methods = receipt
        if methods_artifacts:
            result.reports.append(str(methods))
            result.artifacts.extend(methods_artifacts)
        group_run = next((stage for stage in stage_runs if stage.run_id == "group"), None)
        if group_run is not None:
            existing = {item["artifact_id"] for item in group_run.artifacts}
            group_run.artifacts.extend(item for item in group_artifacts if item["artifact_id"] not in existing)

        artifacts.register_group_artifacts([*group_artifacts, *methods_artifacts], registered_ids)
        self.service._write_execution_summary(result, dirs["logs"])
        artifacts.persist(attempt_id, dirs["logs"], outdir)

        # Runtime artifacts record actual dependency and backend versions.
        self.service._write_dependency_provenance(compiled_dir, dirs["logs"], dag, run_results)

        self.service._emit_progress(
            "execution_completed",
            successful=successful,
            failed=failed,
            project_failed="project" in failure_ids,
            skipped=skipped,
        )
        remove_macos_metadata_paths(outdir)
        return result
