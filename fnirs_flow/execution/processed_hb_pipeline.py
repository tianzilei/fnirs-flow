"""End-to-end project executor for the manifest-driven processed-Hb branch."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np

from fnirs_flow.adapters.processed_hb_mne_bridge import regularize_processed_hb_time
from fnirs_flow.adapters.vendor_processed_hb import parse_vendor_processed_hb
from fnirs_flow.analysis.contrasts import estimate_contrast
from fnirs_flow.analysis.design_models import bind_design_contrasts
from fnirs_flow.analysis.first_level_solvers import SolverConfig, fit_first_level, least_squares
from fnirs_flow.analysis.numerics import lag_one_correlation
from fnirs_flow.data.frozen_events import ingest_frozen_events
from fnirs_flow.data.processed_hb_models import ProcessedHbRun
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.processed_hb_designs import (
    PROCESSED_HB_MODEL_IDS as PROCESSED_HB_MODEL_IDS,
)
from fnirs_flow.execution.processed_hb_designs import (
    _contrast_definitions,
    compile_record_designs,
)
from fnirs_flow.execution.processed_hb_inputs import read_record_window_config
from fnirs_flow.execution.processed_hb_outputs import (
    object_dict,
    write_design_matrix,
    write_native_timestamps,
)
from fnirs_flow.execution.processed_hb_preflight import (
    RunContext,
    _resolve,
    _resolve_manifest_artifact,
    load_run_context,
)
from fnirs_flow.execution.processed_hb_publish import PublishContext, publish_run
from fnirs_flow.execution.processed_hb_runtime import _failure_stage, _task_mark_observation
from fnirs_flow.execution.processed_hb_selection import dry_run_processed_hb as dry_run_processed_hb
from fnirs_flow.execution.processed_hb_selection import select_records
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.processed_hb import (
    aggregate_window_modality_availability,
    evaluate_processed_hb_window_qc,
    extract_processed_hb_channel_window_features,
    ingest_frozen_window_set,
    join_channel_annotation_table,
    read_processed_hb_artifact_mask,
)


class _SkipWindowBranch(Exception):
    """Skip a reported window or QC failure while retaining main-model eligibility."""


def run_processed_hb(
    compiled_dir: str | Path,
    outdir: str | Path,
    *,
    data_root: str | Path | None = None,
    fnirs_record_ids: list[str] | None = None,
    record_pair_ids: list[str] | None = None,
    participant_labels: list[str] | None = None,
    session_labels: list[str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    def check_cancelled() -> None:
        if cancel_check is not None and cancel_check():
            raise ExecutionCancelledError("Processed-Hb execution cancelled")

    check_cancelled()
    context = load_run_context(compiled_dir, outdir, data_root)
    selected = select_records(context.manifest, fnirs_record_ids, record_pair_ids, participant_labels, session_labels)
    if participant_labels or session_labels:
        fnirs_record_ids = [run.fnirs_record_id for run in selected]
    target = context.derivatives
    target.parent.mkdir(parents=True, exist_ok=True)
    # Compute in isolation so that retries cannot inherit old matrices, timestamps or freezes.
    with TemporaryDirectory(dir=target.parent, prefix=".processed-hb-") as temporary:
        stage = Path(temporary)
        result = _process_records(
            context, selected, stage, data_root, fnirs_record_ids, record_pair_ids, check_cancelled,
        )
        check_cancelled()
        _publish_files(stage, target)
    result["derivatives"] = str(target)
    result["artifacts"] = {key: str(target / Path(value).name) for key, value in result["artifacts"].items()}
    return result


def _publish_files(stage: Path, target: Path) -> None:
    """Replace generated files only, retaining independent outputs such as dry-run reports."""
    import json

    manifest = "analysis_manifest.json"
    target.mkdir(parents=True, exist_ok=True)
    if (target / manifest).is_file():
        prior = json.loads((target / manifest).read_text(encoding="utf-8")).get("output_artifact_sha256", {})
        for name, digest in prior.items():
            relative = Path(name)
            if len(relative.parts) != 2 or relative.parts[0] not in {
                "native_timestamps", "design_matrices", "processed_hb_window_features",
            }:
                continue
            old = target / relative
            if old.parent.is_symlink() or old.is_symlink():
                raise ValueError("Unexpected link in processed-Hb derivative directory")
            if old.is_file() and not (stage / relative).exists() and sha256_file(old) == digest:
                old.unlink()
    for path in sorted(stage.rglob("*")):
        if not path.is_file() or path == stage / manifest:
            continue
        dest = target / path.relative_to(stage)
        dest.parent.mkdir(parents=True, exist_ok=True)
        path.replace(dest)
    (stage / manifest).replace(target / manifest)


def _process_records(
    context: RunContext, selected: list[ProcessedHbRun], derivatives: Path, data_root: str | Path | None,
    fnirs_record_ids: list[str] | None, record_pair_ids: list[str] | None, check_cancelled: Callable[[], None],
) -> dict[str, Any]:
    compiled = context.compiled
    manifest = context.manifest
    preset = context.preset
    preset_path = context.preset_path
    models = context.models
    solver = context.solver
    events_path = context.events_path
    contrast_path = context.contrast_path
    started = datetime.now(timezone.utc)
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    successful_pairs: set[str] = set()
    successful_records: set[str] = set()
    eligible_pairs: set[str] = set()
    requested_estimands: set[tuple[str, str, str]] = set()
    resolved_mapping_path: Path | None = None

    for run in selected:
        check_cancelled()
        base = {
            "analysis_version": preset["analysis_version"],
            "subject_id": run.subject_id,
            "session_id": run.session_id,
            "linked_record_id": run.linked_record_id,
            "fnirs_record_id": run.fnirs_record_id,
            "record_pair_id": run.record_pair_id,
        }
        try:
            signal_path = _resolve(run.signal_uri, data_root)
        except FileNotFoundError:
            rows["runs"].append(
                {
                    **base,
                    "fnirs_signal_uri": run.signal_uri,
                    "analysis_included": run.analysis_included,
                    "discovery_status": "missing",
                    "discovery_reason_code": "SIGNAL_FILE_MISSING",
                }
            )
            rows["exclusions"].append(
                {
                    **base,
                    "stage": "discovery",
                    "scope_type": "record",
                    "scope_id": run.fnirs_record_id,
                    "status": "fail",
                    "reason_code": "SIGNAL_FILE_MISSING",
                    "message": "Frozen signal binding was not found",
                }
            )
            continue
        rows["runs"].append(
            {
                **base,
                "fnirs_signal_uri": run.signal_uri,
                "artifact_mask_uri": run.artifact_mask_uri,
                "artifact_mask_sha256": run.artifact_mask_sha256,
                "input_sha256": run.input_sha256,
                "actual_channel_count": run.declared_channel_count,
                "expected_channel_count": preset.get("expected_channel_count"),
                "sync_grade": run.sync_grade,
                "event_primary_eligible": run.event_primary_eligible,
                "lag_primary_eligible": run.lag_primary_eligible,
                "observed_coverage": run.observed_coverage,
                "analysis_included": run.analysis_included,
                "frozen_exclusion_reason": run.frozen_exclusion_reason,
                "discovery_status": "available",
                "discovery_reason_code": "",
            }
        )
        if not run.analysis_included or not run.event_primary_eligible:
            rows["exclusions"].append(
                {
                    **base,
                    "stage": "frozen_manifest",
                    "scope_type": "record",
                    "scope_id": run.fnirs_record_id,
                    "status": "excluded",
                    "reason_code": run.frozen_exclusion_reason or "EVENT_PRIMARY_INELIGIBLE",
                    "message": "Record is excluded by the frozen analysis population",
                }
            )
            continue
        eligible_pairs.add(run.record_pair_id)
        parser_added = False
        try:
            recording, parser_qc = parse_vendor_processed_hb(signal_path, uri=run.signal_uri)
            if run.input_sha256 and run.input_sha256 != recording.provenance.sha256:
                raise ValueError("INPUT_SHA256_MISMATCH")
            actual_channel_count = int(recording.provenance.channel_count)
            rows["runs"][-1]["actual_channel_count"] = actual_channel_count
            expected_channel_count = preset.get("expected_channel_count")
            if expected_channel_count is None:
                raise ValueError("EXPECTED_CHANNEL_COUNT_NOT_CONFIGURED")
            if actual_channel_count != int(expected_channel_count):
                rows["exclusions"].append(
                    {
                        **base,
                        "stage": "channel_mapping",
                        "scope_type": "record",
                        "scope_id": run.fnirs_record_id,
                        "actual_channel_count": actual_channel_count,
                        "expected_channel_count": int(expected_channel_count),
                        "probe_role": "subject_re",
                        "status": "fail",
                        "reason_code": "CHANNEL_COUNT_MISMATCH",
                        "message": "Observed channel count does not match the project preset",
                        "observed_value": actual_channel_count,
                        "threshold": int(expected_channel_count),
                        "policy_id": "processed_hb_channel_gate_v1",
                        "source_artifact": run.signal_uri,
                    }
                )
                continue
            qc_gates = preset["qc_gates"]
            hbt_exceedance_fraction = None
            hbt_status = recording.provenance.hbt_check_status
            if recording.hbt_validation is not None:
                hbt_error = np.abs(recording.hbt_validation - (recording.hbo + recording.hbr))
                hbt_exceedance_fraction = float(np.mean(hbt_error > qc_gates["hbt_absolute_tolerance"]))
                hbt_status = "pass" if hbt_exceedance_fraction <= qc_gates["hbt_exceedance_fraction_max"] else "fail"
            event_set = ingest_frozen_events(
                events_path,
                run.fnirs_record_id,
                coverage=(float(recording.native_timestamps_s[0]), float(recording.native_timestamps_s[-1])),
                coverage_tolerance_s=qc_gates["event_coverage_tolerance_s"],
            )
            time_config = preset["time_regularization"]
            regularized = regularize_processed_hb_time(
                recording,
                max_duplicate_fraction=time_config["max_duplicate_fraction"],
                max_jitter_abs_s=time_config["max_jitter_abs_s"],
                max_jitter_relative=time_config["max_jitter_relative"],
                interpolation_method=time_config["interpolation_method"],
                max_interpolation_deviation_s=time_config["max_interpolation_deviation_s"],
            )
            # P0 frozen-window QC/feature branch.  Keep this separate from the
            # first-level GLM rows so failures remain auditable and do not
            # alter model eligibility.
            window_set = None
            try:
                if run.window_set_uri:
                    content, _ = read_record_window_config(
                        run.window_set_uri, run.window_set_sha256, compiled, data_root
                    )
                    window_set = ingest_frozen_window_set(content)
                elif preset.get("windows"):
                    window_set = ingest_frozen_window_set(
                        {
                            "window_set_version": preset.get("window_set_version", ""),
                            "closure": preset.get("window_closure", "left"),
                            "windows": preset["windows"],
                        }
                    )
            except Exception as exc:
                rows["exclusions"].append(
                    {
                        **base,
                        "stage": "window_qc",
                        "scope_type": "record",
                        "scope_id": run.fnirs_record_id,
                        "status": "fail",
                        "reason_code": "WINDOW_SET_INVALID",
                        "message": str(exc),
                        "source_artifact": run.window_set_uri,
                    }
                )
                window_set = None
            try:
                if window_set is not None:
                    # Channel annotation is a required analysis input; a missing
                    # or invalid mapping closes this record before feature output.
                    mapping_path = preset.get("channel_annotation_path") or preset.get("channel_mapping_path")
                    if not mapping_path:
                        raise ValueError("CHANNEL_MAPPING_NOT_CONFIGURED")
                    try:
                        resolved_mapping_path = _resolve_manifest_artifact(str(mapping_path), compiled, data_root)
                        channel_annotations = join_channel_annotation_table(
                            resolved_mapping_path,
                            recording.channels,
                            expected_channel_count=int(expected_channel_count),
                            allowed_probe_roles=preset.get("allowed_probe_roles", ()),
                            mapping_version=str(preset.get("channel_mapping_version", "")),
                        )
                    except Exception as exc:
                        message = str(exc)
                        reason_code = (
                            "PROBE_ROLE_NOT_ALLOWED"
                            if "probe role not allowed" in message
                            else "CHANNEL_MAPPING_INVALID"
                            if any(token in message for token in ("duplicate", "one-to-one", "expected"))
                            else "CHANNEL_MAPPING_MISSING"
                        )
                        rows["exclusions"].append(
                            {
                                **base,
                                "stage": "channel_mapping",
                                "scope_type": "record",
                                "scope_id": run.fnirs_record_id,
                                "actual_channel_count": actual_channel_count,
                                "expected_channel_count": int(expected_channel_count),
                                "probe_role": ";".join(map(str, preset.get("allowed_probe_roles", ()))),
                                "status": "fail",
                                "reason_code": reason_code,
                                "message": message,
                                "policy_id": "processed_hb_channel_gate_v1",
                                "source_artifact": str(mapping_path),
                            }
                        )
                        raise _SkipWindowBranch from None
                    if not run.artifact_mask_uri:
                        rows["exclusions"].append(
                            {
                                **base,
                                "stage": "window_qc",
                                "scope_type": "record",
                                "scope_id": run.fnirs_record_id,
                                "status": "fail",
                                "reason_code": "ARTIFACT_MASK_MISSING",
                                "message": "A frozen artifact-mask sidecar is required for final window QC",
                                "policy_id": "processed_hb_window_qc_v1",
                            }
                        )
                        raise _SkipWindowBranch from None
                    try:
                        artifact_path = _resolve_manifest_artifact(run.artifact_mask_uri, compiled, data_root)
                        artifact_mask = read_processed_hb_artifact_mask(
                            artifact_path,
                            regularized.timestamps_s.tolist(),
                            [channel.channel for channel in recording.channels],
                            max_time_deviation_s=float(
                                preset.get("window_qc", {}).get("artifact_mask_max_time_deviation_s", 0.0)
                            ),
                            policy_id=str(
                                preset.get("window_qc", {}).get("artifact_policy_id", "processed_hb_window_qc_v1")
                            ),
                            policy_version=str(preset.get("window_qc", {}).get("artifact_policy_version", "1")),
                        )
                        if run.artifact_mask_sha256 and run.artifact_mask_sha256 != artifact_mask.sha256:
                            raise ValueError("ARTIFACT_MASK_SHA256_MISMATCH")
                    except Exception as exc:
                        rows["exclusions"].append(
                            {
                                **base,
                                "stage": "window_qc",
                                "scope_type": "record",
                                "scope_id": run.fnirs_record_id,
                                "status": "fail",
                                "reason_code": str(exc).split(":", 1)[0],
                                "message": str(exc),
                                "policy_id": "processed_hb_window_qc_v1",
                                "source_artifact": run.artifact_mask_uri,
                            }
                        )
                        raise _SkipWindowBranch from None
                    # Regularized recordings expose channels x samples; the QC
                    # helper normalizes orientation and emits one row per channel/window.
                    window_qc = evaluate_processed_hb_window_qc(
                        regularized,
                        window_set,
                        channel_annotations,
                        artifact_mask.mask,
                        min_valid_sample_fraction=float(preset.get("window_qc", {}).get("min_sample_fraction", 0.8)),
                        max_artifact_duration_s=float(
                            preset.get("window_qc", {}).get("max_continuous_artifact_s", 10.0)
                        ),
                        qc_policy_id=artifact_mask.policy_id,
                        qc_policy_version=artifact_mask.policy_version,
                        input_sha256=recording.provenance.sha256,
                        artifact_mask_sha256=artifact_mask.sha256,
                    )
                    window_identity = {
                        "subject_id": run.subject_id,
                        "session_id": run.session_id,
                        "record_pair_id": run.record_pair_id,
                    }
                    identified_window_qc = [{**window_identity, **row} for row in window_qc]
                    window_availability = aggregate_window_modality_availability(
                        identified_window_qc,
                        min_valid_channel_fraction=float(
                            preset.get("window_qc", {}).get("min_valid_channel_fraction", 0.5)
                        ),
                    )
                    window_features = extract_processed_hb_channel_window_features(
                        regularized,
                        window_qc,
                        window_set,
                        channel_annotations=channel_annotations,
                        artifact_mask=artifact_mask.mask,
                        feature_names=preset.get("channel_window_features", {}).get("names"),
                        sd_ddof=int(preset.get("channel_window_features", {}).get("sd_ddof", 1)),
                        input_sha256=recording.provenance.sha256,
                        artifact_mask_sha256=artifact_mask.sha256,
                    )
                    rows["window_qc"].extend([{**base, **r} for r in identified_window_qc])
                    rows["window_features"].extend([{**base, **r} for r in window_features])
                    rows["window_availability"].extend([{**base, **r} for r in window_availability])
                    rows["channel_annotations"].extend(dict(row) for row in channel_annotations)
            except _SkipWindowBranch:
                pass
            except (ValueError, OSError) as exc:
                rows["exclusions"].append({
                    **base,
                    "stage": "window_qc",
                    "scope_type": "record",
                    "scope_id": run.fnirs_record_id,
                    "status": "fail",
                    "reason_code": "WINDOW_BRANCH_FAILED",
                    "message": str(exc),
                })
            bundles = compile_record_designs(
                regularized.timestamps_s,
                list(event_set.events),
                tuple(models),
                preset,
                lambda exclusion: rows["exclusions"].append(
                    {**base, **exclusion, "source_artifact": manifest.events_uri}
                ),
            )
            definitions = _contrast_definitions(contrast_path, bundles)
            requested_estimands.update(
                (bundle.model_id, definition["contrast_id"], chromophore)
                for bundle in bundles
                for definition in definitions[bundle.model_id]
                for chromophore in ("hbo", "hbr")
            )
            contrast_input_sha256 = (
                sha256_file(contrast_path) if contrast_path is not None else ""
            )
            bundles = [
                bind_design_contrasts(
                    bundle,
                    definitions[bundle.model_id],
                    contrast_input_sha256=contrast_input_sha256,
                )
                for bundle in bundles
            ]
            timestamp_uri, timestamp_sha = write_native_timestamps(
                derivatives, run.fnirs_record_id, recording.native_timestamps_s
            )
            provenance = object_dict(recording.provenance)
            provenance.update(
                {
                    "fnirs_record_id": run.fnirs_record_id,
                    "local_path": str(signal_path),
                    "regularized": True,
                    "target_sfreq_hz": regularized.target_sfreq_hz,
                    "interpolation_method": regularized.interpolation_method,
                    "max_time_deviation_s": regularized.max_time_deviation_s,
                    "native_timestamps_uri": timestamp_uri,
                    "native_timestamps_sha256": timestamp_sha,
                    "hbt_check_status": hbt_status,
                    "hbt_tolerance_exceedance_fraction": hbt_exceedance_fraction,
                }
            )
            rows["provenance"].append(provenance)
            parser_added = True
            hbt_failed = hbt_status == "fail"
            if hbt_status == "fail":
                rows["exclusions"].append(
                    {
                        **base,
                        "stage": "signal",
                        "scope_type": "record",
                        "scope_id": run.fnirs_record_id,
                        "status": "fail",
                        "reason_code": "HBT_TOLERANCE_EXCEEDED",
                        "message": "HbT differed from HbO + HbR beyond the frozen tolerance",
                        "observed_value": hbt_exceedance_fraction,
                        "threshold": qc_gates["hbt_exceedance_fraction_max"],
                        "policy_id": "processed_hb_qc_gates_v1",
                        "source_artifact": run.signal_uri,
                    }
                )
            for warning in parser_qc.warnings:
                rows["exclusions"].append(
                    {
                        **base,
                        "stage": "parser",
                        "scope_type": "record",
                        "scope_id": run.fnirs_record_id,
                        "status": "warn",
                        "reason_code": warning,
                        "message": "Header warning retained after downstream record-level gates",
                        "observed_value": (
                            abs(
                                (recording.provenance.declared_points or recording.provenance.actual_points)
                                - recording.provenance.actual_points
                            )
                            if warning == "HEADER_POINT_COUNT_MISMATCH"
                            else "present"
                        ),
                        "threshold": 0 if warning == "HEADER_POINT_COUNT_MISMATCH" else "policy_review",
                        "policy_id": "processed_hb_parser_v1",
                        "source_artifact": run.signal_uri,
                    }
                )
            for channel in recording.channels:
                for chromophore in ("hbo", "hbr"):
                    rows["channel_map"].append(
                        {
                            "fnirs_record_id": run.fnirs_record_id,
                            "channel": channel.channel,
                            "vendor_channel_number": channel.vendor_channel_number,
                            "chromophore": chromophore,
                            "original_column_name": channel.original_column_name,
                            "model_included": channel.model_included,
                        }
                    )
            for event, audit in zip(event_set.events, event_set.audit, strict=True):
                rows["events"].append(
                    {
                        **base,
                        "source_row": event.source_row,
                        "window_id": event.window_id,
                        "event_number": event.event_number,
                        "trial_type": event.trial_type,
                        "onset": event.onset,
                        "duration": event.duration,
                        "event_time_layer": event.event_time_layer,
                        "event_source": event.event_source,
                        "sync_uncertainty_s": event.sync_uncertainty_s,
                        "event_eligible_input": event.event_eligible,
                        "duplicate_of_window": event.duplicate_of_window,
                        "design_included": event.event_eligible and not event.duplicate_of_window,
                        "audit_status": audit["status"],
                        "reason_code": audit["reason_code"],
                        "task_mark_consistency": _task_mark_observation(recording, event.onset),
                    }
                )
            if hbt_failed:
                continue
            record_pair_success = len(bundles) == len(models)
            for bundle in bundles:
                check_cancelled()
                matrix_uri = write_design_matrix(derivatives, run.fnirs_record_id, bundle)
                rows["designs"].append(
                    {
                        "fnirs_record_id": run.fnirs_record_id,
                        "model_id": bundle.model_id,
                        "model_role": bundle.model_role,
                        "matrix_uri": matrix_uri,
                        "design_hash": bundle.design_hash,
                        "n_samples": bundle.matrix.shape[0],
                        "n_columns": bundle.matrix.shape[1],
                        "rank": bundle.rank,
                        "condition_number": bundle.condition_number,
                        "residual_df": bundle.residual_df,
                        "regressor_names_json": list(bundle.regressor_names),
                        "nonestimable_columns_json": list(bundle.nonestimable_columns),
                        "event_input_sha256": manifest.frozen_input_sha256.get("events", ""),
                        "contrast_input_sha256": contrast_input_sha256,
                        "design_status": "pass",
                        "reason_code": "",
                    }
                )
                for channel_index, channel in enumerate(recording.channels):
                    check_cancelled()
                    series_row_indices: dict[str, dict[str, list[int]]] = {
                        chromophore: {name: [] for name in ("estimates", "covariance", "contrasts", "residual_qc")}
                        for chromophore in ("hbo", "hbr")
                    }
                    series_pass: dict[str, bool] = {}
                    for chromophore, data in (("hbo", regularized.hbo), ("hbr", regularized.hbr)):
                        y = data[channel_index]
                        try:
                            fit_result = fit_first_level(
                                y,
                                bundle.matrix,
                                solver_requested=solver["requested"],
                                fallback_policy=solver["fallback_policy"],
                                solver_config=SolverConfig(**preset["solver_config"], **preset["covariance_config"]),
                            )
                            if fit_result["calculation_status"] != "success":
                                raise ValueError(str(fit_result["reason_code"]))
                        except Exception as exc:
                            reason = str(exc).split(":", 1)[0]
                            stage = "covariance" if reason.startswith("COVARIANCE_") else "solver"
                            series_pass[chromophore] = False
                            record_pair_success = False
                            rows["exclusions"].append(
                                {
                                    **base,
                                    "model_id": bundle.model_id,
                                    "channel": channel.channel,
                                    "chromophore": chromophore,
                                    "stage": stage,
                                    "scope_type": "chromophore",
                                    "scope_id": f"{bundle.model_id}/{channel.channel}/{chromophore}",
                                    "status": "fail",
                                    "reason_code": reason,
                                    "message": str(exc),
                                    "policy_id": "processed_hb_solver_v2",
                                    "source_artifact": run.signal_uri,
                                }
                            )
                            continue
                        ols_beta = least_squares(bundle.matrix, y)
                        ols_fitted = np.einsum("ij,j->i", bundle.matrix, ols_beta, optimize=True)
                        residual_before = lag_one_correlation(y - ols_fitted)
                        residual_after = lag_one_correlation(np.asarray(fit_result["whitened_residuals"]))
                        whitening_improvement = (
                            abs(residual_before) - abs(residual_after)
                            if residual_before is not None and residual_after is not None
                            else None
                        )
                        weights = np.asarray(fit_result["weights"])
                        low_weight_fraction = float(np.mean(weights < 0.5))
                        qc_reasons = []
                        if (
                            solver["requested"].startswith("ar1")
                            and whitening_improvement is not None
                            and whitening_improvement < qc_gates["whitening_improvement_min"]
                        ):
                            qc_reasons.append("WHITENING_IMPROVEMENT_INSUFFICIENT")
                        if low_weight_fraction > qc_gates["low_weight_fraction_max"]:
                            qc_reasons.append("LOW_WEIGHT_FRACTION_EXCEEDED")
                        series_pass[chromophore] = not qc_reasons
                        if qc_reasons:
                            record_pair_success = False
                            for reason in qc_reasons:
                                qc_observed: float | None = (
                                    whitening_improvement
                                    if reason == "WHITENING_IMPROVEMENT_INSUFFICIENT"
                                    else low_weight_fraction
                                )
                                threshold = (
                                    qc_gates["whitening_improvement_min"]
                                    if reason == "WHITENING_IMPROVEMENT_INSUFFICIENT"
                                    else qc_gates["low_weight_fraction_max"]
                                )
                                rows["exclusions"].append(
                                    {
                                        **base,
                                        "model_id": bundle.model_id,
                                        "channel": channel.channel,
                                        "chromophore": chromophore,
                                        "stage": "solver_qc",
                                        "scope_type": "chromophore",
                                        "scope_id": f"{bundle.model_id}/{channel.channel}/{chromophore}",
                                        "status": "fail",
                                        "reason_code": reason,
                                        "message": "Frozen solver QC threshold was not met",
                                        "observed_value": qc_observed,
                                        "threshold": threshold,
                                        "policy_id": "processed_hb_qc_gates_v1",
                                        "source_artifact": "residual_qc.csv",
                                    }
                                )
                        common = {
                            **base,
                            "model_id": bundle.model_id,
                            "channel": channel.channel,
                            "chromophore": chromophore,
                            "design_hash": bundle.design_hash,
                            "solver_requested": fit_result["solver_requested"],
                            "solver_effective": fit_result["solver_effective"],
                            "covariance_method": fit_result["covariance_method"],
                            "absolute_unit_verified": False,
                            "calculation_status": "success",
                            "reason_code": "",
                            "qc_status": "pass" if series_pass[chromophore] else "fail",
                        }
                        for index, name in enumerate(bundle.regressor_names):
                            series_row_indices[chromophore]["estimates"].append(len(rows["estimates"]))
                            rows["estimates"].append(
                                {
                                    **common,
                                    "regressor": name,
                                    "beta": np.asarray(fit_result["beta"])[index],
                                    "standard_error": np.asarray(fit_result["standard_error"])[index],
                                    "statistic": np.asarray(fit_result["statistic"])[index],
                                    "statistic_type": "t",
                                    "df": fit_result["df"],
                                    "p_value": np.asarray(fit_result["p_value"])[index],
                                    "input_sha256": recording.provenance.sha256,
                                }
                            )
                            for j, name_j in enumerate(bundle.regressor_names):
                                series_row_indices[chromophore]["covariance"].append(len(rows["covariance"]))
                                rows["covariance"].append(
                                    {
                                        **common,
                                        "regressor_i": name,
                                        "regressor_j": name_j,
                                        "covariance": np.asarray(fit_result["covariance"])[index, j],
                                    }
                                )
                        for definition in definitions[bundle.model_id]:
                            try:
                                result = estimate_contrast(
                                    fit_result,
                                    np.asarray(definition["weights"]),
                                    contrast_id=definition["contrast_id"],
                                )
                            except Exception as exc:
                                reason = str(exc).split(":", 1)[0]
                                series_pass[chromophore] = False
                                record_pair_success = False
                                rows["contrasts"].append(
                                    {
                                        **common,
                                        "contrast_id": definition["contrast_id"],
                                        "contrast_dimension": len(definition["component_names"]),
                                        "component_names_json": definition["component_names"],
                                        "weights_json": np.asarray(definition["weights"]).tolist(),
                                        "calculation_status": "failed",
                                        "reason_code": reason,
                                        "qc_status": "fail",
                                    }
                                )
                                rows["exclusions"].append(
                                    {
                                        **base,
                                        "model_id": bundle.model_id,
                                        "channel": channel.channel,
                                        "chromophore": chromophore,
                                        "stage": "contrast",
                                        "scope_type": "contrast",
                                        "scope_id": definition["contrast_id"],
                                        "status": "fail",
                                        "reason_code": reason,
                                        "message": str(exc),
                                        "policy_id": "processed_hb_contrast_v1",
                                        "source_artifact": "contrast_matrix.csv",
                                    }
                                )
                                continue
                            series_row_indices[chromophore]["contrasts"].append(len(rows["contrasts"]))
                            rows["contrasts"].append(
                                {
                                    **common,
                                    "contrast_id": result["contrast_id"],
                                    "contrast_dimension": result["contrast_dimension"],
                                    "estimate": result["estimate"],
                                    "estimate_json": result.get("estimate_vector"),
                                    "component_names_json": definition["component_names"],
                                    "standard_error": result["standard_error"],
                                    "statistic": result["statistic"],
                                    "statistic_type": result["statistic_type"],
                                    "df_numerator": result["df_numerator"],
                                    "df_denominator": result["df_denominator"],
                                    "p_value": result["p_value"],
                                    "covariance_json": result["covariance_matrix"],
                                    "weights_json": result["weights"],
                                }
                            )
                        series_row_indices[chromophore]["residual_qc"].append(len(rows["residual_qc"]))
                        rows["residual_qc"].append(
                            {
                                "fnirs_record_id": run.fnirs_record_id,
                                "model_id": bundle.model_id,
                                "channel": channel.channel,
                                "chromophore": chromophore,
                                "n_samples": len(y),
                                "n_effective": len(y),
                                "nonfinite_count": 0,
                                "outlier_fraction": float(np.mean(np.abs(y - np.median(y)) > 3 * np.std(y))),
                                "residual_lag1_before": residual_before,
                                "residual_lag1_after": residual_after,
                                "whitening_improvement": whitening_improvement,
                                "ar1_rho": fit_result["ar1_rho"],
                                "ar_iterations": fit_result["ar_iterations"],
                                "ar_converged": fit_result["ar_converged"],
                                "irls_iterations": fit_result["irls_iterations"],
                                "irls_converged": fit_result["irls_converged"],
                                "weight_min": float(weights.min()),
                                "weight_median": float(np.median(weights)),
                                "weight_max": float(weights.max()),
                                "low_weight_fraction": low_weight_fraction,
                                "solver_requested": fit_result["solver_requested"],
                                "solver_effective": fit_result["solver_effective"],
                                "covariance_status": "pass",
                                "qc_status": "pass" if series_pass[chromophore] else "fail",
                                "reason_code": ";".join(qc_reasons),
                            }
                        )
                    if series_pass.get("hbo") is not True or series_pass.get("hbr") is not True:
                        record_pair_success = False
                        for chromophore in ("hbo", "hbr"):
                            if chromophore not in series_pass:
                                continue
                            for table, indices in series_row_indices[chromophore].items():
                                for row_index in indices:
                                    rows[table][row_index]["qc_status"] = "fail"
                                    if not rows[table][row_index].get("reason_code"):
                                        rows[table][row_index]["reason_code"] = "HBO_HBR_PAIRING_FAILURE"
                        rows["exclusions"].append(
                            {
                                **base,
                                "model_id": bundle.model_id,
                                "channel": channel.channel,
                                "stage": "pairing",
                                "scope_type": "channel",
                                "scope_id": f"{bundle.model_id}/{channel.channel}",
                                "status": "fail",
                                "reason_code": "HBO_HBR_PAIRING_FAILURE",
                                "message": "HbO and HbR did not both pass calculation and QC",
                                "policy_id": "processed_hb_pairing_v1",
                                "source_artifact": "first_level_glm_estimates.csv",
                            }
                        )
            if record_pair_success:
                successful_pairs.add(run.record_pair_id)
                successful_records.add(run.fnirs_record_id)
        except ExecutionCancelledError:
            raise
        except Exception as exc:
            if not parser_added:
                try:
                    payload = signal_path.read_bytes()
                    rows["provenance"].append(
                        {
                            "fnirs_record_id": run.fnirs_record_id,
                            "input_uri": run.signal_uri,
                            "local_path": str(signal_path),
                            "sha256": hashlib.sha256(payload).hexdigest(),
                            "size_bytes": len(payload),
                            "parser_name": "vendor_processed_hb",
                            "absolute_unit_verified": False,
                            "warning_codes": [],
                            "parser_status": "fail",
                        }
                    )
                except OSError:
                    pass
            reason = str(exc).split(":", 1)[0]
            rows["exclusions"].append(
                {
                    **base,
                    "stage": _failure_stage(reason, parser_completed=parser_added),
                    "scope_type": "record",
                    "scope_id": run.fnirs_record_id,
                    "status": "fail",
                    "reason_code": reason,
                    "message": str(exc),
                    "policy_id": "processed_hb_failure_state_v1",
                    "source_artifact": run.signal_uri,
                }
            )

    check_cancelled()
    return publish_run(
        PublishContext(
            compiled=compiled,
            derivatives=derivatives,
            manifest=manifest,
            preset=preset,
            preset_path=preset_path,
            models=models,
            solver=solver,
            rows=rows,
            requested_estimands=requested_estimands,
            eligible_pairs=eligible_pairs,
            successful_pairs=successful_pairs,
            successful_records=successful_records,
            started=started,
            resolved_mapping_path=resolved_mapping_path,
            fnirs_record_ids=fnirs_record_ids,
            record_pair_ids=record_pair_ids,
        )
    )
