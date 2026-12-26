"""Shared restrictions for AI-proposed MethodAtom parameter changes."""

from __future__ import annotations

import json
import re
from math import isfinite
from typing import Any, TypeGuard

from fnirs_flow.flow.operation_parameters import (
    canonical_operation,
    high_impact_parameter_names,
    resolve_builtin_parameters,
)
from fnirs_flow.registry.node_library import MethodAtomTemplate

_EXCLUDED_PARAMETER = re.compile(
    r"(^|_)(id|uri|url|path|file|folder|dir|directory|root|script|code|"
    r"command|backend|trust|plugin|csv|tsv|snirf)(_|$)"
)

MAX_CONFIRMATION_ITEMS = 128
MAX_CONFIRMATION_ITEM_LENGTH = 1024

_AI_NUMERIC_LIMITS = {
    "ppf": {"exclusive_minimum": 0, "maximum": 20, "unit": "dimensionless"},
    "sci_threshold": {"minimum": 0, "maximum": 1, "unit": "correlation"},
    "cv_threshold": {"minimum": 0, "maximum": 1, "unit": "ratio"},
    "snr_threshold": {"minimum": 0, "maximum": 10_000, "unit": "power ratio"},
    "short_channel_threshold": {"exclusive_minimum": 0, "maximum": 0.03, "unit": "m"},
}
FILTER_CUTOFFS = frozenset({"l_freq", "h_freq", "low_hz", "high_hz"})


def populate_parameter_reviews(
    flow: dict[str, Any], *, previous_configs: dict[str, dict[str, Any]] | None = None, refresh: bool = False,
) -> None:
    """Add the server's parameter confirmation items to a pending draft."""
    generation = (flow.get("metadata") or {}).get("ai_generation")
    if not isinstance(generation, dict):
        return
    required = generation.get("requires_user_confirmation", [])
    recorded = generation.get("parameter_review_items")
    if recorded is not None and previous_configs is None and not refresh:
        generation["requires_user_confirmation"] = list(dict.fromkeys([*required, *recorded]))
        return

    items = []
    for atom in flow.get("flow_atoms", []):
        config = atom.get("config") or {}
        operation = str(atom.get("operation") or config.get("operation", atom.get("atom_type", "")))
        mandatory = high_impact_parameter_names(operation)
        previous = (previous_configs or {}).get(atom["id"], config)
        changes = {key for key in config if key in previous and config[key] != previous[key]}
        if not mandatory and not changes:
            continue
        try:
            values = {**config, **resolve_builtin_parameters(operation, config)}
        except ValueError:
            # Keep invalid saved values visible. Normal Flow validation blocks application.
            values = config
        for key in dict.fromkeys([*mandatory, *sorted(changes)]):
            value = json.dumps(values.get(key), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            unit = " m" if key == "short_channel_threshold" else ""
            item = f"Confirm {atom['id']}.{key} = {value}{unit}"
            if key in changes:
                old = json.dumps(previous[key], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                item += f" (was {old}{unit})"
            items.append(item)
        if atom.get("readiness_status") != "blocked":
            atom["readiness_status"] = "needs_attention"
    confirmations = list(dict.fromkeys([*(item for item in required if item not in (recorded or [])), *items]))
    if len(confirmations) > MAX_CONFIRMATION_ITEMS or any(
        len(item) > MAX_CONFIRMATION_ITEM_LENGTH for item in confirmations
    ):
        raise ValueError("The parameter changes exceed the draft confirmation limits.")
    generation["parameter_review_items"] = items
    generation["requires_user_confirmation"] = confirmations


def _number(value: Any) -> TypeGuard[int | float]:
    return (
        (type(value) is int and abs(value) <= 2**53 - 1)
        or (type(value) is float and isfinite(value))
    )


def _choices_for(template: MethodAtomTemplate, name: str, spec: dict[str, Any]) -> list[Any]:
    return [
        value for value in (template.parameter_options.get(name) or spec.get("enum") or [])
        if (type(value) is str and len(value) <= 120) or _number(value) or type(value) is bool
    ]


def _in_bounds(value: int | float, spec: dict[str, Any]) -> bool:
    return (spec["minimum"] is None or value >= spec["minimum"]) and (
        spec["maximum"] is None or value <= spec["maximum"]
    ) and (
        spec.get("exclusive_minimum") is None or value > spec["exclusive_minimum"]
    ) and (
        spec.get("exclusive_maximum") is None or value < spec["exclusive_maximum"]
    )


def matches_parameter(value: Any, spec: dict[str, Any]) -> bool:
    choices = spec["choices"]
    if choices:
        if _number(value) and not _in_bounds(value, spec):
            return False
        return any(type(value) is type(choice) and value == choice for choice in choices) or (
            _number(value) and any(_number(choice) and value == choice for choice in choices)
        )
    kind = spec["type"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "number-list":
        return isinstance(value, list) and 0 < len(value) <= 32 and all(
            _number(item) and _in_bounds(item, spec) for item in value
        )
    if not _number(value):
        return False
    if kind == "integer" and value != int(value):
        return False
    return _in_bounds(value, spec)


def parameter_context(template: MethodAtomTemplate, values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    fields = {}
    for name, value in values.items():
        if name not in template.default_config or _EXCLUDED_PARAMETER.search(name.lower()):
            continue
        spec = template.parameter_specs.get(name, {})
        if spec.get("control") == "path" or spec.get("read_only") or spec.get("editable") is False:
            continue
        choices = _choices_for(template, name, spec)
        kind = spec.get("type")
        if not choices and kind not in {"boolean", "number", "integer", "number-list"}:
            continue
        bounds = spec.get("range")
        if isinstance(bounds, (list, tuple)) and len(bounds) == 2:
            low, high = bounds
        else:
            bounds = bounds if isinstance(bounds, dict) else spec
            low, high = bounds.get("minimum", bounds.get("min")), bounds.get("maximum", bounds.get("max"))
        field = {
            "type": kind, "choices": choices,
            "minimum": low if _number(low) else None, "maximum": high if _number(high) else None,
            "description": str(spec.get("description", ""))[:300],
            "unit": str(spec.get("unit") or ("Hz" if name in FILTER_CUTOFFS else "")),
        }
        for limit in ("exclusive_minimum", "exclusive_maximum"):
            if _number(spec.get(limit)):
                field[limit] = spec[limit]
        # Intersect the draft limits with the template. Local templates can be stricter.
        for bound, value_limit in _AI_NUMERIC_LIMITS.get(name, {}).items():
            existing = field.get(bound)
            if _number(existing) and _number(value_limit):
                field[bound] = max(existing, value_limit) if "minimum" in bound else min(existing, value_limit)
            else:
                field[bound] = value_limit
        fields[name] = {**field, "current": value if matches_parameter(value, field) else None}
    return fields


def validate_parameter_patch(
    operation: str,
    current: dict[str, Any],
    fields: dict[str, dict[str, Any]],
    patch: dict[str, Any],
    *,
    sampling_rate_hz: float | None = None,
) -> list[str]:
    if not patch:
        return []
    for name, value in patch.items():
        if name not in fields or not matches_parameter(value, fields[name]):
            raise ValueError(f"The suggestion violates the Atom parameter contract for {name!r}.")
    if {"freqs", "notch_widths"} & patch.keys() and canonical_operation(operation) == "filtering":
        if "freqs" in patch:
            if not _number(sampling_rate_hz) or sampling_rate_hz <= 0:
                raise ValueError("Provide a positive measured sampling rate before suggesting notch frequencies.")
            if not patch["freqs"] or any(not 0 < freq < sampling_rate_hz / 2 for freq in patch["freqs"]):
                raise ValueError("Notch frequencies must be positive and below half the supplied sampling rate.")
        if "notch_widths" in patch:
            width = patch["notch_widths"]
            widths = width if isinstance(width, list) else [width]
            if not widths or any(not _number(item) or item <= 0 for item in widths):
                raise ValueError("Notch widths must be positive.")
        frequencies = patch.get("freqs", current.get("freqs"))
        configured_widths = patch.get("notch_widths", current.get("notch_widths"))
        if isinstance(configured_widths, list) and isinstance(frequencies, list) and (
            len(configured_widths) not in {1, len(frequencies)}
        ):
            raise ValueError("Specify one notch width or one per frequency.")
    resolved = resolve_builtin_parameters(operation, {**current, **patch})
    if canonical_operation(operation) != "filtering" or not FILTER_CUTOFFS & patch.keys():
        return []
    low = resolved.get("low_hz", resolved.get("l_freq"))
    high = resolved.get("high_hz", resolved.get("h_freq"))
    if resolved.get("filter_type") == "bandpass" and _number(low) and _number(high) and not 0 < low < high:
        raise ValueError("The lower bandpass cutoff must be positive and below the upper cutoff.")
    if not _number(sampling_rate_hz) or sampling_rate_hz <= 0:
        raise ValueError("Provide the measured sampling rate before suggesting frequency cutoffs.")
    if any(_number(value) and value >= sampling_rate_hz / 2 for value in (low, high)):
        raise ValueError("Frequency cutoffs must be below half the supplied sampling rate.")
    return []
