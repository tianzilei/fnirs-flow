from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np

from fnirs_flow.analysis.hrf import canonical_hrf, stimulus_mass
from fnirs_flow.analysis.numerics import design_rank_and_condition


@dataclass(frozen=True)
class DesignBundle:
    model_id: str
    matrix: np.ndarray
    regressor_names: tuple[str, ...]
    design_hash: str
    rank: int
    condition_number: float
    residual_df: int
    diagnostics: dict[str, object]
    model_role: str = "confirmatory"
    nonestimable_columns: tuple[str, ...] = ()
    hash_payload: dict[str, object] | None = None


class EventLike(Protocol):
    @property
    def onset(self) -> float: ...

    @property
    def duration(self) -> float: ...


DESIGN_IMPLEMENTATION_VERSION = "processed_hb_design_v4"


def _canonical_events(events: Sequence[object]) -> list[dict[str, object]]:
    selected = [e for e in events if getattr(e, "event_eligible", True) and not getattr(e, "duplicate_of_window", "")]
    return [
        {
            "duration": float(getattr(event, "duration")),
            "event_number": str(getattr(event, "event_number", "")),
            "event_time_layer": str(getattr(event, "event_time_layer", "")),
            "onset": float(getattr(event, "onset")),
            "trial_type": str(getattr(event, "trial_type", "")),
            "window_id": str(getattr(event, "window_id", "")),
        }
        for event in selected
    ]


def _time_axis_summary(timestamps_s: np.ndarray) -> dict[str, object]:
    values = np.ascontiguousarray(np.asarray(timestamps_s, dtype="<f8"))
    differences = np.diff(values)
    return {
        "count": int(values.size),
        "first_s": float(values[0]) if values.size else None,
        "last_s": float(values[-1]) if values.size else None,
        "median_dt_s": float(np.median(differences)) if differences.size else None,
        "timestamps_sha256": hashlib.sha256(values.tobytes(order="C")).hexdigest(),
    }


def _design_digest(payload: dict[str, object]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(serialized).hexdigest()


def _time_axis(timestamps_s: np.ndarray) -> np.ndarray:
    t = np.asarray(timestamps_s, dtype=float)
    if (t.ndim != 1 or t.size < 2 or not np.isfinite(t).all()
            or np.any(t[1:] <= t[:-1]) or not np.isfinite(float(t[-1]) - float(t[0]))):
        raise ValueError("Design requires a finite, strictly increasing time axis with at least two samples")
    return t


def drift_columns(timestamps_s: np.ndarray, order: int) -> tuple[list[np.ndarray], list[str]]:
    """Low-order polynomial drift regressors on a normalized time axis.

    ``order=0`` adds nothing (historical behaviour). The axis is centred on the
    record and scaled to [-0.5, 0.5] so polynomial terms stay conditioned; the
    constant term is provided by each model separately.
    """
    if type(order) is not int or order < 0 or order > 10:
        raise ValueError("drift_order must be an integer between 0 and 10")
    if order == 0:
        return [], []
    t = _time_axis(timestamps_s)
    span = float(t[-1] - t[0])
    u = (t - (t[0] / 2.0 + t[-1] / 2.0)) / span
    return [u ** power for power in range(1, order + 1)], [f"drift_{power}" for power in range(1, order + 1)]


def _bundle(
    model_id: str,
    matrix: np.ndarray,
    names: list[str],
    diagnostics: Mapping[str, object] | None = None,
    *,
    timestamps_s: np.ndarray,
    events: Sequence[object],
    design_parameters: Mapping[str, object],
) -> DesignBundle:
    matrix = np.asarray(matrix, dtype=float)
    canonical_matrix = np.ascontiguousarray(matrix, dtype="<f8")
    hash_parameters = dict(design_parameters)
    # Legacy hashes omitted the default of no polynomial drift.
    if hash_parameters.get("drift_order") == 0:
        hash_parameters.pop("drift_order")
    payload: dict[str, object] = {
        "basis_implementation_version": DESIGN_IMPLEMENTATION_VERSION,
        "contrast_definitions": [],
        "contrast_input_sha256": "",
        "design_parameters": hash_parameters,
        "effective_events": _canonical_events(events),
        "matrix": {
            "dtype": "float64-le",
            "shape": list(canonical_matrix.shape),
            "sha256": hashlib.sha256(canonical_matrix.tobytes(order="C")).hexdigest(),
        },
        "model_id": model_id,
        "model_role": "confirmatory",
        "regressor_names": names,
        "regularized_time_axis": _time_axis_summary(timestamps_s),
    }
    digest = _design_digest(payload)
    rank, condition_number = design_rank_and_condition(matrix)
    nonestimable = tuple(names) if rank < matrix.shape[1] else ()
    return DesignBundle(
        model_id,
        matrix,
        tuple(names),
        digest,
        rank,
        condition_number,
        matrix.shape[0] - rank,
        dict(diagnostics or {}),
        "confirmatory",
        nonestimable,
        payload,
    )


def bind_design_contrasts(
    bundle: DesignBundle,
    definitions: list[dict[str, Any]],
    *,
    contrast_input_sha256: str,
) -> DesignBundle:
    """Return a bundle whose hash binds normalized, ordered contrast definitions."""
    payload = dict(bundle.hash_payload or {})
    payload["contrast_definitions"] = [
        {
            "component_names": list(definition["component_names"]),
            "contrast_id": str(definition["contrast_id"]),
            "weights": np.asarray(definition["weights"], dtype=float).tolist(),
        }
        for definition in definitions
    ]
    payload["contrast_input_sha256"] = contrast_input_sha256
    return DesignBundle(
        model_id=bundle.model_id,
        matrix=bundle.matrix,
        regressor_names=bundle.regressor_names,
        design_hash=_design_digest(payload),
        rank=bundle.rank,
        condition_number=bundle.condition_number,
        residual_df=bundle.residual_df,
        diagnostics=bundle.diagnostics,
        model_role=bundle.model_role,
        nonestimable_columns=bundle.nonestimable_columns,
        hash_payload=payload,
    )


class ConditionLabelError(ValueError):
    """An event cannot identify a unique condition regressor."""


def compile_condition_glm(
    timestamps_s: np.ndarray,
    events: Sequence[EventLike],
    *,
    hrf_model: str = "glover",
    drift_order: int = 0,
) -> DesignBundle:
    t = _time_axis(timestamps_s)
    dt = float(np.median(np.diff(t)))
    sfreq = 1 / dt
    hrf = canonical_hrf(sfreq, hrf_model)
    cols: list[np.ndarray] = []
    names: list[str] = []
    selected = [e for e in events if getattr(e, "event_eligible", True) and not getattr(e, "duplicate_of_window", "")]
    labels = [str(getattr(e, "trial_type", "")) for e in selected]
    if not labels:
        raise ValueError("Condition GLM requires at least one eligible event")
    if any(not label.strip() for label in labels) or len(set(labels)) != len(labels):
        raise ConditionLabelError("Condition GLM requires non-empty, unique trial_type labels")
    for i, e in enumerate(selected, 1):
        stim = stimulus_mass(t, float(e.onset), float(e.duration), dt)
        conv = np.convolve(stim, hrf, mode="full")[: len(t)]
        deriv = np.gradient(conv, dt)
        condition = str(getattr(e, "trial_type", "") or f"condition_{i}")
        cols += [conv, deriv]
        names += [f"{condition}__canonical", f"{condition}__temporal_derivative"]
    x = np.column_stack(cols) if cols else np.empty((len(t), 0))
    drift, drift_names = drift_columns(t, drift_order)
    if drift:
        x = np.column_stack([x, *drift])
        names += drift_names
    x = np.column_stack([x, np.ones(len(t))])
    names.append("constant")
    parameters: dict[str, object] = {
        "basis": "canonical_hrf_with_temporal_derivative",
        "hrf_model": hrf_model,
        "drift_order": drift_order,
    }
    return _bundle(
        "glm_conditions_canonical_td_v1",
        x,
        names,
        {**parameters, "n_events": len(selected)},
        timestamps_s=t,
        events=events,
        design_parameters=parameters,
    )


def compile_post_event_fir(
    timestamps_s: np.ndarray,
    events: Sequence[EventLike],
    *,
    bins: tuple[tuple[float, float], ...] = ((0, 10), (10, 20), (20, 30)),
    drift_order: int = 0,
) -> DesignBundle:
    t = _time_axis(timestamps_s)
    cols = []
    names = []
    selected = [e for e in events if getattr(e, "event_eligible", True) and not getattr(e, "duplicate_of_window", "")]
    for start, stop in bins:
        pooled = np.zeros(len(t))
        for e in selected:
            offset = float(e.onset) + float(e.duration)
            pooled += ((t >= offset + start) & (t < offset + stop)).astype(float)
        cols.append(pooled)
        names.append(f"offset__{start:g}_{stop:g}s")
    x = np.column_stack(cols) if cols else np.empty((len(t), 0))
    drift, drift_names = drift_columns(t, drift_order)
    if drift:
        x = np.column_stack([x, *drift])
        names += drift_names
    x = np.column_stack([x, np.ones(len(t))])
    names.append("constant")
    return _bundle(
        "fir_post_event_0_30_10s_v1",
        x,
        names,
        {"bins": [list(b) for b in bins], "offset_0_30_weights": [1 / 3, 1 / 3, 1 / 3]},
        timestamps_s=t,
        events=events,
        design_parameters={
            "basis": "piecewise_constant_fir",
            "bins": [list(b) for b in bins],
            "drift_order": drift_order,
        },
    )


def compile_event_order_glm(
    timestamps_s: np.ndarray, events: Sequence[EventLike], *, drift_order: int = 0
) -> DesignBundle:
    t = _time_axis(timestamps_s)
    selected = [e for e in events if getattr(e, "event_eligible", True) and not getattr(e, "duplicate_of_window", "")]
    if len(selected) < 2:
        raise ValueError("Event-order GLM requires at least two eligible events")
    numbers = [str(getattr(e, "event_number", "")) for e in selected]
    if all(numbers) and numbers != sorted(numbers, key=lambda value: int(value)):
        raise ValueError("GLM-TREND event_number conflicts with frozen event order")
    cols = []
    names = []
    dt = float(np.median(np.diff(t)))
    stim = np.zeros(len(t))
    for e in selected:
        stim += stimulus_mass(t, e.onset, e.duration, dt)
    hrf = canonical_hrf(1 / dt, "glover")
    main = np.convolve(stim, hrf, mode="full")[: len(t)]
    cols.extend([main, np.gradient(main, dt)])
    names.extend(["events__canonical", "events__temporal_derivative"])
    scores = tuple(float(value) for value in np.linspace(-1.0, 1.0, len(selected)))
    modulation = np.zeros(len(t))
    for idx, e in enumerate(selected):
        pulse = stimulus_mass(t, e.onset, e.duration, dt)
        modulation += pulse * scores[min(idx, len(scores) - 1)]
    mod = np.convolve(modulation, hrf, mode="full")[: len(t)]
    cols.extend([mod, np.gradient(mod, dt)])
    names.extend(["event_order__linear_modulation__canonical", "event_order__linear_modulation__temporal_derivative"])
    x = np.column_stack(cols) if cols else np.empty((len(t), 0))
    drift, drift_names = drift_columns(t, drift_order)
    if drift:
        x = np.column_stack([x, *drift])
        names += drift_names
    x = np.column_stack([x, np.ones(len(t))])
    names.append("constant")
    parameters: dict[str, object] = {
        "basis": "canonical_hrf_with_temporal_derivative",
        "hrf_model": "glover",
        "trend_scores": list(scores),
        "drift_order": drift_order,
    }
    return _bundle(
        "glm_event_order_linear_canonical_td_v1",
        x,
        names,
        parameters,
        timestamps_s=t,
        events=events,
        design_parameters=parameters,
    )
