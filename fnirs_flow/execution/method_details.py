"""Collect small, public method settings at the adapter call boundary."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fnirs_flow.domain.artifacts import ProvenanceRecord
from fnirs_flow.flow.operation_parameters import canonical_operation

# Limit the data crossing the worker boundary to settings reported by the
# built-in adapters. Never copy raw input, participant records or file names.
_SETTINGS = {
    "read_run": "recording_index",
    "optical_density": "nonpositive_policy",
    "compute_qc": "sci_threshold sd_distance_min sd_distance_max min_sci_pass_rate preset",
    "compute_advanced_qc": "sci_threshold cv_threshold snr_threshold",
    "sci_check": "l_freq h_freq threshold",
    "snr_check": "snr_threshold method",
    "cv_check": "cv_threshold",
    "motion_correction": "method wavelet_level threshold_type spline_segments threshold n_components",
    "filtering": "filter_type implementation l_freq h_freq freqs fir_design phase fir_window pad order "
                 "l_trans_bandwidth h_trans_bandwidth filter_length filter_length_samples filter_length_seconds "
                 "design representation",
    "beer_lambert_law": "ppf spectrum",
    "short_channel_regression": "method short_channel_threshold applied n_short_channels n_usable_short n_targets",
    "block_averaging": "baseline_window response_window baseline_correction",
    "build_design_matrix": "hrf_model drift_order high_pass",
    "first_level_glm": "hrf_model requested_hrf_model noise_model nonfinite_policy",
    "roi_output": "aggregation n_rois",
}


def provenance_offset(adapter: Any) -> int:
    record = getattr(adapter, "provenance", None)
    return len(record.all()) if isinstance(record, ProvenanceRecord) else 0


def method_details(
    adapter: Any, offset: int, operation: str, result: Any, parameters: dict[str, Any],
) -> dict[str, Any]:
    """Extract only the current call, including data-dependent overrides."""
    record = getattr(adapter, "provenance", None)
    reader = {k: parameters[k] for k in ("recording_index", "hardware_format")
              if operation == "read_run" and parameters.get(k) is not None}
    if operation in {"graph_theory", "graph_theory_metrics"} and isinstance(result, dict):
        return {k: result[k] for k in ("threshold", "weight_normalization", "n_edges") if k in result}
    if operation == "hb_stimulus_inference" and isinstance(result, dict):
        fields = ("support_mode_used", "score_mode", "short_regression", "min_projection_sd", "max_short_distance_mm")
        return {**{k: result[k] for k in fields if result.get(k) is not None},
                "n_short_regressed": len(result.get("short_references", []))}
    if operation == "mtrenirs_embedding" and isinstance(result, dict):
        return {"normalization": result["normalization"], "checkpoint_sha256": result["checkpoint_sha256"],
                "mtrenirs_revision": result["mtrenirs_revision"], "sfreq": 10, "window_seconds": 10}
    if operation in {"triplet_cofluctuation", "higher_order_connectivity", "edge_centric_connectivity"}:
        raw = parameters.get("_inputs", {}).get("input_data")
        if isinstance(raw, Mapping):
            kind = raw.get("chromophore")
            if kind in ("hbo", "hbr"):
                return {"chromophore": kind}
        if hasattr(raw, "get_channel_types"):
            types = set(raw.get_channel_types())
            if len(types) == 1 and types <= {"hbo", "hbr"}:
                return {"chromophore": types.pop()}
    if not isinstance(record, ProvenanceRecord):
        return reader
    op = canonical_operation(operation)
    settings: dict[str, Any] = reader
    for entry in record.all()[offset:]:
        name = entry["step_id"]
        if name in _SETTINGS and (canonical_operation(name) == op or (
            name == "compute_advanced_qc" and op == "compute_qc"
        )):
            values = entry["parameters"]
            settings.update({k: values[k] for k in _SETTINGS[name].split() if values.get(k) is not None})
    if (op == "filtering" and settings.get("filter_type") in ("bandpass", "lowpass")
            and settings.get("implementation") in ("iir", "scipy_butterworth_sos")):
        # filter_raw calls butter(4, ..., output="sos") and sosfiltfilt for both aliases.
        settings.update(design="butterworth", order=4, representation="sos", phase="zero_sosfiltfilt")
    if op == "read_run" and isinstance(getattr(result, "info", None), Mapping) and result.info.get("sfreq"):
        settings["sampling_rate_hz"] = float(result.info["sfreq"])
    if isinstance(result, dict):
        if op == "build_design_matrix" and "conditions" in result:
            settings["conditions"] = result["conditions"]
        if op == "first_level_glm":
            if "covariance_method" in result:
                settings["covariance_method"] = result["covariance_method"]
            if "n_channels" in result:
                quality = result.get("data_quality") or {}
                dropped = len(quality.get("affected_channel_indices", []))
                excluded = len(quality.get("excluded_channel_indices", []))
                settings.update(included_channels=int(result["n_channels"]), excluded_channels=excluded,
                                nonfinite_channels=dropped, short_channels_excluded=max(0, excluded - dropped))
        if op == "roi_output" and isinstance(result.get("rois"), list):
            rois = result["rois"]
            settings.update(n_rois=len(rois), empty_regions=sum(r.get("n_channels") == 0 for r in rois),
                            averaged_regions=sum(any(k.endswith("_mean") for k in r) for r in rois))
        if op == "estimate_contrast" and isinstance(result.get("contrasts"), list):
            settings["contrasts"] = [
                {key: item[key] for key in ("name", "weights") if key in item}
                for item in result["contrasts"] if isinstance(item, dict)
            ]
            model = parameters.get("glm_result")
            if isinstance(model, dict) and "regressor_names" in model:
                settings["regressor_names"] = model["regressor_names"]
    return settings
