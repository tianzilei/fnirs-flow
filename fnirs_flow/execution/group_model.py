"""Fit group GLMs and publish contrasts and multiple-comparison results."""

from __future__ import annotations

import csv
import json
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fnirs_flow.data.group_analysis import (
    build_group_design_matrix,
    default_group_contrasts,
    fit_group_glm,
    validate_permutation_settings,
)


def clear_group_model_outputs(group_dir: Path) -> None:
    for name in (
        "analysis_table.csv", "group_design_validation.json", "group_design_matrix.csv", "group_design_spec.json",
        "group_glm_validation.json", "group_glm_results.csv", "group_glm_results.json", "contrast_matrix.csv",
        "contrast_results.csv", "contrast_results.json", "effect_sizes.csv", "effect_sizes.json",
        "multiple_comparison_results.csv", "multiple_comparison_results.json", "sensitivity_analysis_results.csv",
        "sensitivity_analysis_results.json", "cluster_inference_results.csv", "group_contrasts.json",
        "contrast_effects.svg", "group_feature_summary.json",
    ):
        (group_dir / name).unlink(missing_ok=True)


def write_group_model_outputs(
    analysis_rows: list[dict[str, Any]],
    group_column: str,
    group_dir: Path,
    *,
    group_config: dict[str, Any] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    group_config = group_config or {}
    clear_group_model_outputs(group_dir)
    if not analysis_rows:
        return
    group_column = str(group_config.get("group_column") or group_column)
    correction = str(group_config.get("correction_method", "fdr_bh"))
    analysis_path = group_dir / "analysis_table.csv"
    selected = {"participant_id", "source_atom_id", "roi", "channel", "chromophore", "source_contrast", "beta",
                group_column, str(group_config.get("condition_column", "condition")),
                str(group_config.get("pair_id_column", "participant_id"))}
    for field in ("factors", "covariates", "within_subject_factors", "random_effects"):
        selected.update(group_config.get(field, []))
    fieldnames = list(dict.fromkeys(key for row in analysis_rows for key in row if key in selected))
    with analysis_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(analysis_rows)
    if "design_type" not in group_config and not any(row.get(group_column, "") for row in analysis_rows):
        return
    design_type = str(group_config.get("design_type", "two_sample_t"))
    covariates = [str(value) for value in group_config.get("covariates", [])]
    factors = [str(value) for value in group_config.get("factors", [])]
    within_subject_factors = [str(value) for value in group_config.get("within_subject_factors", [])]
    random_effects = [str(value) for value in group_config.get("random_effects", [])]
    condition_column = str(group_config.get("condition_column", "condition"))
    pair_id_column = str(group_config.get("pair_id_column", "participant_id"))
    covariance = str(group_config.get("covariance", "ols"))
    cluster_column = str(group_config.get("cluster_column", "participant_id"))
    permutation_count = group_config.get("permutation_count", 0)
    random_seed = group_config.get("random_seed", 0)
    chunk_size = group_config.get("permutation_chunk_size", 256)
    sensitivity_branches = group_config.get("sensitivity_branches", [])
    cluster_inference = group_config.get("cluster_inference", False)
    cluster_alpha = group_config.get("cluster_alpha", 0.05)
    cluster_adjacency_column = str(group_config.get("cluster_adjacency_column", "channel"))
    try:
        validate_permutation_settings(permutation_count, random_seed, chunk_size)
        if not isinstance(cluster_inference, bool):
            raise ValueError("cluster_inference must be a boolean.")
        if type(cluster_alpha) not in (float, int) or not 0 < cluster_alpha <= 1:
            raise ValueError("cluster_alpha must be in (0, 1].")
        design = build_group_design_matrix(
            analysis_rows,
            design_type=design_type,
            group_column=group_column,
            covariates=covariates,
            factors=factors,
            within_subject_factors=within_subject_factors,
            random_effects=random_effects,
            condition_column=condition_column,
            pair_id_column=pair_id_column,
            paired_levels=group_config.get("paired_levels"),
        )
    except ValueError as exc:
        (group_dir / "group_design_validation.json").write_text(
            json.dumps({"status": "blocked", "error": str(exc)}, indent=2),
            encoding="utf-8",
        )
        return
    with (group_dir / "group_design_matrix.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=design.column_names)
        writer.writeheader()
        writer.writerows(design.design_matrix)
    (group_dir / "group_design_spec.json").write_text(
        json.dumps(
            {
                "design_type": design_type,
                "configured_design_type": design_type,
                "estimator": "subject_fixed_effect_proxy" if design_type in {"mixed_effects", "repeated_measures"}
                else "linear_model",
                "paired_contrast": design.analysis_table[0].get("paired_contrast", ""),
                "correction_method": correction,
                "group_column": group_column,
                "covariates": covariates,
                "factors": factors,
                "within_subject_factors": within_subject_factors,
                "random_effects": random_effects,
                "condition_column": condition_column,
                "pair_id_column": pair_id_column,
                "covariance": covariance,
                "cluster_column": cluster_column,
                "permutation_count": permutation_count,
                "cluster_inference": cluster_inference,
                "cluster_alpha": cluster_alpha,
                "cluster_adjacency_column": cluster_adjacency_column,
                "sensitivity_branches": sensitivity_branches if isinstance(sensitivity_branches, list) else [],
                "columns": design.column_names,
                "rank": design.rank,
                "condition_number": design.condition_number,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    contrast_specs = None
    try:
        if "contrasts" in group_config and (
            not isinstance(group_config["contrasts"], list) or not group_config["contrasts"]
        ):
            raise ValueError("CONTRAST_NOT_ESTIMABLE: empty or invalid group contrasts")
        if isinstance(group_config.get("contrasts"), list):
            from fnirs_flow.data.group_analysis import compile_group_contrasts

            contrast_specs = compile_group_contrasts(group_config["contrasts"], design.column_names)
        effective_contrasts = contrast_specs or default_group_contrasts(design)
        glm = fit_group_glm(
            design,
            contrasts=effective_contrasts,
            correction_method=correction,
            covariance=covariance,
            cluster_column=cluster_column,
            permutation_count=permutation_count,
            random_seed=random_seed,
            permutation_chunk_size=chunk_size,
            cancel_check=cancel_check,
            sensitivity_branches=sensitivity_branches if isinstance(sensitivity_branches, list) else [],
        )
    except ValueError as exc:
        (group_dir / "group_glm_validation.json").write_text(
            json.dumps({"status": "blocked", "error": str(exc)}, indent=2),
            encoding="utf-8",
        )
        return
    estimated = glm.total_features - len(glm.excluded_features)
    summary = {
        "total_features": glm.total_features,
        "estimated_features": estimated,
        "excluded_features": glm.excluded_features,
    }
    (group_dir / "group_feature_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if not estimated:
        (group_dir / "group_glm_validation.json").write_text(
            json.dumps({"status": "blocked", "error": "No estimable features. See group_feature_summary.json."}),
            encoding="utf-8",
        )
        return
    _write_rows(group_dir / "group_glm_results.csv", glm.coefficients)
    _write_json_rows(group_dir / "group_glm_results.json", glm.coefficients)
    _write_rows(group_dir / "contrast_matrix.csv", glm.contrasts)
    _write_rows(group_dir / "contrast_results.csv", glm.contrasts)
    _write_json_rows(group_dir / "contrast_results.json", glm.contrasts)
    _write_rows(group_dir / "effect_sizes.csv", glm.effect_sizes)
    _write_json_rows(group_dir / "effect_sizes.json", glm.effect_sizes)
    _write_rows(group_dir / "multiple_comparison_results.csv", glm.corrected)
    _write_json_rows(group_dir / "multiple_comparison_results.json", glm.corrected)
    _write_rows(group_dir / "sensitivity_analysis_results.csv", glm.sensitivity or [])
    _write_json_rows(group_dir / "sensitivity_analysis_results.json", glm.sensitivity or [])
    _write_contrast_effects_svg(group_dir / "contrast_effects.svg", glm.corrected or glm.contrasts)
    if cluster_inference:
        from fnirs_flow.data.group_analysis import summarize_cluster_inference

        _write_rows(
            group_dir / "cluster_inference_results.csv",
            summarize_cluster_inference(
                glm.contrasts,
                alpha=cluster_alpha,
                adjacency_column=cluster_adjacency_column,
            ),
        )
    (group_dir / "group_contrasts.json").write_text(
        json.dumps(
            [
                {
                    "name": spec.name,
                    "type": spec.contrast_type,
                    "expression": spec.expression,
                    "weights": spec.weights,
                    "weight_matrix": spec.weight_matrix,
                    "design_column_names": design.column_names,
                }
                for spec in effective_contrasts
            ],
            indent=2,
        ),
        encoding="utf-8",
    )


def _write_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    fieldnames = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _write_json_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.write_text(json.dumps({"rows": rows}, indent=2), encoding="utf-8")


def _write_contrast_effects_svg(path: Path, rows: list[dict[str, Any]], *, limit: int = 20) -> None:
    if not rows:
        return
    candidates: list[dict[str, Any]] = []
    for row in rows:
        raw_value: Any = row.get("estimate")
        if raw_value in ("", None):
            raw_value = row.get("t_value", row.get("f_value", 0.0))
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        label_parts = [
            str(row.get("roi") or row.get("channel") or row.get("source_atom_id") or "feature"),
            str(row.get("source_contrast") or row.get("contrast_name") or "contrast"),
        ]
        candidates.append({**row, "_value": value, "_label": " · ".join(part for part in label_parts if part)})
    if not candidates:
        return
    selected = sorted(candidates, key=lambda item: abs(float(item["_value"])), reverse=True)[:limit]
    max_abs = max(abs(float(item["_value"])) for item in selected) or 1.0
    width = 860
    row_height = 28
    top = 48
    left = 250
    plot_width = 520
    height = top + row_height * len(selected) + 34
    zero_x = left + plot_width / 2

    def esc(value: Any) -> str:
        return (
            str(value)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    parts = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}">'
        ),
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        (
            '<text x="24" y="28" font-family="Arial, sans-serif" '
            'font-size="18" font-weight="700" fill="#0f172a">'
            "Top group contrast effects</text>"
        ),
        (
            f'<line x1="{zero_x:.1f}" y1="{top - 14}" '
            f'x2="{zero_x:.1f}" y2="{height - 24}" '
            'stroke="#94a3b8" stroke-width="1"/>'
        ),
    ]
    for index, row in enumerate(selected):
        value = float(row["_value"])
        y = top + index * row_height
        bar_width = abs(value) / max_abs * (plot_width / 2)
        x = zero_x if value >= 0 else zero_x - bar_width
        color = "#2563eb" if value >= 0 else "#b45309"
        label = esc(row["_label"])
        value_label = esc(f"{value:.3g}")
        p_value = row.get("adjusted_p_value", row.get("p_value", ""))
        p_label = esc(f"p={float(p_value):.3g}" if isinstance(p_value, int | float) else str(p_value))
        parts.extend(
            [
                (
                    f'<text x="24" y="{y + 17}" '
                    'font-family="Arial, sans-serif" font-size="12" '
                    f'fill="#334155">{label}</text>'
                ),
                f'<rect x="{x:.1f}" y="{y + 5}" width="{bar_width:.1f}" height="14" rx="3" fill="{color}"/>',
                (
                    f'<text x="{left + plot_width + 14}" y="{y + 17}" '
                    'font-family="Arial, sans-serif" font-size="12" '
                    f'fill="#334155">{value_label} {p_label}</text>'
                ),
            ]
        )
    parts.append("</svg>")
    path.write_text("\n".join(parts), encoding="utf-8")
