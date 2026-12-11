"""Shared restrictions for AI-proposed MethodAtom parameter changes."""

from __future__ import annotations

import re
from math import isfinite
from typing import Any

from fnirs_flow.flow.operation_parameters import canonical_operation, resolve_builtin_parameters
from fnirs_flow.registry.node_library import MethodAtomTemplate

_EXCLUDED_PARAMETER = re.compile(
    r"(^|_)(id|uri|url|path|file|folder|dir|directory|root|script|code|"
    r"command|backend|trust|plugin|csv|tsv|snirf)(_|$)"
)


def _number(value: Any) -> bool:
    return (
        (type(value) is int and abs(value) <= 2**53 - 1)
        or (type(value) is float and isfinite(value))
    )


def _choices_for(template: MethodAtomTemplate, name: str, spec: dict[str, Any]) -> list[Any]:
    return [
        value for value in (template.parameter_options.get(name) or spec.get("enum") or [])
        if (type(value) is str and len(value) <= 120) or _number(value) or type(value) is bool
    ]


def matches_parameter(value: Any, spec: dict[str, Any]) -> bool:
    choices = spec["choices"]
    if choices:
        return any(type(value) is type(choice) and value == choice for choice in choices) or (
            _number(value) and any(_number(choice) and value == choice for choice in choices)
        )
    kind = spec["type"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "number-list":
        return isinstance(value, list) and 0 < len(value) <= 32 and all(_number(item) for item in value)
    if not _number(value):
        return False
    if kind == "integer" and value != int(value):
        return False
    return (spec["minimum"] is None or value >= spec["minimum"]) and (
        spec["maximum"] is None or value <= spec["maximum"]
    )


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
        }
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
    resolved = resolve_builtin_parameters(operation, {**current, **patch})
    if canonical_operation(operation) != "filtering" or not {"l_freq", "h_freq", "low_hz", "high_hz"} & patch.keys():
        return []
    low = resolved.get("low_hz", resolved.get("l_freq"))
    high = resolved.get("high_hz", resolved.get("h_freq"))
    if resolved.get("filter_type") == "bandpass" and _number(low) and _number(high) and not 0 < low < high:
        raise ValueError("The lower bandpass cutoff must be positive and below the upper cutoff.")
    if sampling_rate_hz is None:
        return ["Check these cutoffs against half the measured sampling rate before running the Flow."]
    if any(_number(value) and value >= sampling_rate_hz / 2 for value in (low, high)):
        raise ValueError("Frequency cutoffs must be below half the supplied sampling rate.")
    return []
