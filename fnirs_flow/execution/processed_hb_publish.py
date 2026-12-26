"""Publishing stage: derivative tables, manifests, and artifact hashes."""

from __future__ import annotations

import json
import platform
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

import fnirs_flow
from fnirs_flow.adapters.vendor_processed_hb import PARSER_VERSION
from fnirs_flow.analysis.design_models import DESIGN_IMPLEMENTATION_VERSION
from fnirs_flow.analysis.first_level_solvers import SOLVER_IMPLEMENTATION_VERSION
from fnirs_flow.data.processed_hb_models import DataManifest
from fnirs_flow.execution.method_files import publish_processed_methods
from fnirs_flow.execution.processed_hb_outputs import write_processed_hb_derivatives
from fnirs_flow.execution.processed_hb_runtime import _git_commit, _portable_execution_command
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.processed_hb import (
    freeze_processed_hb_feature_artifacts,
    processed_hb_feature_dictionary,
    write_processed_hb_ml_derivatives,
)


@dataclass(frozen=True)
class PublishContext:
    """Accumulated execution state handed to the publishing stage."""

    compiled: Path
    derivatives: Path
    manifest: DataManifest
    preset: dict[str, Any]
    preset_path: Path
    models: list[str]
    solver: Any
    rows: dict[str, list[dict[str, Any]]]
    requested_estimands: set[tuple[str, str, str]]
    eligible_pairs: set[str]
    successful_pairs: set[str]
    successful_records: set[str]
    started: datetime
    resolved_mapping_path: Path | None
    fnirs_record_ids: list[str] | None
    record_pair_ids: list[str] | None


def publish_run(ctx: PublishContext) -> dict[str, Any]:
    """Write derivative tables and the analysis manifest for a finished run."""
    compiled = ctx.compiled
    derivatives = ctx.derivatives
    manifest = ctx.manifest
    preset = ctx.preset
    preset_path = ctx.preset_path
    models = ctx.models
    solver = ctx.solver
    rows = ctx.rows
    requested_estimands = ctx.requested_estimands
    eligible_pairs = ctx.eligible_pairs
    successful_pairs = ctx.successful_pairs
    started = ctx.started
    resolved_mapping_path = ctx.resolved_mapping_path
    fnirs_record_ids = ctx.fnirs_record_ids
    record_pair_ids = ctx.record_pair_ids

    finished = datetime.now(timezone.utc)
    # A secondary window failure is auditable without invalidating a successful primary fit.
    statuses = {
        row["fnirs_record_id"]: (
            "completed" if row["fnirs_record_id"] in ctx.successful_records else
            "skipped" if not row["analysis_included"] or not row.get("event_primary_eligible", True) else "failed"
        )
        for row in rows["runs"]
    }
    failed_ids = {record_id for record_id, status in statuses.items() if status == "failed"}
    counts = Counter(statuses.values())
    summary = Counter(row.get("reason_code", "") for row in rows["exclusions"])
    contrast_counts = {}
    for model_id, contrast_id, chromophore in sorted(requested_estimands):
        matching = [
            row
            for row in rows["contrasts"]
            if row.get("model_id") == model_id
            and row.get("contrast_id") == contrast_id
            and row.get("chromophore") == chromophore
        ]
        attempted = {row["record_pair_id"] for row in matching}
        succeeded = {
            row["record_pair_id"]
            for row in matching
            if row.get("calculation_status") == "success" and row.get("qc_status") == "pass"
        }
        contrast_counts[f"{model_id}:{contrast_id}:{chromophore}"] = {
            "eligible": len(eligible_pairs),
            "attempted": len(attempted),
            "succeeded": len(succeeded),
            "failed": len(eligible_pairs - succeeded),
        }
    analysis_manifest = {
        "derivatives_contract": "1.0.0",
        "flow_schema": "0.4.0",
        "data_manifest_schema": "0.2.0",
        "analysis_version": preset["analysis_version"],
        "status": preset["status"],
        "fnirs_flow_version": fnirs_flow.__version__,
        "git_commit": _git_commit(),
        "python": sys.version,
        "os": platform.platform(),
        "numpy": np.__version__,
        "scipy": __import__("scipy").__version__,
        "statsmodels": __import__("statsmodels").__version__,
        "mne": __import__("mne").__version__,
        "solver": solver,
        "solver_config": preset["solver_config"],
        "covariance_config": preset["covariance_config"],
        "design_gates": preset["design_gates"],
        "record_status_counts": dict(counts),
        "expected_counts": {
            "runs": len(rows["runs"]),
            "local_inputs": sum(r.get("discovery_status") == "available" for r in rows["runs"]),
            "header_warning_decisions": sum(
                r.get("reason_code") in {"HEADER_POINT_COUNT_MISMATCH", "HEADER_END_TIME_MISMATCH"}
                for r in rows["exclusions"]
            ),
        },
        "qc_gates": preset["qc_gates"],
        "time_regularization": preset["time_regularization"],
        "parser": {"name": "vendor_processed_hb", "version": PARSER_VERSION},
        "design_implementation_version": DESIGN_IMPLEMENTATION_VERSION,
        "solver_implementation_version": SOLVER_IMPLEMENTATION_VERSION,
        "execution": {"record_concurrency": 1, "blas_threads": "environment", "random_seed": None},
        "frozen_input_sha256": manifest.frozen_input_sha256,
        "filters": {"fnirs_record_ids": fnirs_record_ids or [], "record_pair_ids": record_pair_ids or []},
        "started_at": started.isoformat(),
        "completed_at": finished.isoformat(),
        "exit_status": (
            "success"
            if not any(row.get("status") in {"fail", "excluded"} for row in rows["exclusions"])
            else "completed_with_exclusions"
        ),
        "successful_record_pairs_by_chromophore": {"hbo": len(successful_pairs), "hbr": len(successful_pairs)},
        "requested_models": list(models),
        "available_record_pairs_by_model_chromophore": {
            f"{model}:{chromophore}": len(
                {
                    row["record_pair_id"]
                    for row in rows["estimates"]
                    if row["model_id"] == model
                    and row["chromophore"] == chromophore
                    and row["calculation_status"] == "success"
                }
            )
            for model in models
            for chromophore in ("hbo", "hbr")
        },
        "record_pairs_by_contrast_chromophore": contrast_counts,
        "solver_requested_effective": dict(
            Counter(f"{row['solver_requested']}->{row['solver_effective']}" for row in rows["residual_qc"])
        ),
        "reason_code_counts": dict(summary),
        "stable_sort": "record/model/channel/chromophore/regressor",
    }
    for values in rows.values():
        values.sort(
            key=lambda item: tuple(
                str(item.get(key, ""))
                for key in (
                    "fnirs_record_id",
                    "model_id",
                    "channel",
                    "chromophore",
                    "regressor",
                    "regressor_i",
                    "regressor_j",
                    "contrast_id",
                )
            )
        )
    paths = write_processed_hb_derivatives(
        derivatives,
        provenance=rows["provenance"],
        runs=rows["runs"],
        events=rows["events"],
        designs=rows["designs"],
        estimates=rows["estimates"],
        covariance=rows["covariance"],
        contrasts=rows["contrasts"],
        residual_qc=rows["residual_qc"],
        exclusions=rows["exclusions"],
        channel_map=rows["channel_map"],
        analysis_manifest=analysis_manifest,
    )
    ml_root = derivatives / "processed_hb_window_features"
    if rows.get("window_features"):
        # Rewrite once after all records so the derivative tables contain the
        # complete cohort rather than being overwritten per recording.
        write_processed_hb_ml_derivatives(
            ml_root,
            features=rows["window_features"],
            qc=rows["window_qc"],
            availability=rows["window_availability"],
            annotations={
                str(row.get("channel_id", row.get("vendor_channel_number", ""))): row
                for row in rows["channel_annotations"]
            }.values(),
            input_manifest=[r for r in rows["runs"] if r.get("discovery_status") == "available"],
            feature_dictionary=processed_hb_feature_dictionary(),
            provenance={
                "software_version": fnirs_flow.__version__,
                "git_commit": _git_commit(),
                "window_set_version": preset.get("window_set_version", ""),
            },
        )
    if (ml_root / "channel_window_features.csv.gz").exists():
        freeze_processed_hb_feature_artifacts(
            ml_root,
            config_path=preset_path,
            input_manifest_path=compiled / "data_manifest.json",
            mapping_path=resolved_mapping_path,
            software_version=fnirs_flow.__version__,
            git_commit=_git_commit(),
            command=_portable_execution_command(),
            approval_status="pending",
            freeze_id=analysis_manifest.get("analysis_version", preset.get("analysis_version", "v1")),
        )
    report = publish_processed_methods(analysis_manifest, rows, preset, compiled, derivatives, paths)
    analysis_manifest["output_artifact_sha256"] = {
        path.relative_to(derivatives).as_posix(): sha256_file(path)
        for path in sorted(derivatives.rglob("*"))
        if path.is_file() and path != paths["analysis_manifest"] and (path != report or "methods" in paths)
    }
    dag_path = compiled / "execution_dag.json"
    if dag_path.is_file() and successful_pairs:
        outputs_by_operation = {
            "frozen_manifest_discovery": ("run_manifest.csv",),
            "read_vendor_processed_hb": ("input_provenance.csv", "channel_map.csv"),
            "ingest_frozen_events": ("event_ingestion_audit.csv",),
            "regularize_processed_hb_time": ("input_provenance.csv",),
            "compile_processed_hb_designs": ("design_matrix_manifest.csv",),
            "fit_processed_hb_first_level": ("first_level_glm_estimates.csv", "first_level_glm_covariance.csv"),
            "estimate_full_contrasts": ("first_level_contrasts.csv",),
            "write_processed_hb_derivatives": ("run_manifest.csv", "first_level_contrasts.csv"),
        }
        digests = analysis_manifest["output_artifact_sha256"]
        analysis_manifest["atom_artifacts"] = [
            {
                "atom_id": atom["atom_id"],
                "template_id": atom["template_id"],
                "template_definition_sha256": atom["template_definition_sha256"],
                "operation": atom["operation"],
                "artifacts": {name: digests[name] for name in outputs_by_operation[atom["operation"]]},
            }
            for atom in json.loads(dag_path.read_text(encoding="utf-8"))["atoms"]
            if atom.get("template_id") and atom.get("template_definition_sha256")
            and atom.get("operation") in outputs_by_operation
            and all(name in digests for name in outputs_by_operation[atom["operation"]])
        ]
    # Write directly to avoid Windows replacement failures on the existing manifest.
    paths["analysis_manifest"].write_text(
        json.dumps(analysis_manifest, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8"
    )
    return {
        "derivatives": str(derivatives),
        "record_statuses": statuses,
        "total_runs": len(statuses),
        "successful_runs": counts["completed"],
        "failed_runs": counts["failed"],
        "skipped_runs": counts["skipped"],
        "failure_ids": sorted(failed_ids),
        "successful_record_pairs": len(successful_pairs),
        "exclusions": len(rows["exclusions"]),
        "artifacts": {key: str(value) for key, value in paths.items()},
    }
