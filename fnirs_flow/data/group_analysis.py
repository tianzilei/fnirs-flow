"""Group design, contrast, GLM, correction, and permutation statistics."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Literal

import numpy as np

from fnirs_flow.data.tabular import numeric_cell, parse_finite_float

__all__ = [
    "GroupContrastSpec",
    "GroupDesignResult",
    "GroupGLMResult",
    "build_group_design_matrix",
    "compile_contrast_expression",
    "compile_group_contrasts",
    "default_group_contrasts",
    "fit_group_glm",
    "summarize_cluster_inference",
    "validate_site_group_confound",
    "validate_subject_split_no_leakage",
]

@dataclass(frozen=True)
class GroupDesignResult:
    analysis_table: list[dict[str, Any]]
    design_matrix: list[dict[str, float]]
    column_names: list[str]
    rank: int
    condition_number: float


@dataclass(frozen=True)
class GroupContrastSpec:
    name: str
    contrast_type: Literal["T", "F"] = "T"
    weights: list[float] | None = None
    weight_matrix: list[list[float]] | None = None
    expression: str = ""


@dataclass(frozen=True)
class GroupGLMResult:
    coefficients: list[dict[str, Any]]
    contrasts: list[dict[str, Any]]
    effect_sizes: list[dict[str, Any]]
    corrected: list[dict[str, Any]]
    sensitivity: list[dict[str, Any]] | None = None
    total_features: int = 0
    excluded_features: list[dict[str, Any]] = field(default_factory=list)


def _required_level(row: dict[str, Any], column: str) -> str:
    value = row.get(column)
    if value is None or not str(value).strip() or (isinstance(value, float) and not np.isfinite(value)):
        raise ValueError(f"GROUP_METADATA_MISSING: missing level for {column}")
    return str(value).strip()


def _ordered_levels(rows: list[dict[str, Any]], column: str) -> list[str]:
    levels: list[str] = []
    for row in rows:
        value = _required_level(row, column)
        if value not in levels:
            levels.append(value)
    return levels


def _factor_columns(rows: list[dict[str, Any]], factors: list[str]) -> tuple[list[str], list[list[float]]]:
    column_names: list[str] = []
    matrix: list[list[float]] = [[] for _ in rows]
    for factor in factors:
        levels = _ordered_levels(rows, factor)
        if len(levels) < 2:
            raise ValueError(f"GROUP_METADATA_MISSING: factor {factor} requires at least two levels")
        for level in levels:
            column_names.append(f"{factor}[{level}]")
            for index, row in enumerate(rows):
                matrix[index].append(1.0 if _required_level(row, factor) == level else 0.0)
    return column_names, matrix


def _treatment_factor_columns(
    rows: list[dict[str, Any]], factors: list[str]
) -> tuple[list[str], list[list[float]], dict[str, list[str]]]:
    column_names: list[str] = []
    matrix: list[list[float]] = [[] for _ in rows]
    factor_levels: dict[str, list[str]] = {}
    for factor in factors:
        levels = _ordered_levels(rows, factor)
        if len(levels) < 2:
            raise ValueError(f"GROUP_METADATA_MISSING: factor {factor} requires at least two levels")
        factor_levels[factor] = levels
        for level in levels[1:]:
            column_names.append(f"{factor}[{level}]")
            for index, row in enumerate(rows):
                matrix[index].append(1.0 if _required_level(row, factor) == level else 0.0)
    return column_names, matrix, factor_levels


def _interaction_columns(
    rows: list[dict[str, Any]],
    factors: list[str],
    *,
    max_order: int | None = None,
) -> tuple[list[str], list[list[float]]]:
    from itertools import combinations, product

    if len(factors) < 2:
        return [], [[] for _ in rows]
    max_order = max_order or len(factors)
    column_names: list[str] = []
    matrix: list[list[float]] = [[] for _ in rows]
    factor_levels = {factor: _ordered_levels(rows, factor) for factor in factors}
    for order in range(2, min(max_order, len(factors)) + 1):
        for combo in combinations(factors, order):
            for levels in product(*(factor_levels[factor] for factor in combo)):
                name = ":".join(f"{factor}[{level}]" for factor, level in zip(combo, levels, strict=True))
                column_names.append(name)
                for index, row in enumerate(rows):
                    matrix[index].append(
                        1.0
                        if all(
                            _required_level(row, factor) == level
                            for factor, level in zip(combo, levels, strict=True)
                        )
                        else 0.0
                    )
    return column_names, matrix


def _treatment_interaction_columns(
    rows: list[dict[str, Any]],
    factors: list[str],
    factor_levels: dict[str, list[str]],
    *,
    max_order: int | None = None,
) -> tuple[list[str], list[list[float]]]:
    from itertools import combinations, product

    if len(factors) < 2:
        return [], [[] for _ in rows]
    max_order = max_order or len(factors)
    column_names: list[str] = []
    matrix: list[list[float]] = [[] for _ in rows]
    for order in range(2, min(max_order, len(factors)) + 1):
        for combo in combinations(factors, order):
            contrast_levels = [factor_levels[factor][1:] for factor in combo]
            for levels in product(*contrast_levels):
                name = ":".join(f"{factor}[{level}]" for factor, level in zip(combo, levels, strict=True))
                column_names.append(name)
                for index, row in enumerate(rows):
                    matrix[index].append(
                        1.0
                        if all(
                            _required_level(row, factor) == level
                            for factor, level in zip(combo, levels, strict=True)
                        )
                        else 0.0
                    )
    return column_names, matrix


def _scaled_design(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Equilibrate columns by exact powers of two before rank checks and fitting."""
    if not np.isfinite(x).all():
        raise ValueError("GROUP_GLM_NONFINITE: invalid design matrix")
    _, exponent = np.frexp(np.max(np.abs(x), axis=0, initial=0.0))
    scale = np.ldexp(1.0, exponent - 1)
    return x / scale, scale


def build_group_design_matrix(
    analysis_rows: list[dict[str, Any]],
    *,
    design_type: str,
    group_column: str = "group",
    covariates: list[str] | None = None,
    factors: list[str] | None = None,
    within_subject_factors: list[str] | None = None,
    random_effects: list[str] | None = None,
    condition_column: str = "condition",
    pair_id_column: str = "participant_id",
    response_column: str = "beta",
    paired_levels: list[str] | None = None,
) -> GroupDesignResult:
    """Compile a small SPM-style group design matrix for MVP designs."""
    covariates = covariates or []
    factors = factors or []
    within_subject_factors = within_subject_factors or []
    random_effects = random_effects or []
    included = [row for row in analysis_rows if str(row.get("participant_id", row.get("subject", ""))).strip()]
    if not included:
        raise ValueError("GROUP_METADATA_MISSING: no analysis rows available for group design")

    column_names: list[str] = []
    matrix: list[list[float]] = []
    if design_type in {"one_sample_t", "multiple_regression"}:
        column_names = ["intercept"]
        matrix = [[1.0] for _ in included]
    elif design_type == "two_sample_t":
        levels = sorted({_required_level(row, group_column) for row in included})
        if len(levels) != 2:
            raise ValueError("GROUP_METADATA_MISSING: two_sample_t requires exactly two group levels")
        column_names = [f"{group_column}[{level}]" for level in levels]
        for row in included:
            level = _required_level(row, group_column)
            matrix.append([1.0 if level == item else 0.0 for item in levels])
    elif design_type == "paired_t":
        observed = set(_ordered_levels(included, condition_column))
        if paired_levels is None:
            paired_levels = ["pre", "post"] if observed == {"pre", "post"} else sorted(observed)
        if len(paired_levels) != 2 or len(observed) != 2 or set(paired_levels) != observed:
            raise ValueError("PAIRING_INCOMPLETE: expected two distinct, matching condition levels")
        paired_rows: list[dict[str, Any]] = []
        feature_fields = [
            name for name in ("source_atom_id", "roi", "channel", "chromophore", "source_contrast")
            if name != condition_column
        ]
        rows_by_pair: dict[tuple[str, ...], dict[str, dict[str, Any]]] = {}
        for row in included:
            pair_id = _required_level(row, pair_id_column)
            level = _required_level(row, condition_column)
            key = (pair_id, *(str(row.get(name, "")) for name in feature_fields))
            level_rows = rows_by_pair.setdefault(key, {})
            if level in level_rows:
                raise ValueError(f"PAIRING_DUPLICATE: multiple observations for {key} and {level}")
            level_rows[level] = row
        for key, level_rows in rows_by_pair.items():
            pair_id = key[0]
            if set(level_rows) != set(paired_levels):
                raise ValueError(f"PAIRING_INCOMPLETE: pair {pair_id} does not contain both levels")
            first, second = paired_levels
            diff = numeric_cell(level_rows[second][response_column]) - numeric_cell(level_rows[first][response_column])
            paired_rows.append(
                {
                    **level_rows[second],
                    "participant_id": pair_id,
                    "paired_difference": diff,
                    "pair_id": pair_id,
                    "source_contrast": (
                        level_rows[second].get("source_contrast") if condition_column != "source_contrast" else None
                    ) or f"{second}_minus_{first}",
                    "paired_contrast": f"{second}_minus_{first}",
                    response_column: diff,
                }
            )
        included = paired_rows
        column_names = ["intercept"]
        matrix = [[1.0] for _ in included]
    elif design_type in {"full_factorial", "flexible_factorial"}:
        design_factors = factors or [group_column]
        main_columns, main_matrix, factor_levels = _treatment_factor_columns(included, design_factors)
        interaction_columns, interaction_matrix = _treatment_interaction_columns(
            included,
            design_factors,
            factor_levels,
            max_order=len(design_factors) if design_type == "full_factorial" else int(len(design_factors) >= 2) + 1,
        )
        column_names = ["intercept", *main_columns, *interaction_columns]
        matrix = [
            [1.0, *main_matrix[index], *interaction_matrix[index]]
            for index in range(len(included))
        ]
    elif design_type in {"repeated_measures", "mixed_effects"}:
        if not within_subject_factors or "participant_id" not in random_effects:
            raise ValueError(
                "REPEATED_STRUCTURE_REQUIRED: specify within_subject_factors and the participant_id "
                "fixed-effect proxy in random_effects. Random-intercept estimation is unavailable."
            )
        cells = set()
        for row in included:
            cell = (
                _required_level(row, "participant_id"),
                *(str(row.get(k, "")) for k in ("source_atom_id", "roi", "channel", "chromophore", "source_contrast")),
                *(_required_level(row, k) for k in within_subject_factors),
            )
            if cell in cells:
                raise ValueError("DUPLICATE_REPEATED_CELL: aggregate replicate observations before fitting.")
            cells.add(cell)
        design_factors = [*(factors or [group_column]), *within_subject_factors]
        design_factors = list(dict.fromkeys(factor for factor in design_factors if factor))
        main_columns, main_matrix, _factor_levels = _treatment_factor_columns(included, design_factors)
        column_names = ["intercept", *main_columns]
        matrix = [[1.0, *row_values] for row_values in main_matrix]
        for random_effect in random_effects:
            levels = _ordered_levels(included, random_effect)
            if len(levels) <= 1:
                continue
            # Fixed-effect proxy for a random intercept. Drop first level so the
            # intercept remains estimable; keep only rank-increasing columns so
            # nested subjects do not make group designs singular.
            for level in levels[1:]:
                candidate = [1.0 if _required_level(row, random_effect) == level else 0.0 for row in included]
                current_rank = int(np.linalg.matrix_rank(np.asarray(matrix, dtype=float)))
                candidate_matrix = [row_values + [candidate[index]] for index, row_values in enumerate(matrix)]
                candidate_rank = int(np.linalg.matrix_rank(np.asarray(candidate_matrix, dtype=float)))
                if candidate_rank > current_rank:
                    column_names.append(f"{random_effect}[{level}]")
                    matrix = candidate_matrix
    else:
        raise ValueError(f"Unsupported group design type: {design_type}")

    for column in covariates:
        if any(row.get(column) in (None, "") for row in included):
            raise ValueError(f"COVARIATE_MISSING_VALUES: missing {column}")
        values = np.asarray([numeric_cell(row[column]) for row in included])
        # Test equality directly. Squaring deviations can underflow to zero
        # or overflow even when every centered value is representable.
        if not np.isfinite(values).all():
            raise ValueError("GROUP_GLM_NONFINITE: invalid design matrix")
        if np.all(values == values[0]):
            raise ValueError(f"DESIGN_MATRIX_RANK_DEFICIENT: zero variance covariate {column}")
        # A representable observation can straddle an unrepresentable
        # mean. Round the centered differences, not the shared baseline.
        exact = [Fraction(float(value)) for value in values]
        center = sum(exact, Fraction()) / len(exact)
        column_names.append(f"{column}_centered")
        for index, value in enumerate(exact):
            try:
                matrix[index].append(float(value - center))
            except OverflowError as exc:
                raise ValueError("GROUP_GLM_NONFINITE: centered covariate exceeds numeric range") from exc

    array = np.asarray(matrix, dtype=float)
    rank = int(np.linalg.matrix_rank(_scaled_design(array)[0]))
    if rank < array.shape[1]:
        raise ValueError("DESIGN_MATRIX_RANK_DEFICIENT: design matrix is not full rank")
    condition_number = float(np.linalg.cond(array)) if array.size else 0.0
    return GroupDesignResult(
        analysis_table=included,
        design_matrix=[
            {column: float(value) for column, value in zip(column_names, row, strict=True)}
            for row in matrix
        ],
        column_names=column_names,
        rank=rank,
        condition_number=condition_number,
    )


def compile_contrast_expression(expression: str, column_names: list[str]) -> list[float]:
    """Compile a simple named-column T contrast expression.

    Supports sums and differences of design columns, optionally with scalar
    coefficients such as ``2 * age_centered - group[control]``.
    """
    expr = expression.strip()
    if not expr:
        raise ValueError("CONTRAST_NOT_ESTIMABLE: empty contrast expression")
    # Sum decimal terms exactly, then round once. A tiny cancellation
    # residual would otherwise become a nonzero, estimable hypothesis.
    totals = [Fraction() for _ in column_names]
    pattern = re.compile(r"([+-]?)\s*(?:(\d+(?:\.\d+)?)\s*\*\s*)?([A-Za-z_][A-Za-z0-9_\[\].:-]*)")
    position = 0
    matched = False
    for match in pattern.finditer(expr):
        skipped = expr[position:match.start()].strip()
        if skipped:
            raise ValueError(f"CONTRAST_NOT_ESTIMABLE: unsupported contrast syntax near '{skipped}'")
        sign_text, scalar_text, name = match.groups()
        if matched and not sign_text:
            raise ValueError(f"CONTRAST_NOT_ESTIMABLE: missing operator before '{name}'")
        if name not in column_names:
            raise ValueError(f"CONTRAST_NOT_ESTIMABLE: unknown design column '{name}'")
        scalar = Fraction(scalar_text or "1")
        totals[column_names.index(name)] += -scalar if sign_text == "-" else scalar
        position = match.end()
        matched = True
    if not matched or expr[position:].strip():
        raise ValueError(f"CONTRAST_NOT_ESTIMABLE: unsupported contrast expression '{expression}'")
    try:
        weights = [float(total) for total in totals]
    except OverflowError as exc:
        raise ValueError("CONTRAST_NOT_ESTIMABLE: contrast coefficient overflow") from exc
    if any(total and value == 0 for total, value in zip(totals, weights, strict=True)):
        raise ValueError("CONTRAST_NOT_ESTIMABLE: contrast coefficient underflow")
    if all(value == 0.0 for value in weights):
        raise ValueError("CONTRAST_NOT_ESTIMABLE: contrast weights are all zero")
    return weights


def default_group_contrasts(design: GroupDesignResult) -> list[GroupContrastSpec]:
    """Create conservative default T contrasts for MVP designs."""
    if len(design.column_names) == 1 and design.column_names[0] == "intercept":
        return [GroupContrastSpec(name="Mean > 0", weights=[1.0], expression="intercept")]
    if len(design.column_names) == 2 and all("[" in column for column in design.column_names):
        left, right = design.column_names
        return [
            GroupContrastSpec(name=f"{right} > {left}", weights=[-1.0, 1.0], expression=f"{right} - {left}"),
            GroupContrastSpec(name=f"{left} > {right}", weights=[1.0, -1.0], expression=f"{left} - {right}"),
        ]
    return [
        GroupContrastSpec(name=column, weights=[1.0 if i == index else 0.0 for i in range(len(design.column_names))])
        for index, column in enumerate(design.column_names)
    ]


def compile_group_contrasts(
    contrast_specs: list[dict[str, Any]],
    column_names: list[str],
) -> list[GroupContrastSpec]:
    compiled: list[GroupContrastSpec] = []
    for index, spec in enumerate(contrast_specs, start=1):
        contrast_type = str(spec.get("type", "T")).upper()
        expression = str(spec.get("expression", "")).strip()
        raw_weights = spec.get("weights")
        raw_matrix = spec.get("weight_matrix")
        if contrast_type == "T":
            if expression:
                weights = compile_contrast_expression(expression, column_names)
            elif isinstance(raw_weights, list):
                weights = [parse_finite_float(value, nonfinite_message="Non-finite T weight") for value in raw_weights]
                if len(weights) != len(column_names):
                    raise ValueError("CONTRAST_NOT_ESTIMABLE: contrast weight length does not match design columns")
            else:
                raise ValueError("CONTRAST_NOT_ESTIMABLE: T contrast requires expression or weights")
            compiled.append(
                GroupContrastSpec(
                    name=str(spec.get("name") or f"contrast_{index}"),
                    contrast_type="T",
                    weights=weights,
                    expression=expression,
                )
            )
            continue
        if contrast_type == "F":
            matrix: list[list[float]] = []
            raw_terms = spec.get("terms")
            if isinstance(raw_matrix, list):
                for row in raw_matrix:
                    if not isinstance(row, list):
                        raise ValueError("CONTRAST_NOT_ESTIMABLE: F contrast matrix rows must be lists")
                    weights = [parse_finite_float(value, nonfinite_message="Non-finite F weight") for value in row]
                    if len(weights) != len(column_names):
                        raise ValueError("CONTRAST_NOT_ESTIMABLE: F contrast row length does not match design columns")
                    matrix.append(weights)
            elif isinstance(raw_terms, list):
                for term in raw_terms:
                    prefix = f"{term}["
                    matching = [
                        [1.0 if column == candidate else 0.0 for column in column_names]
                        for candidate in column_names
                        if candidate == term or candidate.startswith(prefix)
                    ]
                    if not matching:
                        raise ValueError(f"CONTRAST_NOT_ESTIMABLE: unknown F term {term!r}")
                    matrix.extend(matching)
            elif expression:
                matrix.append(compile_contrast_expression(expression, column_names))
            else:
                raise ValueError("CONTRAST_NOT_ESTIMABLE: F contrast requires terms, expression, or weight_matrix")
            if not matrix:
                raise ValueError("CONTRAST_NOT_ESTIMABLE: F contrast has no estimable rows")
            compiled.append(
                GroupContrastSpec(
                    name=str(spec.get("name") or f"contrast_{index}"),
                    contrast_type="F",
                    weight_matrix=matrix,
                    expression=expression or ",".join(str(term) for term in raw_terms or []),
                )
            )
            continue
        raise ValueError(f"CONTRAST_NOT_ESTIMABLE: unsupported contrast type {contrast_type}")
    return compiled


def validate_site_group_confound(
    rows: list[dict[str, Any]],
    *,
    group_column: str = "group",
    site_column: str = "site",
) -> bool:
    """Return True when every site maps to exactly one group or vice versa."""
    pairs = {
        (str(row.get(site_column, "")), str(row.get(group_column, "")))
        for row in rows
        if row.get(site_column, "") != "" and row.get(group_column, "") != ""
    }
    if not pairs:
        return False
    groups_by_site: dict[str, set[str]] = {}
    sites_by_group: dict[str, set[str]] = {}
    for site, group in pairs:
        groups_by_site.setdefault(site, set()).add(group)
        sites_by_group.setdefault(group, set()).add(site)
    return all(len(groups) == 1 for groups in groups_by_site.values()) or all(
        len(sites) == 1 for sites in sites_by_group.values()
    )


def validate_subject_split_no_leakage(
    train_subjects: list[str],
    test_subjects: list[str],
) -> None:
    overlap = set(train_subjects) & set(test_subjects)
    if overlap:
        raise ValueError("ML_SUBJECT_LEAKAGE: subjects appear in both train and test: " + ", ".join(sorted(overlap)))


def _benjamini_hochberg(p_values: list[float]) -> list[float]:
    if not p_values:
        return []
    order = np.argsort(np.asarray(p_values, dtype=float))
    adjusted = np.empty(len(p_values), dtype=float)
    running = 1.0
    total = len(p_values)
    for rank_index, original_index in enumerate(order[::-1], start=1):
        rank = total - rank_index + 1
        value = min(running, p_values[int(original_index)] * total / rank)
        running = value
        adjusted[int(original_index)] = value
    return [float(min(1.0, value)) for value in adjusted]


def validate_permutation_settings(permutation_count: int, random_seed: int, permutation_chunk_size: int) -> None:
    for name, value, minimum in (
        ("permutation_count", permutation_count, 0), ("random_seed", random_seed, 0),
        ("permutation_chunk_size", permutation_chunk_size, 1),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or value < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}.")


def fit_group_glm(
    design: GroupDesignResult,
    *,
    response_column: str = "beta",
    feature_columns: list[str] | None = None,
    contrasts: list[GroupContrastSpec] | None = None,
    correction_method: str = "fdr_bh",
    covariance: str = "ols",
    cluster_column: str = "participant_id",
    permutation_count: int = 0,
    random_seed: int = 0,
    permutation_chunk_size: int = 256,
    cancel_check: Any | None = None,
    sensitivity_branches: list[dict[str, Any]] | None = None,
) -> GroupGLMResult:
    """Fit feature-wise OLS group models and named T/F contrasts.

    The implementation is intentionally small but auditable: every feature uses
    the same design matrix, repeated run rows should already be subject-averaged,
    and contrast weights are stored alongside design column names.
    """
    from scipy import stats

    validate_permutation_settings(permutation_count, random_seed, permutation_chunk_size)
    if permutation_count and covariance.lower() != "ols":
        raise ValueError("Group permutation inference currently requires OLS covariance.")
    if correction_method not in {"fdr_bh", "none"}:
        raise ValueError(f"Unsupported multiple-comparison correction: {correction_method}")
    feature_columns = feature_columns or ["source_atom_id", "roi", "channel", "chromophore", "source_contrast"]
    contrast_specs = contrasts or default_group_contrasts(design)
    x = np.asarray([[row[column] for column in design.column_names] for row in design.design_matrix], dtype=float)
    rows_by_feature: dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]] = {}
    for index, row in enumerate(design.analysis_table):
        key = tuple(str(row.get(column, "")) for column in feature_columns)
        observed = rows_by_feature.setdefault(key, [])
        if row.get(response_column, "") != "":
            observed.append((index, row))

    coefficients: list[dict[str, Any]] = []
    contrast_rows: list[dict[str, Any]] = []
    effect_rows: list[dict[str, Any]] = []
    sensitivity_rows: list[dict[str, Any]] = []
    excluded_features: list[dict[str, Any]] = []
    sorted_features = sorted(rows_by_feature.items())
    stream_count = max(1, len(sorted_features) * max(1, len(contrast_specs)))
    permutation_streams = iter(np.random.SeedSequence(random_seed).spawn(stream_count))
    for feature_key, indexed_rows in sorted_features:
        indices = [index for index, _ in indexed_rows]
        y = np.asarray([numeric_cell(row[response_column]) for _, row in indexed_rows], dtype=float)
        x_feature = x[indices, :]
        if not np.isfinite(x_feature).all() or not np.isfinite(y).all():
            raise ValueError(f"GROUP_GLM_NONFINITE: {feature_key}")
        # X / scale = U S V'. Fit and test in the orthonormal coordinates
        # U' y so neither covariance estimation nor permutations form X'X.
        scaled, column_scale = _scaled_design(x_feature)
        u, singular, vt = np.linalg.svd(scaled, full_matrices=False)
        cutoff = max(scaled.shape) * np.finfo(float).eps * singular.max(initial=0.0)
        rank_x = int(np.sum(singular > cutoff))
        df = len(indices) - rank_x
        feature = {column: value for column, value in zip(feature_columns, feature_key, strict=True) if value}
        if len(indices) <= x.shape[1]:
            excluded_features.append({
                **feature, "n_observations": len(indices), "design_rank": rank_x,
                "n_design_columns": x.shape[1], "degrees_of_freedom": df,
                "reason": "rank_deficient" if rank_x < x.shape[1] else "insufficient_residual_df",
            })
            continue
        if rank_x != x_feature.shape[1]:
            raise ValueError(f"GROUP_GLM_RANK_DEFICIENT: {feature_key}")
        units = [str(row.get("participant_id") or row.get("subject") or "").strip() for _, row in indexed_rows]
        if permutation_count:
            if not all(units) or len(set(units)) != len(y):
                raise ValueError("Group permutation requires one observation per identified participant and feature.")
        response_scale = float(np.max(np.abs(y))) or 1.0
        y = y / response_scale
        projected = u.T @ y
        residuals = y - u @ projected
        residual_norm = float(np.linalg.norm(residuals))
        tolerance = np.finfo(float).eps * max(32.0, 8.0 * np.sqrt(len(y)))
        if residual_norm <= tolerance * np.linalg.norm(y):
            excluded_features.append({
                **feature, "n_observations": len(indices), "design_rank": rank_x,
                "n_design_columns": x.shape[1], "degrees_of_freedom": df,
                "reason": "zero_residual_variance",
            })
            continue
        basis = vt.T / singular
        # Combine powers of two before restoring the original physical units.
        mantissa, exponent = np.frexp(response_scale)
        shift = exponent - (np.frexp(column_scale)[1] - 1)
        try:
            with np.errstate(over="raise"):
                beta_hat = np.ldexp((basis @ projected) * mantissa, shift)
        except FloatingPointError as exc:
            raise ValueError(f"GROUP_GLM_NONFINITE: {feature_key}") from exc
        if not np.isfinite(beta_hat).all():
            raise ValueError(f"GROUP_GLM_NONFINITE: {feature_key}")
        sigma = residual_norm / np.sqrt(df)
        influence = _covariance_factor(
            u,
            residuals,
            sigma,
            covariance=covariance,
            cluster_labels=[str(row.get(cluster_column, "")) for _, row in indexed_rows],
        )
        if indexed_rows[0][1].get("paired_contrast"):
            feature["paired_contrast"] = str(indexed_rows[0][1]["paired_contrast"])
        for column, value in zip(design.column_names, beta_hat, strict=True):
            coefficients.append({**feature, "term": column, "estimate": float(value), "degrees_of_freedom": df})
        pooled_sd = sigma * response_scale
        for spec in contrast_specs:
            permutation_rng = np.random.default_rng(next(permutation_streams))
            if spec.contrast_type == "F":
                matrix = np.asarray(spec.weight_matrix or [], dtype=float)
                if matrix.ndim != 2 or matrix.shape[1] != x_feature.shape[1] or not np.isfinite(matrix).all():
                    raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {spec.name} has wrong F contrast shape")
                hypothesis = _hypothesis_basis(matrix / column_scale, basis, spec.name)
                rank_c = len(hypothesis)
                # Minimum-norm solve of A z = b yields b' (A A')^-1 b
                # without squaring the condition number of A.
                z, _, rank, _ = np.linalg.lstsq(hypothesis @ influence, hypothesis @ projected, rcond=None)
                if rank != rank_c or not np.isfinite(z).all():
                    raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {spec.name} has singular contrast covariance")
                rms = float(np.hypot.reduce(z / np.sqrt(rank_c)))
                f_value = rms * rms
                if not np.isfinite(f_value):
                    raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {spec.name} exceeds numeric range")
                p_value = float(stats.f.sf(f_value, rank_c, df))
                permutation_p = _permutation_glm_p_value(
                    u,
                    y,
                    hypothesis,
                    observed=f_value,
                    df=df,
                    n_permutations=permutation_count,
                    rng=permutation_rng,
                    chunk_size=permutation_chunk_size,
                    cancel_check=cancel_check,
                )
                contrast_rows.append(
                    {
                        **feature,
                        "contrast_name": spec.name,
                        "contrast_type": spec.contrast_type,
                        "contrast_expression": spec.expression,
                        "compiled_weights": json.dumps([[float(item) for item in row] for row in matrix]),
                        "design_column_names": json.dumps(design.column_names),
                        "estimate": "",
                        "standard_error": "",
                        "f_value": f_value,
                        "p_value": p_value,
                        "permutation_p_value": permutation_p,
                        "numerator_degrees_of_freedom": rank_c,
                        "degrees_of_freedom": df,
                        "n_subjects": len(set(units)), "n_observations": len(y),
                        "covariance": covariance,
                        "permutation_seed": random_seed,
                        "permutation_stream": "seed_sequence_child",
                        "permutation_method": "freedman_lane_ols" if permutation_count else "",
                        "permutation_chunk_size": permutation_chunk_size,
                        "permutation_executed": permutation_count,
                    }
                )
                effect_rows.append(
                    {
                        **feature,
                        "contrast_name": spec.name,
                        "effect_size_metric": "partial_eta_squared",
                        "effect_size": (f_value * rank_c) / ((f_value * rank_c) + df) if df > 0 else 0.0,
                        "n_subjects": len(set(units)), "n_observations": len(y),
                    }
                )
                continue
            if spec.contrast_type != "T" or spec.weights is None:
                raise ValueError(f"CONTRAST_NOT_ESTIMABLE: invalid T contrast {spec.name}")
            weights = np.asarray(spec.weights, dtype=float)
            if weights.shape != (x_feature.shape[1],) or not np.isfinite(weights).all():
                raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {spec.name} has wrong length")
            direction = (weights / column_scale) @ basis
            estimate = float(direction @ projected) * response_scale
            # hypot rescales before squaring. A direct norm can lose an
            # otherwise valid contrast when covariate units are very large or small.
            standard_error = float(np.hypot.reduce(direction @ influence)) * response_scale
            if not np.isfinite([estimate, standard_error]).all() or standard_error <= 0:
                raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {spec.name} has non-positive variance")
            t_value = estimate / standard_error
            if not np.isfinite(t_value):
                raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {spec.name} exceeds numeric range")
            p_value = float(2.0 * stats.t.sf(abs(t_value), df))
            permutation_p = _permutation_glm_p_value(
                u,
                y,
                (direction / np.hypot.reduce(direction))[None, :],
                observed=t_value * t_value if permutation_count else 0.0,
                df=df,
                n_permutations=permutation_count,
                rng=permutation_rng,
                chunk_size=permutation_chunk_size,
                cancel_check=cancel_check,
            )
            row = {
                **feature,
                "contrast_name": spec.name,
                "contrast_type": spec.contrast_type,
                "contrast_expression": spec.expression,
                "compiled_weights": json.dumps([float(item) for item in weights]),
                "design_column_names": json.dumps(design.column_names),
                "estimate": estimate,
                "standard_error": standard_error,
                "t_value": float(t_value),
                "p_value": p_value,
                "permutation_p_value": permutation_p,
                "degrees_of_freedom": df,
                "n_subjects": len(set(units)), "n_observations": len(y),
                "covariance": covariance,
                "permutation_seed": random_seed,
                "permutation_stream": "seed_sequence_child",
                "permutation_method": "freedman_lane_ols" if permutation_count else "",
                "permutation_chunk_size": permutation_chunk_size,
                "permutation_executed": permutation_count,
            }
            contrast_rows.append(row)
            effect_rows.append(
                {
                    **feature,
                    "contrast_name": spec.name,
                    "effect_size_metric": "standardized_contrast",
                    "effect_size": estimate / pooled_sd if pooled_sd > 0 else 0.0,
                    "n_subjects": len(set(units)), "n_observations": len(y),
                }
            )
        for branch in sensitivity_branches or []:
            branch_name = str(branch.get("name", "sensitivity"))
            row_filter = branch.get("filter", {})
            if not isinstance(row_filter, dict):
                continue
            kept = [
                row
                for _, row in indexed_rows
                if all(str(row.get(key, "")) == str(value) for key, value in row_filter.items())
            ]
            sensitivity_rows.append(
                {
                    **feature,
                    "branch_name": branch_name,
                    "filter": json.dumps(row_filter, sort_keys=True),
                    "n_subjects": len({str(row.get("participant_id", row.get("subject", ""))) for row in kept}),
                    "n_rows": len(kept),
                    "status": "ready" if len(kept) > x_feature.shape[1] else "underpowered",
                }
            )

    adjusted = _benjamini_hochberg([row["p_value"] for row in contrast_rows]) if correction_method == "fdr_bh" else []
    corrected = [
        {
            **row,
            "correction_method": correction_method,
            "family_scope": "features_x_contrasts",
            "adjusted_p_value": adjusted[index] if adjusted else row["p_value"],
            "permutation_count": permutation_count,
        }
        for index, row in enumerate(contrast_rows)
    ]
    return GroupGLMResult(
        coefficients=coefficients,
        contrasts=contrast_rows,
        effect_sizes=effect_rows,
        corrected=corrected,
        sensitivity=sensitivity_rows,
        total_features=len(sorted_features),
        excluded_features=excluded_features,
    )


def _hypothesis_basis(matrix: np.ndarray, basis: np.ndarray, name: str) -> np.ndarray:
    """Represent the joint null by orthonormal rows in fitted coordinates."""
    scales = np.max(np.abs(matrix), axis=1)
    if not np.isfinite(scales).all() or not np.any(scales):
        raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {name} has invalid F weights")
    rows = matrix[scales > 0] / scales[scales > 0, None]
    rank = int(np.linalg.matrix_rank(rows))
    _, singular, vt = np.linalg.svd(rows @ basis, full_matrices=False)
    if singular[rank - 1] <= singular[0] * max(rows.shape) * np.finfo(float).eps:
        raise ValueError(f"CONTRAST_NOT_ESTIMABLE: {name} has singular contrast covariance")
    directions: np.ndarray = vt[:rank]
    return directions


def _covariance_factor(
    u: np.ndarray,
    residuals: np.ndarray,
    sigma: float,
    *,
    covariance: str,
    cluster_labels: list[str],
) -> np.ndarray:
    """Return A with covariance A A' for the orthonormal fit U' y."""
    covariance = covariance.lower()
    if covariance == "ols":
        return sigma * np.eye(u.shape[1])
    if covariance in {"hc0", "heteroscedastic", "robust"}:
        scores_hc0: np.ndarray = u.T * residuals
        return scores_hc0
    if covariance in {"cluster", "cluster_robust"}:
        clusters, codes = np.unique(cluster_labels, return_inverse=True)
        if len(clusters) < 2 or not all(cluster_labels):
            raise ValueError("Cluster covariance requires a cluster ID on every row and at least two clusters.")
        scores = np.zeros((len(clusters), u.shape[1]))
        np.add.at(scores, codes, u * residuals[:, None])
        return scores.T
    raise ValueError(f"Unsupported covariance estimator: {covariance}")


def _permutation_glm_p_value(
    u: np.ndarray,
    y: np.ndarray,
    hypothesis: np.ndarray,
    *,
    observed: float,
    df: int,
    n_permutations: int,
    rng: np.random.Generator,
    chunk_size: int,
    cancel_check: Any | None,
) -> float | str:
    """Use the same OLS F statistic on Freedman–Lane residual permutations."""
    if not n_permutations:
        return ""
    # The null projection removes exactly the tested directions from the
    # full projection. No second rank cutoff or reduced pseudoinverse.
    def fit_null(values: np.ndarray) -> np.ndarray:
        projected = u.T @ values
        fitted: np.ndarray = u @ (projected - hypothesis.T @ (hypothesis @ projected))
        return fitted

    if not np.allclose(fit_null(np.ones(len(y))), 1, rtol=0, atol=1e-10):
        raise ValueError("Row permutations require the reduced model to retain the intercept.")
    fitted_under_null = fit_null(y)
    residuals_under_null = y - fitted_under_null
    exceed = 0
    for index in range(n_permutations):
        if index % max(1, chunk_size) == 0 and cancel_check is not None and cancel_check():
            raise RuntimeError("Permutation computation cancelled")
        shuffled = fitted_under_null + rng.permutation(residuals_under_null)
        projected = u.T @ shuffled
        residuals = shuffled - u @ projected
        mse = float((residuals.T @ residuals) / df)
        cbeta = hypothesis @ projected
        numerator = float(cbeta @ cbeta) / len(hypothesis)
        statistic = numerator / mse if mse > 0 else np.inf if numerator > 0 else 0.0
        exceed += statistic >= observed - 1e-12 * abs(observed)
    return float((exceed + 1) / (n_permutations + 1))


def summarize_cluster_inference(
    contrast_rows: list[dict[str, Any]],
    *,
    alpha: float = 0.05,
    adjacency_column: str = "channel",
) -> list[dict[str, Any]]:
    """Summarize simple feature clusters from significant contrast rows.

    This MVP treats adjacent numeric feature labels as a cluster when available;
    otherwise each significant feature is reported as a singleton cluster. It is
    intentionally auditable and conservative, not a replacement for spatial
    adjacency-aware permutation engines.
    """
    if isinstance(alpha, bool) or not 0 < alpha <= 1:
        raise ValueError("Cluster alpha must be in (0, 1].")
    significant = [
        row for row in contrast_rows
        if row.get("p_value", "") != "" and _probability(row["p_value"]) <= alpha
    ]
    grouped: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in significant:
        key = (
            str(row.get("source_atom_id", "")),
            str(row.get("contrast_name", "")),
            str(row.get("roi", "")),
            str(row.get("source_contrast", "")),
            str(row.get("chromophore", "")),
            str(row.get("paired_contrast", "")),
        )
        grouped.setdefault(key, []).append(row)

    clusters: list[dict[str, Any]] = []
    for (source_atom_id, contrast_name, roi, *_), rows in sorted(grouped.items()):
        # Only a single ordinal in the same label family defines a
        # sequence. Source-detector pairs need real spatial adjacency.
        sortable: list[tuple[str, str, int | None, dict[str, Any]]] = []
        for row in rows:
            label = str(row.get(adjacency_column, ""))
            match = re.fullmatch(r"(\D*)(\d+)(\D*)", label)
            if match:
                sortable.append((match[1], match[3], int(match[2]), row))
            else:
                sortable.append((label, "", None, row))
        sortable.sort(key=lambda item: (item[2] is None, item[0], item[1], item[2]))
        current: list[dict[str, Any]] = []
        previous: tuple[str, str, int] | None = None
        for prefix, suffix, index, row in sortable:
            if current and (index is None or previous != (prefix, suffix, index - 1)):
                clusters.append(_cluster_summary_row(source_atom_id, contrast_name, roi, current, adjacency_column))
                current = []
            current.append(row)
            previous = (prefix, suffix, index) if index is not None else None
        # Each group was created by appending a row, so the final cluster is nonempty.
        clusters.append(_cluster_summary_row(source_atom_id, contrast_name, roi, current, adjacency_column))
    return clusters


def _probability(value: Any) -> float:
    probability = numeric_cell(value)
    if not 0 <= probability <= 1:
        raise ValueError("Cluster probabilities must be in [0, 1].")
    return probability


def _cluster_summary_row(
    source_atom_id: str,
    contrast_name: str,
    roi: str,
    rows: list[dict[str, Any]],
    adjacency_column: str,
) -> dict[str, Any]:
    p_values = [float(row["p_value"]) for row in rows]
    permutation_values = [
        _probability(row["permutation_p_value"])
        for row in rows
        if row.get("permutation_p_value") not in (None, "")
    ]
    return {
        "source_atom_id": source_atom_id,
        "contrast_name": contrast_name,
        "roi": roi,
        "cluster_size": len(rows),
        "features": json.dumps([row.get(adjacency_column, "") for row in rows]),
        "min_p_value": min(p_values) if p_values else "",
        "source_contrast": rows[0].get("source_contrast", ""),
        "chromophore": rows[0].get("chromophore", ""),
        "paired_contrast": rows[0].get("paired_contrast", ""),
        "min_pointwise_permutation_p_value": min(permutation_values) if permutation_values else "",
        "inference_kind": "adjacent_feature_cluster",
    }
