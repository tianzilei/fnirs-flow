"""Shared selection and preflight counts for processed haemoglobin runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fnirs_flow.data.processed_hb_models import DataManifest, ProcessedHbRun
from fnirs_flow.execution.processed_hb_designs import _requested_models
from fnirs_flow.execution.processed_hb_preflight import _load_manifest, _load_preset, _resolve


def select_records(
    manifest: DataManifest, fnirs_record_ids: list[str] | None, record_pair_ids: list[str] | None,
    participant_labels: list[str] | None, session_labels: list[str] | None,
) -> list[ProcessedHbRun]:
    subjects = {s.removeprefix("sub-") for s in participant_labels or []}
    sessions = {s.removeprefix("ses-") for s in session_labels or []}
    selected = [
        run for run in manifest.runs
        if (not fnirs_record_ids or run.fnirs_record_id in fnirs_record_ids)
        and (not record_pair_ids or run.record_pair_id in record_pair_ids)
        and (not subjects or run.subject_id.removeprefix("sub-") in subjects)
        and (not sessions or run.session_id.removeprefix("ses-") in sessions)
    ]
    if not selected and (subjects or sessions or fnirs_record_ids or record_pair_ids):
        raise ValueError("No processed-Hb records match the requested filters.")
    return selected


def dry_run_processed_hb(
    compiled_dir: str | Path,
    *,
    data_root: str | Path | None = None,
    fnirs_record_ids: list[str] | None = None,
    record_pair_ids: list[str] | None = None,
    participant_labels: list[str] | None = None,
    session_labels: list[str] | None = None,
) -> dict[str, Any]:
    manifest = _load_manifest(compiled_dir)
    preset, _ = _load_preset(Path(compiled_dir))
    models = _requested_models(preset)
    selected = select_records(manifest, fnirs_record_ids, record_pair_ids, participant_labels, session_labels)
    records = []
    for run in selected:
        try:
            _resolve(run.signal_uri, data_root)
            discovery_status, reason = "available", ""
        except FileNotFoundError:
            discovery_status, reason = "missing", "SIGNAL_FILE_MISSING"
        eligible = run.analysis_included and run.event_primary_eligible and discovery_status == "available"
        records.append(
            {
                "fnirs_record_id": run.fnirs_record_id,
                "record_pair_id": run.record_pair_id,
                "discovery_status": discovery_status,
                "reason_code": reason or ("FROZEN_EXCLUDED" if not run.analysis_included else ""),
                "eligible": eligible,
                "expected_models": len(models),
                "declared_channel_count": run.declared_channel_count,
                "expected_series_fits": (
                    run.declared_channel_count * 2 * len(models) if run.declared_channel_count else None
                ),
            }
        )
    eligible_count = sum(bool(record["eligible"]) for record in records)
    pairs = {record["record_pair_id"] for record in records if record["eligible"]}
    return {
        "data_branch": "vendor_processed_hb",
        "records": records,
        "counts": {
            "total": len(records),
            "eligible": eligible_count,
            "missing": sum(r["discovery_status"] == "missing" for r in records),
        },
        "estimands": {model: {"eligible_record_pairs": len(pairs)} for model in models},
    }
