"""Homer3 export adapter: converts fnirs-flow preprocessing chains to Homer3 process config.

This adapter does NOT run Homer3. It exports the fnirs-flow pipeline
as a Homer3-compatible process configuration for external reproducibility.

Only canonical Homer3 parameter names are written.  Each atom type has an
explicit parameter mapper that consumes fnirs-flow parameter names (and, for
backwards compatibility, already-canonical Homer3 names).  Parameters that
have no Homer3 equivalent are recorded in ``unmapped_params`` and reported as
warnings instead of being passed through silently: passing fnirs-flow names to
Homer3 makes Homer3 ignore the real values and fall back to its own defaults.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class Homer3ProcessStep(BaseModel):
    """A single step in a Homer3 process stream."""

    name: str
    func: str
    params: dict[str, Any] = Field(default_factory=dict)


class Homer3ProcessConfig(BaseModel):
    """Homer3 process stream configuration.

    ``warnings`` and ``unmapped_params`` make parameter loss auditable.  A
    mapped step never contains a fnirs-flow parameter name: any value that
    could not be expressed with a Homer3 name is listed here rather than
    silently ignored by Homer3.
    """

    process_type: str = "preprocessing"
    steps: list[Homer3ProcessStep] = Field(default_factory=list)
    unmapped_atoms: list[str] = Field(default_factory=list)
    unmapped_params: dict[str, list[str]] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


# A mapper receives the atom's fnirs-flow parameters and returns
# ``(canonical_homer3_params, unconsumed_parameter_names, warnings)``.
Homer3ParamMapper = Callable[
    [dict[str, Any]],
    tuple[dict[str, Any], list[str], list[str]],
]


def _unconsumed(flow_params: dict[str, Any], consumed: set[str]) -> list[str]:
    """Return the input keys the mapper did not consume, in stable order."""
    return sorted(str(key) for key in flow_params if key not in consumed)


def _map_optical_density_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map optical-density parameters.

    ``hmrR_Intensity2OD`` takes no tunable parameters, so descriptive
    fnirs-flow fields are surfaced instead of being sent to Homer3.
    """
    return {}, _unconsumed(flow_params, set()), []


def _map_bandpass_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map bandpass filter parameters to ``hmrR_BandpassFilt`` names.

    ``l_freq``/``h_freq`` become ``hpf``/``lpf``.  Homer3's filter is a
    second-order IIR design, so FIR-specific fnirs-flow options are reported
    as unmapped rather than silently mislabelled.
    """
    params: dict[str, Any] = {"lpf": 0.2, "hpf": 0.01, "Order": 2}
    consumed: set[str] = set()
    # Canonical Homer3 aliases are accepted for compatibility with callers
    # that already pass Homer3-style parameters.
    for key, target in (("h_freq", "lpf"), ("lpf", "lpf"), ("l_freq", "hpf"), ("hpf", "hpf")):
        if key in flow_params and flow_params[key] is not None:
            params[target] = flow_params[key]
            consumed.add(key)
    for key in ("Order", "order"):
        if key in flow_params and flow_params[key] is not None:
            params["Order"] = flow_params[key]
            consumed.add(key)
    if flow_params.get("method") in {"bandpass", "iir", "fir"}:
        consumed.add("method")
    return params, _unconsumed(flow_params, consumed), []


def _map_notch_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map notch filter parameters.

    Homer3 is driven with the ``-1/-1`` disabled-bandpass convention used by
    the fnirs-flow mapping; line-noise frequencies have no Homer3 parameter.
    """
    params: dict[str, Any] = {"lpf": -1, "hpf": -1, "Order": 2}
    consumed: set[str] = set()
    for key in ("lpf", "hpf", "Order", "order"):
        if key in flow_params and flow_params[key] is not None:
            params["Order" if key.lower() == "order" else key] = flow_params[key]
            consumed.add(key)
    for key in ("method", "implementation"):
        if key in flow_params:
            consumed.add(key)
    return params, _unconsumed(flow_params, consumed), []


def _map_tddr_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map TDDR parameters; ``hmrR_MotionCorrectTD`` exposes no tuning knobs."""
    consumed = {"method"}
    return {}, _unconsumed(flow_params, consumed), []


def _map_wavelet_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map wavelet motion-correction parameters."""
    params: dict[str, Any] = {"iqr": 1.5}
    consumed: set[str] = set()
    for key in ("threshold", "iqr"):
        if key in flow_params and flow_params[key] is not None:
            params["iqr"] = flow_params[key]
            consumed.add(key)
    if flow_params.get("method") in {"wavelet", None}:
        consumed.add("method")
    return params, _unconsumed(flow_params, consumed), []


def _map_spline_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map spline motion-correction parameters."""
    params: dict[str, Any] = {"p": 0.99, "FrameSize": 10, "Weight": 5}
    consumed: set[str] = set()
    for key, target in (
        ("threshold", "p"),
        ("p", "p"),
        ("spline_segments", "FrameSize"),
        ("FrameSize", "FrameSize"),
        ("weight", "Weight"),
        ("Weight", "Weight"),
    ):
        if key in flow_params and flow_params[key] is not None:
            params[target] = flow_params[key]
            consumed.add(key)
    if flow_params.get("method") == "spline":
        consumed.add("method")
    return params, _unconsumed(flow_params, consumed), []


def _map_pca_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map PCA motion-correction parameters."""
    params: dict[str, Any] = {"SVDCut": 1.0}
    consumed: set[str] = set()
    for key in ("n_components", "SVDCut"):
        if key in flow_params and flow_params[key] is not None:
            params["SVDCut"] = flow_params[key]
            consumed.add(key)
    if flow_params.get("method") == "pca":
        consumed.add("method")
    return params, _unconsumed(flow_params, consumed), []


def _map_cbsi_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map CBSI motion-correction parameters."""
    params: dict[str, Any] = {"alpha": 0.7}
    consumed: set[str] = set()
    if flow_params.get("alpha") is not None:
        params["alpha"] = flow_params["alpha"]
        consumed.add("alpha")
    if flow_params.get("method") == "cbsi":
        consumed.add("method")
    return params, _unconsumed(flow_params, consumed), []


def _map_bll_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map Beer-Lambert law parameters.

    Homer3 expects one DPF per wavelength.  fnirs-flow carries a single
    partial-pathlength factor, so it is expanded to both entries and the loss
    of per-wavelength specificity is reported explicitly.
    """
    params: dict[str, Any] = {"DPF": [6.0, 6.0]}
    consumed: set[str] = set()
    warnings: list[str] = []
    if flow_params.get("ppf") is not None:
        ppf = float(flow_params["ppf"])
        params["DPF"] = [ppf, ppf]
        consumed.add("ppf")
        warnings.append(
            "LOSSY_PARAMETER_MAPPING: ppf mapped to DPF=[ppf, ppf]; "
            "Homer3's DPF is per-wavelength and fnirs-flow stores a single factor"
        )
    if "DPF" in flow_params and flow_params["DPF"] is not None:
        params["DPF"] = flow_params["DPF"]
        consumed.add("DPF")
    return params, _unconsumed(flow_params, consumed), warnings


def _map_sci_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map scalp-coupling-index parameters."""
    params: dict[str, Any] = {"sciThresh": 0.8}
    consumed: set[str] = set()
    for key in ("sci_threshold", "sciThresh"):
        if key in flow_params and flow_params[key] is not None:
            params["sciThresh"] = flow_params[key]
            consumed.add(key)
    return params, _unconsumed(flow_params, consumed), []


def _map_short_channel_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map short-channel regression parameters.

    ``hmrR_StatAvg`` has no short-channel regression parameters, so the
    regression options are reported as unmapped.
    """
    consumed: set[str] = set()
    if flow_params.get("method") in {"linear", "ols"}:
        consumed.add("method")
    return {}, _unconsumed(flow_params, consumed), []


def _map_block_avg_params(flow_params: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """Map block-averaging windows to Homer3's ``tRange``."""
    params: dict[str, Any] = {"tRange": [-5, 20]}
    consumed: set[str] = set()
    baseline = flow_params.get("baseline_window")
    response = flow_params.get("response_window")
    if isinstance(baseline, (list, tuple)) and isinstance(response, (list, tuple)):
        if len(baseline) != 2 or len(response) != 2:
            raise ValueError(
                "baseline_window and response_window must contain exactly two values to be exported as Homer3 tRange"
            )
        params["tRange"] = [float(baseline[0]), float(response[1])]
        consumed.update({"baseline_window", "response_window"})
    if "tRange" in flow_params and flow_params["tRange"] is not None:
        params["tRange"] = flow_params["tRange"]
        consumed.add("tRange")
    if flow_params.get("baseline_correction") in {"mean", "none"}:
        consumed.add("baseline_correction")
    return params, _unconsumed(flow_params, consumed), []


# Mapping from fnirs-flow atom_type to Homer3 function name and parameters
ATOM_TO_HOMER3: dict[str, dict[str, Any]] = {
    "optical_density": {
        "func": "hmrR_Intensity2OD",
        "params": {},
        "param_mapper": "_map_optical_density_params",
    },
    "bandpass_filter": {
        "func": "hmrR_BandpassFilt",
        # Defaults follow fnirs-flow's bandpass defaults (l_freq=0.01,
        # h_freq=0.2); the previous lpf=0.5 default misrepresented a default
        # fnirs-flow flow by a factor of 2.5.
        "params": {"lpf": 0.2, "hpf": 0.01, "Order": 2},
        "param_mapper": "_map_bandpass_params",
    },
    "notch_filter": {
        "func": "hmrR_BandpassFilt",
        "params": {"lpf": -1, "hpf": -1, "Order": 2},
        "param_mapper": "_map_notch_params",
    },
    "tddr_motion": {
        "func": "hmrR_MotionCorrectTD",
        "params": {},
        "param_mapper": "_map_tddr_params",
    },
    "wavelet_motion_correction": {
        "func": "hmrR_MotionCorrectWavelet",
        "params": {"iqr": 1.5},
        "param_mapper": "_map_wavelet_params",
    },
    "spline_motion_correction": {
        "func": "hmrR_MotionCorrectSpline",
        "params": {"p": 0.99, "FrameSize": 10, "Weight": 5},
        "param_mapper": "_map_spline_params",
    },
    "pca_motion_correction": {
        "func": "hmrR_MotionCorrectPCA",
        "params": {"SVDCut": 1.0},
        "param_mapper": "_map_pca_params",
    },
    "ica_motion_correction": {
        # ICA is not a standard Homer3 function - will be unmapped
        "func": None,
        "params": {},
    },
    "cbsi_motion_correction": {
        "func": "hmrR_MotionCorrectCBSI",
        "params": {"alpha": 0.7},
        "param_mapper": "_map_cbsi_params",
    },
    "beer_lambert_law": {
        "func": "hmrR_OD2Conc",
        "params": {"DPF": [6.0, 6.0]},
        "param_mapper": "_map_bll_params",
    },
    "scalp_coupling_index": {
        "func": "hmrR_Sci",
        "params": {"sciThresh": 0.8},
        "param_mapper": "_map_sci_params",
    },
    "short_channel_regression": {
        "func": "hmrR_StatAvg",
        "params": {},
        "param_mapper": "_map_short_channel_params",
    },
    "block_averaging": {
        "func": "hmrR_BlockAvg",
        "params": {"tRange": [-5, 20]},
        "param_mapper": "_map_block_avg_params",
    },
}

HOMER3_PARAM_MAPPERS: dict[str, Homer3ParamMapper] = {
    "_map_optical_density_params": _map_optical_density_params,
    "_map_bandpass_params": _map_bandpass_params,
    "_map_notch_params": _map_notch_params,
    "_map_tddr_params": _map_tddr_params,
    "_map_wavelet_params": _map_wavelet_params,
    "_map_spline_params": _map_spline_params,
    "_map_pca_params": _map_pca_params,
    "_map_cbsi_params": _map_cbsi_params,
    "_map_bll_params": _map_bll_params,
    "_map_sci_params": _map_sci_params,
    "_map_short_channel_params": _map_short_channel_params,
    "_map_block_avg_params": _map_block_avg_params,
}


def _map_atom_params(
    atom_type: str,
    mapping: dict[str, Any],
    flow_params: dict[str, Any],
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Apply the atom's parameter mapper and merge its canonical defaults."""
    mapper_name = mapping.get("param_mapper")
    mapper = HOMER3_PARAM_MAPPERS.get(str(mapper_name)) if mapper_name else None
    if mapper is None:
        raise ValueError(
            f"Homer3 mapping for atom type {atom_type!r} has no parameter mapper; "
            "refusing to pass fnirs-flow parameter names through to Homer3"
        )
    mapped, unconsumed, mapper_warnings = mapper(flow_params)
    defaults = mapping.get("params", {})
    return {**defaults, **mapped}, unconsumed, list(mapper_warnings)


def convert_flow_to_homer3(
    flow_atoms: list[dict[str, Any]],
) -> Homer3ProcessConfig:
    """Convert a list of fnirs-flow atoms to a Homer3 process config.

    Parameters are translated to canonical Homer3 names by per-atom mappers.
    Values without a Homer3 equivalent are listed in
    :attr:`Homer3ProcessConfig.unmapped_params` and described in
    :attr:`Homer3ProcessConfig.warnings`; they are never written under a
    fnirs-flow name where Homer3 would ignore them.

    Args:
        flow_atoms: List of atom dicts with 'atom_type' or 'type' field

    Returns:
        Homer3ProcessConfig with mapped steps, unmapped atoms/parameters and
        explicit warnings for lossy or unsupported parameter mappings.

    Raises:
        ValueError: If a parameter mapper is missing or a window parameter
            cannot be represented.
    """
    config = Homer3ProcessConfig()

    for atom in flow_atoms:
        atom_type = str(atom.get("atom_type") or atom.get("type", ""))
        params = (atom.get("config") or {}).get("parameters") or {}

        mapping = ATOM_TO_HOMER3.get(atom_type)
        if mapping is None or mapping["func"] is None:
            config.unmapped_atoms.append(atom_type)
            continue

        homer3_params, unconsumed, mapper_warnings = _map_atom_params(atom_type, mapping, params)
        if unconsumed:
            config.unmapped_params[atom_type] = unconsumed
            config.warnings.append(
                f"UNMAPPED_PARAMETERS: {atom_type}: {', '.join(unconsumed)} "
                "(no Homer3 equivalent; values were not exported)"
            )
        config.warnings.extend(f"{atom_type}: {warning}" for warning in mapper_warnings)

        homer3_step = Homer3ProcessStep(
            name=atom_type,
            func=mapping["func"],
            params=homer3_params,
        )
        config.steps.append(homer3_step)

    return config


def write_homer3_config(
    config: Homer3ProcessConfig,
    outdir: Path,
) -> Path:
    """Write Homer3 process config to JSON file."""
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / "homer3_process_config.json"
    path.write_text(json.dumps(config.model_dump(), indent=2), encoding="utf-8")
    return path


def write_homer3_mapping_report(
    config: Homer3ProcessConfig,
    outdir: Path,
) -> Path:
    """Write a mapping report showing which atoms/parameters could be mapped."""
    lines = [
        "# Homer3 Mapping Report",
        "",
        f"**Total atoms:** {len(config.steps) + len(config.unmapped_atoms)}",
        f"**Mapped:** {len(config.steps)}",
        f"**Unmapped atoms:** {len(config.unmapped_atoms)}",
        "",
    ]

    if config.steps:
        lines.append("## Mapped Steps")
        lines.append("")
        lines.append("| Atom Type | Homer3 Function | Homer3 Parameters |")
        lines.append("|-----------|----------------|-------------------|")
        for step in config.steps:
            params_text = ", ".join(f"{key}={value}" for key, value in step.params.items()) or "-"
            lines.append(f"| {step.name} | `{step.func}` | {params_text} |")
        lines.append("")

    if config.unmapped_params:
        lines.append("## Unmapped Parameters")
        lines.append("")
        lines.append("These fnirs-flow parameters have no canonical Homer3 equivalent and were not exported:")
        lines.append("")
        for atom_type, keys in config.unmapped_params.items():
            lines.append(f"- `{atom_type}`: {', '.join(f'`{key}`' for key in keys)}")
        lines.append("")

    if config.warnings:
        lines.append("## Warnings")
        lines.append("")
        for warning in config.warnings:
            lines.append(f"- {warning}")
        lines.append("")

    if config.unmapped_atoms:
        lines.append("## Unmapped Atoms")
        lines.append("")
        lines.append("These atoms have no Homer3 equivalent and would need manual implementation:")
        lines.append("")
        for atom in config.unmapped_atoms:
            lines.append(f"- `{atom}`")
        lines.append("")

    path = outdir / "homer3_mapping_report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
