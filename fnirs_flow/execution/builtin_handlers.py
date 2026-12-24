"""Built-in run-scope operation handlers.

Scientific adapter calls live here so the orchestrator schedules operations
without owning an operation-specific ``if/elif`` dispatch table.
"""

from __future__ import annotations

from typing import Any

from fnirs_flow.execution.operation_contracts import (
    OperationContext,
    OperationHandler,
    OperationSpec,
    canonical_operation,
)
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters, resolve_short_channel_parameters


def _public_params(params: dict[str, Any], *, exclude: set[str] | None = None) -> dict[str, Any]:
    excluded = set(exclude or set())
    return {key: value for key, value in params.items() if not key.startswith("_") and key not in excluded}


def read_recording(adapter: Any, filepath: Any, parameters: dict[str, Any]) -> Any:
    """Use the bound recording path and enforce the backend's record selection contract."""
    if parameters.get("hardware_format", "snirf") != "snirf":
        raise ValueError("Hardware import requires a SNIRF export. Native formats use their own readers.")
    reader = adapter.read_run
    recording_index = parameters.get("recording_index")
    if recording_index is None:
        return reader(filepath)
    from inspect import Parameter, signature

    from fnirs_flow.flow.operation_parameters import validate_recording_index

    validate_recording_index(recording_index)
    supported = signature(reader).parameters
    if "recording_index" not in supported and not any(
        parameter.kind == Parameter.VAR_KEYWORD for parameter in supported.values()
    ):
        raise ValueError("This backend does not support recording_index")
    return reader(filepath, recording_index=recording_index)


class BuiltinOperationHandler(OperationHandler):
    """Execute one registered built-in operation against its selected adapter."""

    def __init__(self, spec: OperationSpec) -> None:
        self.spec = spec

    def execute(self, context: OperationContext) -> Any:
        operation = canonical_operation(self.spec.operation_id)
        handler = getattr(self, f"_execute_{operation}", None)
        if handler is None:
            raise ValueError(f"Operation has no built-in handler: {self.spec.operation_id}")
        return handler(context)

    @staticmethod
    def _execute_read_run(context: OperationContext) -> Any:
        filepath = context.parameters.get("filepath") or context.parameters.get("path") or context.raw
        if filepath is None:
            raise ValueError("read_run requires 'filepath' or 'path'")
        return read_recording(context.adapter, filepath, context.parameters)

    @staticmethod
    def _execute_optical_density(context: OperationContext) -> Any:
        from fnirs_flow.acquisition.signals import OpticalSignal, to_mne
        inputs = context.parameters.get("_inputs", {})
        source = inputs.get("raw_data", inputs.get("input_data", context.raw))
        if isinstance(source, OpticalSignal):
            if "cedalion" in getattr(context.adapter, "versions", {}):
                raise ValueError("ACQUISITION_BACKEND_UNSUPPORTED: this optical adapter requires MNE")
            source = to_mne(source, context.parameters.get("_inputs", {}).get("geometry"))
        kwargs: dict[str, Any] = {}
        if "cedalion" in getattr(context.adapter, "versions", {}):
            kwargs["nonpositive_policy"] = context.parameters.get("nonpositive_policy", "nan")
        return context.adapter.to_optical_density(source, **kwargs)

    def _execute_compute_qc(self, context: OperationContext) -> Any:
        params = context.parameters
        declared = str(params.get("_declared_operation") or self.spec.operation_id)

        def call(source: Any) -> Any:
            if declared == "sci_check":
                return context.adapter.compute_sci_qc(
                    source,
                    l_freq=params.get("l_freq", 0.7),
                    h_freq=params.get("h_freq", 1.5),
                    threshold=params.get("threshold", 0.8),
                )
            if declared == "cv_check":
                return context.adapter.compute_cv_qc(
                    source,
                    cv_threshold=params.get("cv_threshold", 0.15),
                )
            if declared == "snr_check":
                return context.adapter.compute_snr_qc(
                    source,
                    snr_threshold=params.get("snr_threshold", 2.0),
                    method=params.get("method", "spectral_power_ratio"),
                )
            if declared == "bad_channel_detection":
                if set(source.get_channel_types()) != {"fnirs_cw_amplitude"}:
                    raise ValueError("Bad-channel detection requires raw continuous-wave intensity.")
                od = context.adapter.to_optical_density(source)
                report = context.adapter.compute_advanced_qc(
                    source,
                    sci_threshold=params.get("sci_threshold", 0.8),
                    cv_threshold=params.get("cv_threshold", 0.15),
                    snr_threshold=params.get("snr_threshold", 2.0),
                    od=od,
                )
                mask = report["bad_channel_mask"]
                od.info["bads"] = [name for name, bad in zip(od.ch_names, mask, strict=True) if bad]
                return {"od_clean": od, "bad_channel_mask": mask, "qc_report": report}
            return context.adapter.compute_qc(
                source,
                sci_threshold=params.get("sci_threshold", params.get("threshold", 0.8)),
                sd_distance_min=params.get("sd_distance_min", 0.01),
                sd_distance_max=params.get("sd_distance_max", 0.08),
                min_sci_pass_rate=params.get("min_sci_pass_rate"),
                preset=params.get("preset"),
            )

        try:
            return call(context.raw)
        except RuntimeError as exc:
            if "must operate on optical density data" not in str(exc):
                raise
            return call(context.adapter.to_optical_density(context.raw))

    def _execute_motion_correction(self, context: OperationContext) -> Any:
        declared = str(context.parameters.get("_declared_operation") or self.spec.operation_id)
        params = resolve_builtin_parameters(declared, context.parameters)
        if declared == "ica":
            params["return_components"] = True
        return context.adapter.apply_motion_correction(
            context.raw,
            method=params["method"],
            **_public_params(params, exclude={"method"}),
        )

    def _execute_filtering(self, context: OperationContext) -> Any:
        declared = str(context.parameters.get("_declared_operation") or self.spec.operation_id)
        params = resolve_builtin_parameters(declared, context.parameters)
        return context.adapter.apply_filter(context.raw, **_public_params(params))

    @staticmethod
    def _execute_short_channel_regression(context: OperationContext) -> Any:
        params = resolve_short_channel_parameters(context.parameters)
        if not params["require_short_channels"]:
            del params["require_short_channels"]
        return context.adapter.apply_short_channel_regression(context.raw, **params)

    @staticmethod
    def _execute_beer_lambert_law(context: OperationContext) -> Any:
        inputs = context.parameters.get("_inputs", {})
        acquisition = getattr(context.raw, "_fnirs_flow_acquisition", None)
        if acquisition is not None:
            from fnirs_flow.acquisition.mbll import geometry_distances

            geometry = inputs.get("geometry") or acquisition.get("geometry")
            factors = inputs.get("pathlength")
            if geometry is None or factors is None:
                raise ValueError("EXPLICIT_OPTICAL_MODEL_REQUIRED: bind geometry and pathlength inputs")
            distances = geometry_distances(context.raw, acquisition, geometry)
            mapping = {row["name"]: row for row in acquisition["mapping"]}
            if factors.get("model") == "scholkmann_wolf_frontal" and (distances <= .025).any():
                raise ValueError("DPF_MODEL_DISTANCE: this model requires source-detector separation above 25 mm")
            by_wave = dict(zip(factors["wavelengths_nm"], factors["values"], strict=True))
            waves = sorted({row["wavelength"] for row in mapping.values()})
            if set(by_wave) != set(waves):
                raise ValueError("MBLL_PATH_FACTOR_WAVELENGTH_MISMATCH")
            result = context.adapter.to_haemoglobin(
                context.raw, ppf=tuple(by_wave[wave] for wave in waves),
                sd_distances=distances)
            result._fnirs_flow_acquisition = {
                **getattr(result, "_fnirs_flow_acquisition", acquisition), "geometry": geometry, "pathlength": factors}
            return result
        # Lightweight test/dry-run adapters may intentionally expose no
        # backend methods. Preserve the declarative numeric fallback there;
        # real MNE/Cedalion adapters always take the native path below.
        if not hasattr(context.adapter, "to_haemoglobin"):
            import numpy as np

            data = np.asarray(context.raw, dtype=float)
            if data.ndim != 2:
                raise ValueError("mbll_conversion requires wavelength/channel by observation data")
            ppf = np.asarray(context.parameters.get("ppf", context.parameters.get("pathlength_cm", 6.0)), dtype=float)
            if ppf.ndim:
                if ppf.shape != (data.shape[0],):
                    raise ValueError("Expected one pathlength factor per wavelength")
                ppf = ppf[:, None]
            coeff = np.asarray(context.parameters.get("extinction_coefficients", [1.486, 2.526]), dtype=float)
            if coeff.size != data.shape[0]:
                coeff = np.resize(coeff, data.shape[0])
            return data / np.maximum(coeff[:, None] * ppf, np.finfo(float).eps)
        kwargs: dict[str, Any] = {"ppf": context.parameters.get("ppf", 6.0)}
        if "cedalion" in getattr(context.adapter, "versions", {}):
            kwargs["spectrum"] = context.parameters.get("spectrum", "prahl")
        return context.adapter.to_haemoglobin(context.raw, **kwargs)

    @staticmethod
    def _execute_block_averaging(context: OperationContext) -> Any:
        events = context.parameters.get("_inputs", {}).get("events", context.parameters.get("events"))
        return context.adapter.block_averaging(
            context.raw,
            baseline_window=context.parameters.get("baseline_window", [-5, 0]),
            response_window=context.parameters.get("response_window", [0, 20]),
            baseline_correction=context.parameters.get("baseline_correction", "mean"),
            events=events,
        )

    @staticmethod
    def _execute_hb_stimulus_inference(context: OperationContext) -> Any:
        params = resolve_builtin_parameters("hb_stimulus_inference", context.parameters)
        hb = params.get("_inputs", {}).get("haemoglobin")
        if hb is None:
            raise ValueError("Connect haemoglobin to Hb Stimulus Inference.")
        return context.adapter.hb_stimulus_inference(
            hb, atom_id=context.parameters.get("_atom_id"),
            **{key: params[key] for key in ("durations", "hrf_model", "polarity", "min_score",
                                              "min_fraction", "min_separation_s", "baseline_s", "pairs",
                                              "support_mode", "neighborhood_size", "score_mode", "min_projection_sd",
                                              "short_regression", "max_short_distance_mm")
                   if key in params}
        )

    @staticmethod
    def _execute_cardiac_coupling_report(context: OperationContext) -> Any:
        params = resolve_builtin_parameters("cardiac_coupling_report", context.parameters)
        optical_density = params.get("_inputs", {}).get("od_data")
        if optical_density is None:
            raise ValueError("Connect an optical-density input to the cardiac coupling report.")
        return context.adapter.cardiac_coupling_report(
            optical_density,
            band_low_hz=params["band_low_hz"], band_high_hz=params["band_high_hz"],
            window_seconds=params["window_seconds"], step_seconds=params["step_seconds"],
        )

    @staticmethod
    def _execute_short_channel_pca_design(context: OperationContext) -> Any:
        params = resolve_builtin_parameters("short_channel_pca_design", context.parameters)
        haemoglobin = params.get("_inputs", {}).get("haemoglobin")
        design = params.get("design_matrix")
        if haemoglobin is None or design is None:
            raise ValueError("Connect aligned haemoglobin and a base design to the short-channel PCA atom.")
        return context.adapter.short_channel_pca_design(
            haemoglobin, design,
            short_channel_threshold=params["short_channel_threshold"], n_components=params["n_components"],
        )

    @staticmethod
    def _execute_build_design_matrix(context: OperationContext) -> Any:
        params = resolve_builtin_parameters("build_design_matrix", context.parameters)
        events = params.get("events")
        if events is None:
            raise ValueError(
                "build_design_matrix requires 'events' in params. Provide MNE events array or events TSV path."
            )
        return context.adapter.build_design_matrix(
            context.raw,
            events=events,
            event_id=params.get("event_id", {}),
            hrf_model=context.service._normalize_hrf_model(params["hrf_model"]),
            drift_order=params["drift_order"],
            high_pass=params["high_pass"],
        )

    @staticmethod
    def _execute_first_level_glm(context: OperationContext) -> Any:
        design_matrix = context.parameters.get("design_matrix")
        if design_matrix is None:
            raise ValueError("first_level_glm requires 'design_matrix' in params. Run build_design_matrix first.")
        params = resolve_builtin_parameters("first_level_glm", context.parameters)
        kwargs = {
            "hrf_model": context.service._normalize_hrf_model(params["hrf_model"]),
            "noise_model": params["noise_model"],
        }
        if params["nonfinite_policy"] != "error":
            kwargs["nonfinite_policy"] = params["nonfinite_policy"]
        inputs = context.parameters.get("_inputs", {})
        if "qc_exclusions" in inputs:
            from fnirs_flow.adapters.mne_nirs_analysis import qc_exclusion_indices

            excluded = qc_exclusion_indices(context.raw, inputs["qc_exclusions"])
            design_matrix = {**design_matrix, "qc_excluded_indices": excluded}
        return context.adapter.fit_first_level_glm(context.raw, design_matrix, **kwargs)

    @staticmethod
    def _execute_estimate_contrast(context: OperationContext) -> Any:
        glm_result = context.parameters.get("glm_result")
        if glm_result is None:
            raise ValueError("estimate_contrast requires 'glm_result' in params. Run first_level_glm first.")
        contrasts = context.service._normalize_contrasts(context.parameters.get("contrasts", []), glm_result)
        return context.adapter.estimate_contrast(glm_result, contrasts)

    @staticmethod
    def _execute_channel_output(context: OperationContext) -> Any:
        contrast_result = context.parameters.get("contrast_result")
        if contrast_result is None:
            raise ValueError("channel_output requires 'contrast_result' in params. Run estimate_contrast first.")
        return context.adapter.channel_output(contrast_result)

    @staticmethod
    def _execute_roi_output(context: OperationContext) -> Any:
        channel_results = context.parameters.get("channel_results")
        if (contrast_result := context.parameters.get("contrast_result")) is not None:
            from fnirs_flow.adapters.mne_nirs_analysis import channel_output

            channel_results = channel_output(contrast_result)
        if channel_results is None:
            raise ValueError("roi_output requires 'channel_results' in params. Run channel_output first.")
        return context.adapter.roi_output(
            channel_results,
            atlas=context.parameters.get("atlas", "mni"),
            roi_mapping=context.parameters.get("roi_mapping"),
            aggregation=context.parameters.get("aggregation", "mean"),
        )


def builtin_handler_factory(spec: OperationSpec) -> OperationHandler:
    return BuiltinOperationHandler(spec)
