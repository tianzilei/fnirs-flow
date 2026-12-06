"""Aggregate channel and ROI outputs across eligible runs."""

from __future__ import annotations

import csv
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.data.participant_tables import (
    join_participant_metadata,
    load_participant_table_from_artifacts,
    write_participant_table_artifacts,
)
from fnirs_flow.execution.group_model import clear_group_model_outputs, write_group_model_outputs
from fnirs_flow.execution.models import RunExecutionResult


def generate_group_summary(
    run_results: list[RunExecutionResult],
    outdir: Path,
    group_config: dict[str, Any] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> Path | None:
    """Compute group-level statistics across all completed runs.

    Collects ROI results from completed runs, converts to ROIResult models,
    and calls compute_group_statistics() + export_group_summary().

    Returns:
        Path to group_summary.csv, or None if insufficient data.
    """
    from fnirs_flow.execution.result_outputs import (
        ROIResult,
        compute_group_statistics,
        export_group_summary,
    )

    all_roi_results: list[ROIResult] = []
    excluded_subjects = {
        str(subject) for subject in ((group_config or {}).get("exclude_subjects") or [])
    }
    participant_table = load_participant_table_from_artifacts(
        outdir / "compiled"
    ) or load_participant_table_from_artifacts(outdir)
    included_subjects: set[str] | None = None
    metadata_by_subject: dict[str, dict[str, Any]] = {}
    if participant_table is not None:
        write_participant_table_artifacts(participant_table, outdir / "derivatives" / "group")
        join = join_participant_metadata(
            [{"subject": _subject_from_run_id(rr.run_id)} for rr in run_results],
            participant_table,
        )
        excluded_subjects.update(join["excluded_subjects"])
        included_subjects = set(join["matched_subjects"]) - set(join["excluded_subjects"])
        metadata_by_subject = {
            str(row.get(participant_table.column_role_map.id_column, "")): row for row in participant_table.rows
        }

    for rr in run_results:
        subject = _subject_from_run_id(rr.run_id)
        if subject in excluded_subjects:
            continue
        if included_subjects is not None and subject not in included_subjects:
            excluded_subjects.add(subject)
            continue
        if rr.status == "failed":
            excluded_subjects.add(subject)
            continue
        if rr.status == "skipped":
            excluded_subjects.add(subject)
            continue
        if not rr.roi_results:
            continue

        for roi_dict in rr.roi_results:
            roi_name = roi_dict.get("roi_name", roi_dict.get("roi", ""))
            for key, value in roi_dict.items():
                if (key.endswith("_beta_mean") or key.endswith("_beta")) and value is not None:
                    contrast = key.replace("_beta_mean", "").replace("_beta", "")
                    all_roi_results.append(
                        ROIResult(
                            subject=subject,
                            source_atom_id=str(roi_dict.get("source_atom_id", "")),
                            roi=roi_name,
                            contrast=contrast,
                            beta=float(value),
                            n_channels=roi_dict.get("n_channels", 0),
                        )
                    )

    channel_path = _generate_channel_group_summary(
        [rr for rr in run_results if _subject_from_run_id(rr.run_id) not in excluded_subjects], outdir,
    )
    if not all_roi_results or participant_table is None:
        clear_group_model_outputs(outdir / "derivatives" / "group")
    if not all_roi_results:
        return channel_path

    # Compute group statistics
    summaries = compute_group_statistics(all_roi_results, exclude_subjects=sorted(excluded_subjects))

    # Patch excluded_subjects into summaries (subjects that never produced ROI results
    # won't appear in compute_group_statistics's intersection logic)
    for s in summaries:
        existing = set(s.excluded_subjects)
        for subj in sorted(excluded_subjects):
            if subj not in existing:
                s.excluded_subjects.append(subj)

    # Write to derivatives/group/
    group_dir = outdir / "derivatives" / "group"
    group_dir.mkdir(parents=True, exist_ok=True)

    # Export group summary CSV
    csv_path = export_group_summary(summaries, group_dir)

    # Export group summary JSON
    group_json = {
        "n_subjects_included": len({r.subject for r in all_roi_results}),
        "n_subjects_excluded": len(excluded_subjects),
        "excluded_subjects": sorted(excluded_subjects),
        "n_rois": len(summaries),
        "summaries": [
            {
                "roi": s.roi,
                "source_atom_id": s.source_atom_id,
                "chromophore": s.chromophore,
                "contrast": s.contrast,
                "n_subjects": s.n_subjects,
                "mean_beta": s.mean_beta,
                "std_beta": s.std_beta,
                "p_value": s.p_value,
                "ci_lower": s.confidence_interval[0],
                "ci_upper": s.confidence_interval[1],
            }
            for s in summaries
        ],
    }
    (group_dir / "group_summary.json").write_text(
        json.dumps(group_json, indent=2),
        encoding="utf-8",
    )
    if participant_table is not None:
        analysis_rows = []
        for result_row in all_roi_results:
            metadata = metadata_by_subject.get(result_row.subject, {})
            analysis_rows.append(
                {
                    "participant_id": result_row.subject,
                    "source_atom_id": result_row.source_atom_id,
                    "roi": result_row.roi,
                    "source_contrast": result_row.contrast,
                    "beta": result_row.beta,
                    **metadata,
                }
            )
        write_group_model_outputs(
            analysis_rows,
            participant_table.column_role_map.group_column,
            group_dir,
            group_config=group_config or {},
            cancel_check=cancel_check,
        )

    return csv_path


def _subject_from_run_id(run_id: str) -> str:
    subject = run_id.split("_")[0] if "_" in run_id else run_id
    return subject if subject.startswith("sub-") else f"sub-{subject}"


def _generate_channel_group_summary(
    run_results: list[RunExecutionResult],
    outdir: Path,
) -> Path | None:
    """Export subject-level channel values and aggregate channel statistics."""
    rows: list[dict[str, Any]] = []
    participant_table = load_participant_table_from_artifacts(
        outdir / "compiled"
    ) or load_participant_table_from_artifacts(outdir)
    role_map = participant_table.column_role_map if participant_table is not None else None
    included_subjects: set[str] | None = None
    if participant_table is not None:
        join = join_participant_metadata(
            [{"subject": _subject_from_run_id(rr.run_id)} for rr in run_results],
            participant_table,
        )
        included_subjects = set(join["matched_subjects"]) - set(join["excluded_subjects"])
    excluded = sorted(
        {_subject_from_run_id(rr.run_id) for rr in run_results if rr.status in ("failed", "skipped")}
    )
    for rr in run_results:
        if rr.status != "completed":
            continue
        subject = _subject_from_run_id(rr.run_id)
        if included_subjects is not None and subject not in included_subjects:
            continue
        for channel in rr.channel_results:
            channel_name = str(channel.get("channel", channel.get("channel_name", channel.get("channel_idx", ""))))
            for key, value in channel.items():
                if not (key.endswith("_beta_mean") or key.endswith("_beta")):
                    continue
                rows.append(
                    {
                        "subject": subject,
                        "channel": channel_name,
                        "source_atom_id": str(channel.get("source_atom_id", "")),
                        "contrast": key.replace("_beta_mean", "").replace("_beta", ""),
                        "beta": float(value) if value is not None else 0.0,
                    }
                )
    if not rows:
        return None

    per_subject: dict[tuple[str, str, str, str], list[float]] = {}
    for row in rows:
        subject_key = (str(row["source_atom_id"]), str(row["channel"]), str(row["contrast"]), str(row["subject"]))
        per_subject.setdefault(subject_key, []).append(float(row["beta"]))
    grouped: dict[tuple[str, str, str], list[float]] = {}
    for subject_key_tuple, beta_values in per_subject.items():
        source_atom_id_str, channel_str, contrast_str, _subject_str = subject_key_tuple
        group_key = (source_atom_id_str, channel_str, contrast_str)
        grouped.setdefault(group_key, []).append(float(np.mean(beta_values)))
    summaries = [
        {
            "source_atom_id": source_atom_id,
            "channel": channel,
            "contrast": contrast,
            "n_subjects": len(values),
            "mean_beta": float(np.mean(values)),
            "std_beta": float(np.std(values, ddof=1)) if len(values) > 1 else 0.0,
            "id_column": role_map.id_column if role_map is not None else "",
            "include_column": role_map.include_column if role_map is not None else "",
            "group_column": role_map.group_column if role_map is not None else "",
        }
        for (source_atom_id, channel, contrast), values in sorted(grouped.items())
    ]

    group_dir = outdir / "derivatives" / "group"
    group_dir.mkdir(parents=True, exist_ok=True)
    csv_path = group_dir / "channel_group_summary.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "source_atom_id",
                "channel",
                "contrast",
                "n_subjects",
                "mean_beta",
                "std_beta",
                "id_column",
                "include_column",
                "group_column",
            ],
        )
        writer.writeheader()
        writer.writerows(summaries)
    (group_dir / "channel_group_summary.json").write_text(
        json.dumps(
            {
                "n_subjects_included": len({row["subject"] for row in rows}),
                "n_subjects_excluded": len(excluded),
                "excluded_subjects": excluded,
                "summaries": summaries,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return csv_path
