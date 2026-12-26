"""Execution result models, statistics, and file writers.

This module belongs to the execution layer because the values it handles are
execution-domain results.  Export/package code may consume these outputs, but
the execution service must not depend on the higher-level exporters package.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class ChannelResult(BaseModel):
    """Result for a single channel."""

    subject: str
    session: str = ""
    run: str = ""
    channel: str
    chromophore: str = ""  # hbo, hbr
    condition: str = ""
    contrast: str = ""
    beta: float = 0.0
    t_stat: float | None = None
    p_value: float = 1.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class ROIResult(BaseModel):
    """Result for a single ROI."""

    subject: str
    source_atom_id: str = ""
    session: str = ""
    run: str = ""
    roi: str
    chromophore: str = ""
    condition: str = ""
    contrast: str = ""
    beta: float = 0.0
    t_stat: float | None = None
    p_value: float = 1.0
    n_channels: int = 0
    channels: list[str] = Field(default_factory=list)
    aggregation: str = "mean"
    metadata: dict[str, Any] = Field(default_factory=dict)


class GroupSummary(BaseModel):
    """Group-level summary."""

    roi: str
    source_atom_id: str = ""
    chromophore: str = ""
    contrast: str = ""
    n_subjects: int = 0
    mean_beta: float = 0.0
    std_beta: float = 0.0
    mean_t_stat: float | None = None
    p_value: float = 1.0
    confidence_interval: tuple[float, float] = (0.0, 0.0)
    excluded_subjects: list[str] = Field(default_factory=list)


def export_channel_results(
    results: list[ChannelResult],
    outdir: Path,
) -> Path:
    """Export channel-level results to CSV.

    Args:
        results: List of ChannelResult
        outdir: Output directory

    Returns:
        Path to exported CSV
    """
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / "channel_results.csv"

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "subject",
                "session",
                "run",
                "channel",
                "chromophore",
                "condition",
                "contrast",
                "beta",
                "t_stat",
                "p_value",
            ]
        )

        for r in results:
            writer.writerow(
                [
                    r.subject,
                    r.session,
                    r.run,
                    r.channel,
                    r.chromophore,
                    r.condition,
                    r.contrast,
                    r.beta,
                    r.t_stat,
                    r.p_value,
                ]
            )

    return path


def export_roi_results(
    results: list[ROIResult],
    outdir: Path,
) -> Path:
    """Export ROI-level results to CSV.

    Args:
        results: List of ROIResult
        outdir: Output directory

    Returns:
        Path to exported CSV
    """
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / "roi_results.csv"

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "subject",
                "session",
                "run",
                "roi",
                "source_atom_id",
                "chromophore",
                "condition",
                "contrast",
                "beta",
                "t_stat",
                "p_value",
                "n_channels",
                "aggregation",
            ]
        )

        for r in results:
            writer.writerow(
                [
                    r.subject,
                    r.session,
                    r.run,
                    r.roi,
                    r.source_atom_id,
                    r.chromophore,
                    r.condition,
                    r.contrast,
                    r.beta,
                    r.t_stat,
                    r.p_value,
                    r.n_channels,
                    r.aggregation,
                ]
            )

    return path


def export_group_summary(
    summaries: list[GroupSummary],
    outdir: Path,
) -> Path:
    """Export group-level summary to CSV.

    Args:
        summaries: List of GroupSummary
        outdir: Output directory

    Returns:
        Path to exported CSV
    """
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / "group_summary.csv"

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "roi",
                "source_atom_id",
                "chromophore",
                "contrast",
                "n_subjects",
                "mean_beta",
                "std_beta",
                "mean_t_stat",
                "p_value",
                "ci_lower",
                "ci_upper",
                "excluded_subjects",
            ]
        )

        for s in summaries:
            writer.writerow(
                [
                    s.roi,
                    s.source_atom_id,
                    s.chromophore,
                    s.contrast,
                    s.n_subjects,
                    s.mean_beta,
                    s.std_beta,
                    s.mean_t_stat,
                    s.p_value,
                    s.confidence_interval[0],
                    s.confidence_interval[1],
                    ";".join(s.excluded_subjects),
                ]
            )

    return path


def compute_group_statistics(
    roi_results: list[ROIResult],
    exclude_subjects: list[str] | None = None,
) -> list[GroupSummary]:
    """Compute group-level statistics from ROI results.

    Args:
        roi_results: List of ROIResult
        exclude_subjects: Subjects to exclude

    Returns:
        List of GroupSummary
    """
    import numpy as np
    from scipy import stats

    from fnirs_flow.analysis.numerics import finite_mean

    exclude = set(exclude_subjects or [])

    # Group by producing branch + ROI + chromophore + contrast.
    groups: dict[tuple[str, str, str, str], list[ROIResult]] = {}
    for r in roi_results:
        if r.subject in exclude:
            continue
        if not np.isfinite(r.beta) or (r.t_stat is not None and not np.isfinite(r.t_stat)):
            raise ValueError("Group summary requires finite subject coefficients and t statistics.")
        key = (r.source_atom_id, r.roi, r.chromophore, r.contrast)
        if key not in groups:
            groups[key] = []
        groups[key].append(r)

    summaries = []
    for (source_atom_id, roi, chromophore, contrast), results in groups.items():
        # Runs are repeated measurements, not independent subjects. Average
        # within subject before group inference so run count cannot inflate n.
        subject_results: dict[str, list[ROIResult]] = {}
        for result in results:
            subject_results.setdefault(result.subject, []).append(result)
        betas = np.array([
            finite_mean(np.asarray([item.beta for item in items])) for items in subject_results.values()
        ])
        t_stats = [
            finite_mean(np.asarray([item.t_stat for item in items], dtype=float))
            for items in subject_results.values() if all(item.t_stat is not None for item in items)
        ]
        n = len(betas)
        mean_beta = finite_mean(betas)
        mean_t = finite_mean(np.asarray(t_stats)) if len(t_stats) == n else None
        if min(betas) != max(betas):
            # Compute spread around a nearby origin, in binary-scaled units.
            power = int(np.frexp(np.max(np.abs(betas)))[1])
            scaled = np.ldexp(betas, -power)
            scaled_std = float(np.std(scaled - scaled[0], ddof=1))
            with np.errstate(over="ignore", under="ignore"):
                std_beta = float(np.ldexp(scaled_std, power))
                margin = float(np.ldexp(stats.t.ppf(0.975, n - 1) * scaled_std / np.sqrt(n), power))
            ci_lower = mean_beta - margin
            ci_upper = mean_beta + margin
            if std_beta == 0 or not np.isfinite([std_beta, ci_lower, ci_upper]).all():
                raise ValueError("Group uncertainty exceeds the representable range")
            statistic = finite_mean(scaled) / scaled_std * np.sqrt(n)
            p_value = float(2 * stats.t.sf(abs(statistic), n - 1))
        else:
            # A single participant or identical subject means give no estimable test.
            std_beta = 0.0
            p_value = 1.0
            ci_lower = mean_beta
            ci_upper = mean_beta

        # Find excluded subjects for this group
        all_subjects = {r.subject for r in roi_results if r.roi == roi}
        excluded = list(exclude & all_subjects)

        summaries.append(
            GroupSummary(
                roi=roi,
                source_atom_id=source_atom_id,
                chromophore=chromophore,
                contrast=contrast,
                n_subjects=n,
                mean_beta=mean_beta,
                std_beta=std_beta,
                mean_t_stat=mean_t,
                p_value=p_value,
                confidence_interval=(ci_lower, ci_upper),
                excluded_subjects=excluded,
            )
        )

    return summaries
