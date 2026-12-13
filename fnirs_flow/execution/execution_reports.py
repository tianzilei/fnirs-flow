"""Coordinate attempt artifacts, provenance, and execution reports."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fnirs_flow.execution.artifacts import ArtifactRecord, ArtifactStore, write_artifact_manifest
from fnirs_flow.execution.concurrency import EffectiveConcurrency
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.failures import FailureStore
from fnirs_flow.execution.models import AtomExecutionResult, ExecutionRequest, ExecutionResult, RunExecutionResult
from fnirs_flow.execution.provenance import ProvenanceRecord


class AttemptArtifacts:
    """Collect the artifacts, provenance, and failures for one attempt."""

    def __init__(self, request: ExecutionRequest, concurrency: EffectiveConcurrency) -> None:
        self.artifact_store = ArtifactStore()
        self.provenance = ProvenanceRecord()
        if request.commit_id or request.snapshot_id:
            self.provenance.set_design_anchor(
                commit_id=request.commit_id,
                snapshot_id=request.snapshot_id,
            )
        if request.recommendation_decision_id:
            self.provenance.set_recommendation_anchor(
                decision_id=request.recommendation_decision_id,
                rules_version=request.recommendation_rules_version,
            )
        self.provenance.log(
            step_id="execution/concurrency",
            parameters={"concurrency": concurrency.as_dict(), "lineage": {"predecessor_atom_ids": []}},
        )
        self.failure_store = FailureStore()

    def collect_run(self, run_ctx: RunContext, run_result: RunExecutionResult) -> None:
        # Collect artifacts from this run
        for artifact_index, art in enumerate(run_result.artifacts):
            self.artifact_store.register(
                ArtifactRecord(
                    artifact_id=art.get("artifact_id")
                    or f"{run_result.run_id}_{art.get('atom_id', 'run')}_{artifact_index}",
                    subject=run_ctx.subject,
                    session=run_ctx.session,
                    task=run_ctx.task,
                    run=run_ctx.run,
                    step_id=art.get("step_id") or art.get("atom_id", ""),
                    artifact_type=art.get("type", ""),
                    uri=art.get("uri", art.get("path", "")),
                    path=art.get("uri", art.get("path", "")),
                    sha256=art.get("checksum", ""),
                )
            )

        # Record provenance for each atom
        for ar in run_result.atom_results:
            self.provenance.log(
                step_id=f"{run_result.run_id}/{ar.atom_id}",
                parameters={
                    "status": ar.status,
                    "output_handles": ar.output_handles,
                    "lineage": ar.provenance,
                },
            )

        # Record failures
        if run_result.status == "failed":
            for ar in run_result.atom_results:
                if ar.status == "failed":
                    self.failure_store.register(
                        subject=run_ctx.subject,
                        session=run_ctx.session,
                        run=run_ctx.run,
                        atom_id=ar.atom_id,
                        message=ar.error or "Unknown error",
                    )

    def register_group_artifacts(self, group_artifacts: list[dict[str, Any]], registered_ids: set[str]) -> None:
        for artifact in group_artifacts:
            if artifact["artifact_id"] in registered_ids:
                continue
            self.artifact_store.register(
                ArtifactRecord(
                    artifact_id=artifact["artifact_id"],
                    step_id=artifact["step_id"],
                    artifact_type=artifact["type"],
                    uri=artifact["uri"],
                    path=artifact["uri"],
                    sha256=artifact["checksum"],
                )
            )

    def persist(self, attempt_id: str, logdir: Path, outdir: Path) -> None:
        write_artifact_manifest(
            self.artifact_store.to_manifest(run_id=attempt_id),
            logdir,
        )
        self.provenance.write(logdir, project_root=outdir)
        # Always replace the manifests so a successful retry cannot retain
        # failures from a previous attempt in the same output directory.
        self.failure_store.write_json(logdir)
        self.failure_store.write_csv(logdir)


def attach_group_artifacts(
    group_artifacts: list[dict[str, Any]], group_atom_results: list[AtomExecutionResult], group_path: Path | None,
) -> None:
    """Attribute deferred group receipts to their unique completed producers."""
    group_sources_by_operation: dict[str, list[AtomExecutionResult]] = {}
    for atom in group_atom_results:
        group_sources_by_operation.setdefault(str(atom.provenance.get("operation", "")), []).append(atom)
    for artifact in group_artifacts:
        if artifact["type"] == "GroupSummaryTable" and (
            group_path is None or Path(artifact["resolved_path"]) != group_path.resolve()
        ):
            continue
        # Deferred group tables use their producing operation as step_id.
        # Other group producers attach their own per-execution receipts.
        owners = group_sources_by_operation.get(str(artifact["step_id"]), [])
        if len(owners) == 1 and owners[0].status == "completed":
            owner = owners[0]
            if all(item["artifact_id"] != artifact["artifact_id"] for item in owner.artifacts):
                owner.artifacts.append({**artifact, "atom_id": owner.atom_id, "source_atom_ids": [owner.atom_id]})


def register_shared_stage(
    stage: RunExecutionResult, registered_ids: set[str], artifact_store: ArtifactStore,
    provenance: ProvenanceRecord, failure_store: FailureStore,
) -> None:
    for atom in stage.atom_results:
        for artifact_index, art in enumerate(atom.artifacts):
            artifact_id = art.get("artifact_id") or f"{stage.run_id}_{atom.atom_id}_{artifact_index}"
            if artifact_id in registered_ids:
                continue
            registered_ids.add(artifact_id)
            artifact_store.register(
                ArtifactRecord(
                    artifact_id=artifact_id,
                    step_id=art.get("step_id") or atom.atom_id,
                    artifact_type=art.get("type", ""),
                    uri=art.get("uri", art.get("path", "")),
                    path=art.get("uri", art.get("path", "")),
                    sha256=art.get("checksum", ""),
                )
            )
        provenance.log(
            step_id=f"{stage.run_id}/{atom.atom_id}",
            parameters={
                "status": atom.status,
                "output_handles": atom.output_handles,
                "lineage": atom.provenance,
            },
        )
        if atom.status == "failed":
            failure_store.register(
                run=stage.run_id,
                atom_id=atom.atom_id,
                message=atom.error or f"Unknown {stage.run_id} execution error",
            )


def write_execution_summary(
    result: ExecutionResult,
    logdir: Path,
) -> None:
    """Write execution summary to logs directory."""
    logdir.mkdir(parents=True, exist_ok=True)

    summary = {
        "attempt_id": result.attempt_id,
        "methods": result.methods,
        "total_runs": result.total_runs,
        "successful_runs": result.successful_runs,
        "failed_runs": result.failed_runs,
        "skipped_runs": result.skipped_runs,
        "failure_ids": result.failure_ids,
        "started_at": result.started_at,
        "completed_at": result.completed_at,
        "concurrency": result.concurrency,
        "run_results": [
            {
                "run_id": run.run_id,
                "status": run.status,
                "planned_steps": run.planned_steps,
                "completed_steps": run.completed_steps,
                "failed_step": run.failed_step,
                "failed_error_code": run.failed_error_code,
                "failed_error": run.failed_error,
                "skipped_steps": run.skipped_steps,
                "atom_statuses": {atom.atom_id: atom.status for atom in run.atom_results},
                "atom_warnings": {
                    atom.atom_id: atom.warnings for atom in run.atom_results if atom.warnings
                },
            }
            for run in result.run_results
        ],
    }
    (logdir / "execution_summary.json").write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )

    # Write action attempts
    attempts = []
    for rr in result.run_results:
        attempts.append(
            {
                "attempt_id": f"{result.attempt_id}_{rr.run_id}",
                "run_id": rr.run_id,
                "status": rr.status,
                "started_at": rr.started_at,
                "completed_at": rr.completed_at,
            }
        )
    (logdir / "action_attempts.json").write_text(
        json.dumps(attempts, indent=2),
        encoding="utf-8",
    )


def write_dependency_provenance(
    compiled_dir: Path,
    logdir: Path,
    dag: dict[str, Any],
    run_results: list[RunExecutionResult] | None = None,
) -> None:
    """Write dependency provenance for the execution.

    §16 MVP: runtime artifacts record actual dependency and backend versions.
    §11: environment_manifest.json, backend_probe.json
    """
    import platform
    import sys

    logdir.mkdir(parents=True, exist_ok=True)

    # Collect backend information from DAG
    atoms_list = execution_atoms(dag)
    backends_used: dict[str, dict[str, Any]] = {}

    for atom in atoms_list:
        backend_id = atom.get("backend_id")
        if backend_id and backend_id not in backends_used:
            backends_used[backend_id] = {
                "backend_id": backend_id,
                "dependency_profile_id": atom.get("dependency_profile_id"),
                "required_capabilities": atom.get("required_capabilities", []),
            }

    isolated_versions: dict[str, dict[str, str]] = {}
    for run in run_results or []:
        for atom_result in run.atom_results:
            provenance = atom_result.provenance
            if backend := provenance.get("backend_worker"):
                manifest = backends_used.setdefault(backend, {"backend_id": backend})
                manifest["execution_mode"] = "isolated_worker"
                if versions := provenance.get("backend_versions"):
                    isolated_versions[backend] = versions

    # Try to get actual backend versions
    backend_versions: dict[str, str] = {}
    for backend_id in backends_used:
        if backends_used[backend_id].get("execution_mode") == "isolated_worker":
            versions = isolated_versions.get(backend_id, {})
            backend_versions[backend_id] = (
                ", ".join(f"{key}={value}" for key, value in sorted(versions.items()))
                if versions else "unknown"
            )
            continue
        try:
            import importlib.metadata

            if backend_id == "cedalion":
                version = importlib.metadata.version("cedalion")
                backend_versions[backend_id] = version
            elif backend_id == "mne_nirs":
                mne_version = importlib.metadata.version("mne")
                mne_nirs_version = importlib.metadata.version("mne-nirs")
                backend_versions[backend_id] = f"mne={mne_version}, mne-nirs={mne_nirs_version}"
        except importlib.metadata.PackageNotFoundError:
            backend_versions[backend_id] = "not installed"

    # Write environment manifest
    env_manifest = {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "platform": platform.platform(),
        "backends_used": backends_used,
        "backend_versions": backend_versions,
        "execution_timestamp": datetime.now(timezone.utc).isoformat(),
    }
    (logdir / "environment_manifest.json").write_text(
        json.dumps(env_manifest, indent=2),
        encoding="utf-8",
    )

    # Copy dependency plan if exists
    dep_plan_path = compiled_dir / "dependency_plan.json"
    if dep_plan_path.exists():
        import shutil

        shutil.copy2(dep_plan_path, logdir / "dependency_plan.json")

    # Write backend probe results
    backend_probe: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "backends": {},
    }
    for backend_id in backends_used:
        backend_probe["backends"][backend_id] = {
            "version": backend_versions.get(backend_id, "unknown"),
            "available": backend_versions.get(backend_id) not in {None, "unknown", "not installed"},
        }
    (logdir / "backend_probe.json").write_text(
        json.dumps(backend_probe, indent=2),
        encoding="utf-8",
    )
