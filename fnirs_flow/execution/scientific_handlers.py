"""Lazy handler registry for the verified scientific operation catalogue."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from fnirs_flow.execution.operation_contracts import CallableOperationHandler, OperationContext, OperationSpec

UNVERIFIED_SCIENTIFIC_OPERATIONS = {
    "kernel_reader": "A native Kernel Flow decoder is required, together with a matching original recording. "
                     "Convert the recording to SNIRF and use the SNIRF reader for the export.",
}

# Each implementation may serve multiple operation IDs with the same observation contract.
_HANDLER_GROUPS: dict[str, dict[str, tuple[str, ...]]] = {
    "scientific_signal_handlers": {
        "bids_import": ("bids_import",),
        "import_recording": ("data_import", "hardware_import"),
        "read_native_recording": ("nirx_reader", "hitachi_reader", "iss_reader", "techen_reader"),
        "extract_events": ("event_extraction",),
        "bandpass": ("bandpass_filter", "hpf_lpf_filter"),
        "detrend_or_spectrum": ("detrending", "alff_falff"),
        "separate_signal": ("signal_separation",),
        "denoise_components": ("pca_denoising", "ica_denoising"),
        "correct_mara": ("mara",),
        "optical_sensitivity": ("sensitivity_analysis",),
        "kalman_filter": ("kalman",),
        "correct_signal": ("cbsi", "cbsi_correction", "rls", "block_rejection", "spline_motion_correction"),
        "regress_nuisance": (
            "short_channel_regression",
            "systemic_physiology_regression",
            "nuisance_regression",
        ),
        "dpf": ("dpf_calculation",),
        "convert_mbll": ("mbll_conversion",),
        "register_mni": ("mni_registration",),
        "spectral_peak": ("peak_spectral_power",),
        "precolor": ("precoloring",),
        "detect_artifacts": ("artifact_detection",),
    },
    "scientific_network_handlers": {
        "wavelet_coherence": ("wtc",),
        "dyad_connectivity": ("inter_brain_connectivity",),
        "network_statistic": ("network_based_statistic",),
        "roi_or_laterality": ("roi_analysis", "laterality_index"),
        "correlate": (
            "pearson",
            "connectivity_analysis",
            "correlation_analysis",
            "resting_connectivity",
        ),
        "phase_locking_value": ("plv",),
        "coherence": ("coherence",),
        "granger": ("granger",),
        "cross_correlation": ("cross_correlation",),
        "graph_metrics": ("graph_theory", "graph_theory_metrics"),
        "cluster_test": ("cluster_permutation_test", "spatiotemporal_cluster_test"),
        "transform_fisher_z": ("fisher_z_transform",),
        "mutual_information": ("mutual_information",),
        "enhance_tfce": ("tfce_enhancement",),
    },
    "scientific_model_handlers": {
        "adapt_domain": ("domain_adaptation",),
        "invert_dcm": ("dcm_fnirs",),
        "fit_spm_group": ("group_glm_nirs_spm",),
        "harmonize_sites": ("combat_harmonization",),
        "classify": (
            "svm",
            "lda",
            "decision_tree",
            "ml_model",
            "classification",
            "cross_validation",
            "subject_wise_cross_validation",
        ),
        "select_features": ("feature_selection",),
        "fit_glm": (
            "logistic_regression",
            "linear_mixed_effects_glm",
            "site_covariate_glm",
            "nuisance_glm",
            "glm_with_drift",
        ),
        "site_diagnostics": ("batch_effect_diagnostics", "site_level_qc", "site_metadata_extraction"),
        "augment_series": ("time_series_augmentation",),
        "interpret_model": ("model_interpretability",),
        "optimize_model": ("hyperparameter_optimization",),
    },
    "scientific_statistics_handlers": {
        "bayes_factor": ("bayes_factor",),
        "correct_p_values": (
            "multiple_comparison_correction",
            "bonferroni_correction",
            "fdr_bh_correction",
            "fdr_by_correction",
        ),
        "effect_size": ("cohens_d", "effect_size_calculation", "eta_squared"),
        "describe_or_test": (
            "feature_extraction",
            "descriptive_statistics",
            "normality_test",
            "levene_test",
            "one_sample_ttest",
            "independent_ttest",
            "paired_ttest",
            "welch_ttest",
            "one_way_anova",
            "repeated_measures_anova",
            "mixed_anova",
            "two_way_anova",
            "wilcoxon_signed_rank",
            "mann_whitney_u",
            "kruskal_wallis",
            "friedman_test",
            "linear_regression",
            "point_biserial_correlation",
        ),
        "permutation_test": ("permutation_test",),
        "compare_groups": ("group_comparison",),
        "games_howell_test": ("post_hoc_games_howell",),
        "tukey_test": ("post_hoc_tukey",),
        "reliability": ("reliability_analysis",),
        "power_analysis": ("power_analysis",),
        "bootstrap_ci": ("bootstrap_confidence_interval",),
    },
    "scientific_reporting_handlers": {
        "write_report": (
            "methods_report_generation",
            "methods_report",
            "reporting_checklist",
            "risk_register",
        ),
    },
}

_HANDLER_ROUTES = {
    operation_id: (module, handler_name)
    for module, handlers in _HANDLER_GROUPS.items()
    for handler_name, operation_ids in handlers.items()
    for operation_id in operation_ids
}
# These catalogue IDs are registered through the built-in adapter instead.
SCIENTIFIC_OPERATIONS = frozenset(_HANDLER_ROUTES) | {"block_average", "signal_quality_check"}


DEEP_LEARNING_OPERATIONS = frozenset(
    {
        "cnn",
        "1d_cnn_classification",
        "2d_cnn_classification",
        "lstm",
        "lstm_classification",
        "gru_classification",
        "bidirectional_lstm_classification",
        "transformer",
        "transformer_classification",
        "temporal_transformer_classification",
        "eegnet_classification",
        "shallow_convnet_classification",
        "cnn_lstm_hybrid_classification",
        "cnn_transformer_hybrid_classification",
        "vae_representation",
        "dl_short_channel_prediction",
        "transfer_learning",
    }
)


def deep_learning_handler_factory(spec: OperationSpec) -> CallableOperationHandler:
    from fnirs_flow.execution.deep_learning_handlers import deep_learning_handler_factory as runtime_factory

    return runtime_factory(spec)


def _execute(operation_id: str, context: OperationContext) -> Any:
    route = _HANDLER_ROUTES.get(operation_id)
    if route is None:
        raise NotImplementedError(f"No scientific implementation registered for {operation_id}")
    module, handler_name = route
    from fnirs_flow.execution.scientific_inputs import ScientificInputs

    execute = getattr(import_module(f"fnirs_flow.execution.{module}"), handler_name)
    return execute(ScientificInputs.bind(operation_id, context))


def generic_handler_factory(spec: OperationSpec) -> CallableOperationHandler:
    return CallableOperationHandler(spec, lambda context: _execute(spec.operation_id, context))
