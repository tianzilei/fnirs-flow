"""Resolve native and imported preprocessing parameters for external exports."""

import json
import math
import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any


def positive_integer(value: Any, name: str) -> int:
    """Validate the exact token before a float conversion can erase its fraction."""
    try:
        if isinstance(value, str) and "_" in value:
            raise ValueError(f"Invalid {name} literal")
        size = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if not size.is_finite() or not 0 < size <= 2**53 - 1 or size != size.to_integral_value():
        raise ValueError(f"{name} must be a positive, exactly representable integer")
    return int(size)


def spline_frame_size(value: Any) -> int:
    return positive_integer(value, "FrameSize")


def pipeline_number(value: Any) -> float:
    """Reject non-numbers, overflow and conversion of a nonzero setting to zero."""
    if isinstance(value, str) and "_" in value:
        raise ValueError(f"Invalid pipeline number: {value}")
    try:
        exact = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid pipeline number: {value}") from exc
    number = float(exact)
    if not math.isfinite(number) or (number == 0 and not exact.is_zero()):
        raise ValueError(f"Pipeline number outside finite floating-point range: {value}")
    return number


def pipeline_json(text: str, *, normalize: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> Any:
    """Decode external pipeline settings without repeated keys or float range loss."""
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate pipeline parameter: {key}")
            result[key] = value
        return normalize(result) if normalize else result

    def convert(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: spline_frame_size(v) if key == "FrameSize" else convert(v) for key, v in value.items()}
        if isinstance(value, list):
            return [convert(item) for item in value]
        if isinstance(value, Decimal):
            return pipeline_number(value)
        return value

    try:
        return convert(json.loads(text, object_pairs_hook=unique, parse_float=Decimal, parse_constant=Decimal))
    except InvalidOperation as exc:
        raise ValueError("Unrepresentable decimal in pipeline") from exc


def script_code(text: str, *, comment_markers: str) -> str:
    """Mask literals and line comments while retaining original source offsets."""
    tokens = r"""'(?:\\.|''|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|""" + f"[{re.escape(comment_markers)}].*"
    return re.sub(tokens, lambda match: " " * len(match[0]), text)


def pathlength_factors(value: Any) -> list[float]:
    """Preserve wavelength order, with two wavelengths for the scalar shorthand."""
    values = value if isinstance(value, (list, tuple)) else (value, value)
    if not values or any(isinstance(v, bool) for v in values):
        raise ValueError("Expected positive numeric ppf/DPF values")
    factors = [pipeline_number(v) for v in values]
    if any(v <= 0 for v in factors):
        raise ValueError("Expected finite positive ppf/DPF values")
    return factors


def block_range(params: dict[str, Any]) -> list[float]:
    """A single tRange represents two adjoining intervals split at zero."""
    def pair(key: str, default: list[float]) -> list[float]:
        raw = params.get(key, default)
        if not isinstance(raw, (list, tuple)) or len(raw) != 2 or any(isinstance(v, bool) for v in raw):
            raise ValueError(f"{key} must contain exactly two values")
        lo, hi = map(pipeline_number, raw)
        if lo >= hi:
            raise ValueError(f"{key} must have increasing finite boundaries")
        return [lo, hi]

    start, end = pair("tRange", [-5., 20.])
    baseline = pair("baseline_window", [start, 0.])
    response = pair("response_window", [0., end])
    result = [baseline[0], response[1]]
    if baseline[1] != 0 or response[0] != 0 or ("tRange" in params and [start, end] != result):
        raise ValueError("Cannot represent the configured baseline and response with a single tRange")
    return result


def export_parameters(atom: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    kind = str(atom.get("atom_type") or atom.get("type", ""))
    if kind == "filtering":
        kind = "bandpass_filter"
    config = atom.get("config", {})
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError(f"{kind} config must be an object")
    params = config.copy()
    imported = params.pop("parameters", {})
    if not isinstance(imported, dict):
        raise ValueError(f"{kind} config.parameters must be an object")
    for key, value in imported.items():
        if key in params and params[key] != value:
            raise ValueError(f"Conflicting {kind} values in config.{key} and config.parameters.{key}")
        params[key] = value
    aliases = (("l_freq", "hpf"), ("h_freq", "lpf"), ("order", "Order"), ("weight", "Weight"),
               ("sci_threshold", "sciThresh"), ("spline_segments", "FrameSize"), ("n_components", "SVDCut"))
    for key, alias in aliases:
        if params.get(key) is not None and params.get(alias) is not None and params[key] != params[alias]:
            raise ValueError(f"Conflicting {kind} values for {key} and {alias}")
    if kind == "beer_lambert_law" and params.get("ppf") is not None and params.get("DPF") is not None:
        if pathlength_factors(params["ppf"]) != pathlength_factors(params["DPF"]):
            raise ValueError("Conflicting ppf and DPF values")
    return kind, params
