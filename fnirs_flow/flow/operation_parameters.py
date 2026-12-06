"""Operation aliases and parameter rules shared by Flow authoring and execution."""

from __future__ import annotations

from math import isclose, isfinite
from typing import Any

OPERATION_ALIASES: dict[str, str] = {
    "data_import": "read_run",
    "hardware_import": "read_run",
    "bandpass_filter": "filtering",
    "hpf_lpf_filter": "filtering",
    "mbll_conversion": "beer_lambert_law",
    "signal_quality_check": "compute_qc",
    "snirf_reader": "read_run",
    "optical_density_conversion": "optical_density",
    "qc_metrics": "compute_qc",
    "sci_check": "compute_qc",
    "cv_check": "compute_qc",
    "snr_check": "compute_qc",
    "bad_channel_detection": "compute_qc",
    "tddr": "motion_correction",
    "wavelet": "motion_correction",
    "spline": "motion_correction",
    "ica": "motion_correction",
    "pca": "motion_correction",
    "bandpass": "filtering",
    "notch": "filtering",
    "lowpass": "filtering",
    "mbll": "beer_lambert_law",
    "design_matrix": "build_design_matrix",
    "contrast": "estimate_contrast",
    "block_average": "block_averaging",
    "connectivity_analysis": "pearson",
}

LEGACY_MNE_OLS_SOURCE = "legacy_mne_ar1_label"
SHORT_CHANNEL_THRESHOLD_M = 0.01
SHORT_CHANNEL_METHODS = ("linear", "joint_ols")
TASK_HRF_MODELS = ("glover", "spm")
REQUIRED_ATOM_PARAMETERS = {
    "cardiac_coupling_report": ("band_low_hz", "band_high_hz", "window_seconds", "step_seconds"),
    "short_channel_pca_design": ("short_channel_threshold", "n_components"),
}

_BUILTIN_DEFAULTS: dict[str, dict[str, Any]] = {
    "beer_lambert_law": {"ppf": 6.0},
    "motion_correction": {"method": "tddr"},
    "filtering": {"l_freq": 0.01, "h_freq": 0.2, "filter_type": "bandpass", "implementation": "fir"},
    "build_design_matrix": {"hrf_model": "glover", "drift_order": 1, "high_pass": 0.01, "drift_model": "polynomial"},
    "first_level_glm": {"hrf_model": "glover", "noise_model": "ols", "nonfinite_policy": "error"},
}


def validate_recording_index(recording_index: int | None) -> None:
    if recording_index is not None and (type(recording_index) is not int or recording_index < 0):
        raise ValueError("recording_index must be a non-negative integer")


def canonical_operation(operation_id: str) -> str:
    return OPERATION_ALIASES.get(operation_id, operation_id)


def is_legacy_mne_ar1_label(
    operation: Any, parameters: Any, *, origin: Any, backend_id: Any
) -> bool:
    """Recognize the old built-in MNE label after checking the source version."""
    return (
        operation == "first_level_glm"
        and origin == "builtin"
        and backend_id in (None, "mne_nirs")
        and isinstance(parameters, dict)
        and str(parameters.get("noise_model", "")).strip().casefold() == "ar1"
    )


def _distance(value: Any, field: str, *, scale: float = 1.0) -> float:
    try:
        if isinstance(value, bool):
            raise TypeError
        distance = float(value) * scale
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite distance greater than zero and below one metre.") from exc
    if not isfinite(distance) or not 0 < distance < 1:
        raise ValueError(f"{field} must be a finite distance greater than zero and below one metre.")
    return distance


def resolve_short_channel_parameters(configured: dict[str, Any]) -> dict[str, Any]:
    """Normalize accepted distance fields to metres and validate the method."""
    distances = {
        key: _distance(configured[key], key, scale=scale)
        for key, scale in (("short_channel_threshold", 1.0), ("short_channel_distance_mm", 0.001))
        if key in configured
    }
    threshold = next(iter(distances.values()), SHORT_CHANNEL_THRESHOLD_M)
    if any(not isclose(threshold, value, rel_tol=1e-12) for value in distances.values()):
        raise ValueError("Short-channel distance fields disagree. Keep short_channel_threshold in metres.")

    method = str(configured.get("method", configured.get("regression_type", "linear")))
    if method not in SHORT_CHANNEL_METHODS:
        raise ValueError(f"Unsupported short-channel regression method {method!r}. Select linear or joint_ols.")
    return {
        "short_channel_threshold": threshold,
        "method": method,
        "require_short_channels": configured.get("require_short_channels") is True,
    }


def _positive_parameter(config: dict[str, Any], key: str) -> float:
    try:
        value = config.get(key)
        if value is None or isinstance(value, bool):
            raise TypeError
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Set {key} to an explicit positive number.") from exc
    if not isfinite(number) or number <= 0:
        raise ValueError(f"Set {key} to an explicit positive number.")
    return number


def resolve_builtin_parameters(operation: str, configured: dict[str, Any]) -> dict[str, Any]:
    """Return the parameters consumed by built-in handlers and recorded in the plan."""
    canonical = canonical_operation(operation)
    parameters = {**_BUILTIN_DEFAULTS.get(canonical, {}), **configured}
    if operation == "hardware_import" and parameters.get("hardware_format", "snirf") != "snirf":
        raise ValueError("Hardware import requires a SNIRF export. Native formats use their own readers.")
    if operation == "connectivity_analysis":
        if (
            parameters.get("metric", "correlation") not in ("correlation", "pearson")
            or parameters.get("method", "pearson") != "pearson"
        ):
            raise ValueError(
                "Legacy connectivity_analysis supports Pearson correlation. Select a dedicated Atom for other metrics."
            )
        for key in ("metric", "frequency_band", "fisher_z"):
            parameters.pop(key, None)
    if canonical == "cardiac_coupling_report":
        parameters.update({key: _positive_parameter(configured, key) for key in REQUIRED_ATOM_PARAMETERS[canonical]})
        if parameters["band_low_hz"] >= parameters["band_high_hz"]:
            raise ValueError("The cardiac band's lower edge must be below its upper edge.")
    elif canonical == "short_channel_pca_design":
        threshold = _distance(configured.get("short_channel_threshold"), "short_channel_threshold")
        count = _positive_parameter(configured, "n_components")
        if not count.is_integer():
            raise ValueError("n_components must be a positive integer.")
        parameters.update(short_channel_threshold=threshold, n_components=int(count))
    elif canonical == "short_channel_regression":
        parameters.update(resolve_short_channel_parameters(configured))
        for key in ("threshold", "short_channel_distance_mm", "regression_type"):
            parameters.pop(key, None)
    elif canonical == "filtering":
        if operation in {"bandpass", "notch", "lowpass"}:
            parameters["filter_type"] = operation
        if "implementation" not in configured and "method" in configured:
            parameters["implementation"] = configured["method"]
        parameters.pop("method", None)
    elif canonical == "motion_correction" and operation in {"tddr", "wavelet", "spline", "ica", "pca", "cbsi"}:
        parameters["method"] = operation
    elif canonical in {"build_design_matrix", "first_level_glm"}:
        hrf = str(parameters["hrf_model"] or "glover").strip().lower()
        parameters["hrf_model"] = "glover" if hrf in {"canonical", "canonical_hrf", "default"} else hrf
        if parameters["hrf_model"] not in TASK_HRF_MODELS:
            raise ValueError("The Task GLM supports hrf_model='glover' or 'spm'.")
        if canonical == "first_level_glm":
            noise_model = str(parameters["noise_model"]).strip().casefold()
            if noise_model not in {"ols", "ar1"}:
                raise ValueError("The Task GLM supports noise_model='ols' or 'ar1'.")
            parameters["noise_model"] = noise_model
        if canonical == "build_design_matrix" and parameters["drift_model"] != "polynomial":
            raise ValueError("The Task GLM supports drift_model='polynomial' with a separate high_pass setting.")
    return parameters
