"""Operation aliases and parameter rules shared by Flow authoring and execution."""

from __future__ import annotations

from math import isclose, isfinite
from sys import float_info
from typing import Any

from fnirs_flow.flow.model_parameters import FIXED_MOTION_METHODS, validate_model_parameters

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
    "stratified_channel_qc_audit": ("sci_threshold", "short_channel_max_mm"),
    "cardiac_coupling_report": ("band_low_hz", "band_high_hz", "window_seconds", "step_seconds"),
    "short_channel_pca_design": ("short_channel_threshold", "n_components"),
}

_BAD_CHANNEL_DEFAULTS = {"sci_threshold": 0.8, "cv_threshold": 0.15, "snr_threshold": 2.0}
_REVIEW_FIELDS = {
    "bad_channel_detection": tuple(_BAD_CHANNEL_DEFAULTS),
    "beer_lambert_law": ("ppf",),
    "short_channel_regression": ("short_channel_threshold", "method", "require_short_channels"),
}

_BUILTIN_DEFAULTS: dict[str, dict[str, Any]] = {
    "hb_stimulus_inference": {"durations": [0.0], "hrf_model": "glover", "polarity": "positive",
                              "min_score": 0.5, "min_fraction": 0.5, "min_separation_s": 10.0, "baseline_s": 8.0},
    "beer_lambert_law": {"ppf": 6.0},
    "motion_correction": {"method": "tddr"},
    "filtering": {"l_freq": 0.01, "h_freq": 0.2, "filter_type": "bandpass", "implementation": "fir"},
    "build_design_matrix": {"hrf_model": "glover", "drift_order": 1, "high_pass": 0.01, "drift_model": "polynomial"},
    "first_level_glm": {"hrf_model": "glover", "noise_model": "ols", "nonfinite_policy": "error"},
}


def validate_recording_index(recording_index: int | None) -> None:
    if recording_index is not None and (type(recording_index) is not int or recording_index < 0):
        raise ValueError("recording_index must be a non-negative integer")


def resolve_operation(operation: Any, config: Any, atom_type: Any) -> str:
    """Apply the compiler's precedence to typed atoms and unvalidated input."""
    fallback = config.get("operation", atom_type) if isinstance(config, dict) else atom_type
    return str(operation or fallback)


def canonical_operation(operation_id: str) -> str:
    return OPERATION_ALIASES.get(operation_id, operation_id)


def high_impact_parameter_names(operation: str) -> tuple[str, ...]:
    return _REVIEW_FIELDS.get(operation, _REVIEW_FIELDS.get(canonical_operation(operation), ()))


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


def resolve_builtin_parameters(
    operation: str, configured: dict[str, Any], *, backend_id: str | None = None,
) -> dict[str, Any]:
    """Return the parameters consumed by built-in handlers and recorded in the plan."""
    canonical = canonical_operation(operation)
    if canonical == "filtering" and isinstance(configured.get("parameters"), dict):
        configured = {**configured["parameters"], **{k: v for k, v in configured.items() if k != "parameters"}}
    parameters = {**_BUILTIN_DEFAULTS.get(canonical, {}), **configured}
    validate_model_parameters(operation, configured, backend_id)
    if operation == "bad_channel_detection":
        parameters = {**_BAD_CHANNEL_DEFAULTS, **parameters}
    if canonical == "compute_qc":
        for key in _BAD_CHANNEL_DEFAULTS:
            if key not in parameters:
                continue
            value = parameters[key]
            maximum = 1 if key == "sci_threshold" else float_info.max
            if type(value) not in (int, float) or not 0 <= value <= maximum:
                bounds = "between 0 and 1" if key == "sci_threshold" else "non-negative"
                raise ValueError(f"{key} must be a finite number {bounds}.")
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
    if canonical == "beer_lambert_law":
        ppf = parameters["ppf"]
        factors = list(ppf.values()) if isinstance(ppf, dict) else ppf if isinstance(ppf, list | tuple) else [ppf]
        if not factors:
            raise ValueError("ppf must contain at least one positive factor.")
        for factor in factors:
            _positive_parameter({"ppf": factor}, "ppf")
    elif canonical == "hb_stimulus_inference":
        if parameters.get("score_mode", "paired") not in ("paired", "cbsi"):
            raise ValueError("Choose paired or cbsi for score_mode.")
        if parameters.get("short_regression", "off") not in ("off", "nearest"):
            raise ValueError("Choose off or nearest for short_regression.")
        if "max_short_distance_mm" in parameters:
            parameters["max_short_distance_mm"] = _positive_parameter(parameters, "max_short_distance_mm")
        projection = parameters.get("min_projection_sd", 1.5)
        if type(projection) not in (float, int) or not isfinite(projection) or projection < 0:
            raise ValueError("min_projection_sd must be finite and nonnegative.")
        # Saved graphs without an explicit mode retain their original whole-probe rule.
        if parameters.get("support_mode", "global") not in ("auto", "local", "global"):
            raise ValueError("Choose auto, local or global Hb support_mode.")
        size = parameters.get("neighborhood_size", 5)
        if type(size) not in (int, float) or not isfinite(size) or size < 3 or size != int(size):
            raise ValueError("neighborhood_size must be an integer of at least 3.")
        if "neighborhood_size" in parameters:
            parameters["neighborhood_size"] = int(size)
        if parameters["hrf_model"] not in TASK_HRF_MODELS or parameters["polarity"] not in (
            "negative", "positive", "either"
        ):
            raise ValueError("Invalid Hb inference response model or polarity")
        durations = parameters["durations"]
        if not isinstance(durations, (tuple, list)) or not durations:
            raise ValueError("Supply a list of template durations in seconds")
        numeric_fields = ("min_score", "min_fraction", "min_separation_s", "baseline_s")
        try:
            if any(isinstance(v, bool) for v in (*durations, *(parameters[k] for k in numeric_fields))):
                raise TypeError
            parameters["durations"] = [float(d) for d in durations]
            for name in numeric_fields:
                parameters[name] = float(parameters[name])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Numeric Hb template durations and thresholds required") from exc
        values = [*parameters["durations"], parameters["min_separation_s"], parameters["baseline_s"]]
        if (any(not isfinite(value) or value < 0 for value in values)
                or any(not 0 < parameters[key] <= 1 for key in ("min_score", "min_fraction"))):
            raise ValueError("Invalid Hb inference timing or threshold")
    elif canonical == "kernel_reader":
        order = parameters.get("moment_order", 0)
        if type(order) not in (int, float) or order not in (0, 1, 2):
            raise ValueError("Kernel moment_order must be 0, 1 or 2.")
        if parameters.get("data_type", "time_domain") != "time_domain":
            raise ValueError("Kernel Flow requires time_domain data.")
        parameters["moment_order"] = int(order)
    elif canonical == "stratified_channel_qc_audit":
        parameters["short_channel_max_mm"] = _positive_parameter(configured, "short_channel_max_mm")
        value = configured.get("sci_threshold")
        if value is None or type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError("Set sci_threshold to a number in [0, 1].")
    elif canonical == "cardiac_coupling_report":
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
        if configured.get("method") in ("bandpass", "notch", "lowpass"):
            parameters["filter_type"] = configured.get("filter_type", configured["method"])
        elif "implementation" not in configured and "method" in configured:
            parameters["implementation"] = configured["method"]
        parameters.pop("method", None)
    elif canonical == "motion_correction" and operation in FIXED_MOTION_METHODS:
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
