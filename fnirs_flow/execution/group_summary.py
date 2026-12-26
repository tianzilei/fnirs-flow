"""Aggregate channel and ROI outputs across eligible runs."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from fnirs_flow.data.participant_tables import (
    PARTICIPANT_FILES,
    ColumnRoleMap,
    ParticipantTable,
    join_participant_metadata,
    load_participant_table_from_artifacts,
    write_participant_table_artifacts,
)
from fnirs_flow.data.tabular import parse_finite_float
from fnirs_flow.execution.group_model import clear_group_model_outputs, write_group_model_outputs
from fnirs_flow.execution.models import RunExecutionResult


def generate_group_summary(
    run_results: list[RunExecutionResult],
    outdir: Path,
    group_config: dict[str, Any] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    *,
    participant_input: ParticipantTable | None = None,
    use_output_inputs: bool = True,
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

    participant_table = participant_input
    if use_output_inputs:
        participant_table = load_participant_table_from_artifacts(
            outdir / "compiled"
        ) or load_participant_table_from_artifacts(outdir)
    group_dir = outdir / "derivatives" / "group"
    clear_group_model_outputs(group_dir)
    for name in PARTICIPANT_FILES:
        (group_dir / name).unlink(missing_ok=True)
    for stem in ("channel_group_summary", "group_summary"):
        for suffix in (".csv", ".json"):
            (group_dir / (stem + suffix)).unlink(missing_ok=True)
    all_roi_results: list[ROIResult] = []
    excluded_subjects = {
        str(subject) for subject in ((group_config or {}).get("exclude_subjects") or [])
    }
    included_subjects: set[str] | None = None
    metadata_by_subject: dict[str, dict[str, Any]] = {}
    if participant_table is not None:
        bundle = write_participant_table_artifacts(participant_table, group_dir, persist_input=False)
        if not bundle.validation_report.is_valid:
            raise ValueError("Invalid participant table: " + ", ".join(bundle.validation_report.errors))
        join = join_participant_metadata(
            [{"subject": _subject_from_run_id(rr.run_id)} for rr in run_results],
            participant_table,
        )
        excluded_subjects.update(join["excluded_subjects"])
        included_subjects = set(join["matched_subjects"]) - set(join["excluded_subjects"])
        metadata_by_subject = {
            str(row.get(participant_table.column_role_map.id_column, "")).strip(): row for row in participant_table.rows
        }

    # Resolve eligibility once, before projecting any channel, ROI or model rows.
    for rr in run_results:
        subject = _subject_from_run_id(rr.run_id)
        if rr.status != "completed" or (included_subjects is not None and subject not in included_subjects):
            excluded_subjects.add(subject)
    eligible = [rr for rr in run_results if _subject_from_run_id(rr.run_id) not in excluded_subjects]
    for rr in eligible:
        subject = _subject_from_run_id(rr.run_id)
        if not rr.roi_results:
            continue

        for roi_dict in rr.roi_results:
            roi_name = roi_dict.get("roi_name", roi_dict.get("roi", ""))
            for key, value in roi_dict.items():
                if (key.endswith("_beta_mean") or key.endswith("_beta")) and value is not None:
                    contrast = _contrast_name(key)
                    all_roi_results.append(
                        ROIResult(
                            subject=subject,
                            source_atom_id=str(roi_dict.get("source_atom_id", "")),
                            roi=roi_name,
                            chromophore=str(roi_dict.get("chromophore", "")),
                            t_stat=roi_dict.get(f"{contrast}_t_statistic"),
                            contrast=contrast,
                            beta=parse_finite_float(value, nonfinite_message="Nonfinite group coefficient"),
                            n_channels=roi_dict.get("n_channels", 0),
                        )
                    )

    channel_path = _generate_channel_group_summary(
        eligible, outdir, sorted(excluded_subjects), participant_table.column_role_map if participant_table else None,
    )
    if not all_roi_results:
        return channel_path

    # Compute group statistics
    summaries = compute_group_statistics(all_roi_results, exclude_subjects=sorted(excluded_subjects))

    # The inputs to the computation have already been filtered.
    for summary in summaries:
        summary.excluded_subjects = sorted(excluded_subjects)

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
        measurements: dict[tuple[str, ...], list[float]] = defaultdict(list)
        for result_row in all_roi_results:
            feature_key = (result_row.subject, result_row.source_atom_id, result_row.roi,
                           result_row.chromophore, result_row.contrast)
            measurements[feature_key].append(result_row.beta)
        repeated = (group_config or {}).get("design_type") in {"mixed_effects", "repeated_measures"}
        analysis_rows = [
            {
                **metadata_by_subject.get(subject, {}),
                "participant_id": subject,
                "source_atom_id": source,
                "roi": roi,
                "chromophore": kind,
                "source_contrast": contrast,
                "beta": value,
            }
            for (subject, source, roi, kind, contrast), values in measurements.items()
            for value in (values if repeated else [mean(values)])
        ]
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


def _contrast_name(key: str) -> str:
    return key.removesuffix("_beta_mean") if key.endswith("_beta_mean") else key.removesuffix("_beta")


def _sample_sd(values: list[float]) -> float:
    # Accumulate exact sums and products before rounding the square root.
    # Squaring a representable Hb coefficient in its original units can
    # overflow or erase a small but nonzero sample variance.
    try:
        return stdev(values) if len(values) > 1 else 0.0
    except OverflowError as exc:
        raise ValueError("Channel uncertainty exceeds the representable range") from exc


def _generate_channel_group_summary(
    run_results: list[RunExecutionResult],
    outdir: Path,
    excluded: list[str],
    role_map: ColumnRoleMap | None,
) -> Path | None:
    """Export subject-level channel values and aggregate channel statistics."""
    rows: list[dict[str, Any]] = []
    for rr in run_results:
        subject = _subject_from_run_id(rr.run_id)
        for channel in rr.channel_results:
            channel_name = str(channel.get("channel", channel.get("channel_name", channel.get("channel_idx", ""))))
            for key, value in channel.items():
                if value is None or not (key.endswith("_beta_mean") or key.endswith("_beta")):
                    continue
                rows.append(
                    {
                        "subject": subject,
                        "channel": channel_name,
                        "chromophore": str(channel.get("chromophore", "")),
                        "source_atom_id": str(channel.get("source_atom_id", "")),
                        "contrast": _contrast_name(key),
                        "beta": parse_finite_float(value, nonfinite_message="Nonfinite channel coefficient"),
                    }
                )
    if not rows:
        return None

    per_subject: dict[tuple[str, str, str, str, str], list[float]] = {}
    for row in rows:
        subject_key = (str(row["source_atom_id"]), str(row["channel"]), str(row["chromophore"]),
                       str(row["contrast"]), str(row["subject"]))
        per_subject.setdefault(subject_key, []).append(float(row["beta"]))
    grouped: dict[tuple[str, str, str, str], list[float]] = {}
    for subject_key_tuple, beta_values in per_subject.items():
        source_atom_id_str, channel_str, kind_str, contrast_str, _subject_str = subject_key_tuple
        group_key = (source_atom_id_str, channel_str, kind_str, contrast_str)
        grouped.setdefault(group_key, []).append(mean(beta_values))
    summaries = [
        {
            "source_atom_id": source_atom_id,
            "channel": channel,
            "chromophore": kind,
            "contrast": contrast,
            "n_subjects": len(values),
            "mean_beta": mean(values),
            "std_beta": _sample_sd(values),
            "id_column": role_map.id_column if role_map is not None else "",
            "include_column": role_map.include_column if role_map is not None else "",
            "group_column": role_map.group_column if role_map is not None else "",
        }
        for (source_atom_id, channel, kind, contrast), values in sorted(grouped.items())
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
                "chromophore",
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
