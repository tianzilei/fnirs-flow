"""Model selection, gate policy, and contrast bindings for record execution."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.analysis.design_models import (
    ConditionLabelError,
    DesignBundle,
    compile_condition_glm,
    compile_event_order_glm,
    compile_post_event_fir,
)
from fnirs_flow.analysis.numerics import finite_pinv
from fnirs_flow.data.frozen_events import FrozenEvent
from fnirs_flow.data.tabular import parse_finite_float, read_delimited_rows

_MODEL_COMPILERS: dict[str, Callable[..., DesignBundle]] = {
    "glm_conditions_canonical_td_v1": compile_condition_glm,
    "fir_post_event_0_30_10s_v1": compile_post_event_fir,
    "glm_event_order_linear_canonical_td_v1": compile_event_order_glm,
}
PROCESSED_HB_MODEL_IDS = set(_MODEL_COMPILERS)


def _requested_models(preset: dict[str, Any]) -> tuple[str, ...]:
    configured = preset.get("models")
    if configured is None or configured == []:
        return tuple(_MODEL_COMPILERS)
    if not isinstance(configured, list) or not all(isinstance(model, str) for model in configured):
        raise ValueError("The processed-Hb preset models must be a list of model IDs.")
    requested = set(configured)
    unknown = sorted(requested - PROCESSED_HB_MODEL_IDS)
    if unknown:
        raise ValueError(f"UNKNOWN_MODEL_ID:{','.join(unknown)}")
    return tuple(model for model in _MODEL_COMPILERS if model in requested)


def compile_record_designs(
    timestamps_s: np.ndarray,
    events: list[FrozenEvent],
    models: tuple[str, ...],
    preset: dict[str, Any],
    report_exclusion: Callable[[dict[str, Any]], None],
) -> list[DesignBundle]:
    order = (preset.get("design_models") or {}).get("drift_order", 0)
    if (isinstance(order, bool) or not isinstance(order, (int, float, np.integer, np.floating))
            or not 0 <= order <= 10 or int(order) != order):
        raise ValueError("DESIGN_DRIFT_ORDER_OUT_OF_RANGE")
    drift_order = int(order)
    bundles: list[DesignBundle] = []
    for model_id in models:
        compiler = _MODEL_COMPILERS[model_id]
        try:
            bundles.append(compiler(timestamps_s, events, drift_order=drift_order))
        except Exception as exc:
            report_exclusion(
                {
                    "model_id": model_id,
                    "stage": "event_design",
                    "scope_type": "model",
                    "scope_id": model_id,
                    "status": "fail",
                    "reason_code": (
                        "INVALID_CONDITION_LABELS" if isinstance(exc, ConditionLabelError) else "INSUFFICIENT_EVENTS"
                    ),
                    "message": str(exc),
                    "observed_value": sum(event.event_eligible for event in events),
                    "threshold": "model_contract",
                    "policy_id": "processed_hb_design_v2",
                }
            )
    if not bundles:
        return []
    gates = preset["design_gates"]
    maximum, minimum = gates.get("condition_number_max"), gates.get("minimum_residual_df")
    for value in (maximum, minimum):
        if (isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating))
                or not np.isfinite(value)):
            raise ValueError("Design gates require finite numeric thresholds")
    if maximum <= 0 or minimum < 0 or int(minimum) != minimum:
        raise ValueError("Invalid condition number or residual degrees of freedom threshold")
    gated_bundles = []
    for bundle in bundles:
        if not np.isfinite(bundle.condition_number) or bundle.condition_number > maximum:
            reason, observed, threshold = (
                "CONDITION_NUMBER_EXCEEDED",
                bundle.condition_number,
                maximum,
            )
        elif bundle.residual_df < minimum:
            reason, observed, threshold = (
                "INSUFFICIENT_RESIDUAL_DF",
                bundle.residual_df,
                minimum,
            )
        else:
            gated_bundles.append(bundle)
            continue
        report_exclusion(
            {
                "model_id": bundle.model_id,
                "stage": "design",
                "scope_type": "model",
                "scope_id": bundle.model_id,
                "status": "fail",
                "reason_code": reason,
                "message": "Frozen design threshold was not met",
                "observed_value": observed,
                "threshold": threshold,
                "policy_id": "processed_hb_design_gates_v1",
            }
        )
    return gated_bundles


def _contrast_definitions(path: Path | None, bundles: list[DesignBundle]) -> dict[str, list[dict[str, Any]]]:
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if path is not None:
        rows = read_delimited_rows(path)
        if not rows:
            raise ValueError("Explicit contrast table has no weights")
        known_models = {bundle.model_id for bundle in bundles}
        grouped: dict[tuple[str, str, str], dict[str, float]] = defaultdict(dict)
        component_order: dict[tuple[str, str], list[str]] = defaultdict(list)
        for row in rows:
            model_id, contrast_id = row.get("model_id", "").strip(), row.get("contrast_id", "").strip()
            regressor = row.get("regressor", row.get("regressor_name", "")).strip()
            component = (row.get("component_id") or row.get("component_name") or "component_1").strip()
            if not model_id or not contrast_id or not regressor or not component:
                raise ValueError("contrast_matrix.csv requires model_id, contrast_id, regressor, and weight")
            key = (model_id, contrast_id, component)
            if regressor in grouped[key]:
                raise ValueError(f"duplicate contrast weight: {model_id}/{contrast_id}/{component}/{regressor}")
            weight = row.get("weight", "")
            # Parse every row, including models not selected in this run.
            value = parse_finite_float(
                weight,
                nonfinite_message=f"contrast weight is non-finite: {model_id}/{contrast_id}/{component}/{regressor}",
            )
            grouped[key][regressor] = value
            contrast_key = (model_id, contrast_id)
            if component not in component_order[contrast_key]:
                component_order[contrast_key].append(component)
        unknown_models = sorted({model_id for model_id, _, _ in grouped} - PROCESSED_HB_MODEL_IDS)
        if unknown_models:
            raise ValueError(f"contrast table references unknown models: {unknown_models}")
        for bundle in bundles:
            contrast_ids = sorted({contrast_id for model_id, contrast_id, _ in grouped if model_id == bundle.model_id})
            for contrast_id in contrast_ids:
                model_id = bundle.model_id
                component_names = component_order[(model_id, contrast_id)]
                component_weights = []
                for component in component_names:
                    weights_by_name = grouped[(model_id, contrast_id, component)]
                    unknown = sorted(set(weights_by_name) - set(bundle.regressor_names))
                    if unknown:
                        raise ValueError(f"contrast {contrast_id} references unknown regressors: {unknown}")
                    weights = [weights_by_name.get(name, 0.0) for name in bundle.regressor_names]
                    if not any(weights):
                        raise ValueError(f"contrast {contrast_id}/{component} is all zero")
                    component_weights.append(weights)
                c = np.asarray(component_weights, dtype=float)
                normalized = c / np.max(np.abs(c), axis=1, keepdims=True)
                if np.linalg.matrix_rank(normalized) != len(component_names):
                    raise ValueError(f"contrast {contrast_id} has linearly dependent components")
                projection = np.einsum(
                    "ij,jk,kl->il",
                    normalized,
                    finite_pinv(bundle.matrix),
                    bundle.matrix,
                    optimize=True,
                )
                if not np.allclose(normalized, projection, rtol=1e-8, atol=1e-10):
                    raise ValueError(f"contrast {contrast_id} is not estimable")
                by_model[model_id].append(
                    {
                        "contrast_id": contrast_id,
                        "component_names": component_names,
                        "weights": c if len(component_names) > 1 else c[0],
                    }
                )
        missing_models = sorted(known_models - set(by_model))
        if missing_models:
            raise ValueError(f"contrast table is missing model definitions: {missing_models}")
    for bundle in bundles:
        if by_model[bundle.model_id]:
            continue
        if bundle.model_id == "fir_post_event_0_30_10s_v1":
            weights = [1 / 3 if name.startswith("offset__") else 0.0 for name in bundle.regressor_names]
            by_model[bundle.model_id].append(
                {"contrast_id": "offset__0_30s", "component_names": ["offset__0_30s"], "weights": weights}
            )
        else:
            for index, name in enumerate(bundle.regressor_names):
                if name.endswith("__canonical"):
                    weights = [0.0] * len(bundle.regressor_names)
                    weights[index] = 1.0
                    by_model[bundle.model_id].append(
                        {
                            "contrast_id": name.removesuffix("__canonical"),
                            "component_names": [name.removesuffix("__canonical")],
                            "weights": weights,
                        }
                    )
        by_model[bundle.model_id].sort(key=lambda definition: definition["contrast_id"])
    return by_model
