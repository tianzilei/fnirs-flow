"""Evidence scoring shared by the catalogue contract tests and readiness evaluation."""

from __future__ import annotations

_COMMON_OPERATIONS = frozenset(
    {
        "read_run",
        "dataset_discovery",
        "optical_density",
        "motion_correction",
        "filtering",
        "beer_lambert_law",
        "compute_qc",
        "short_channel_regression",
        "build_design_matrix",
        "estimate_contrast",
        "first_level_glm",
        "channel_output",
        "roi_output",
        "block_averaging",
        "group_summary",
        "package_export",
        "resting_connectivity",
        "pearson",
        "fisher_z_transform",
        "multiple_comparison_correction",
        "fdr_bh_correction",
    }
)
_HIGH_RISK_OPERATIONS = frozenset(
    {
        "coherence",
        "plv",
        "wtc",
        "inter_brain_connectivity",
        "granger",
        "permutation_test",
        "cluster_permutation_test",
        "spatiotemporal_cluster_test",
        "tfce_enhancement",
        "network_based_statistic",
        "bootstrap_confidence_interval",
        "combat_harmonization",
        "subject_wise_cross_validation",
        "cross_validation",
        "hyperparameter_optimization",
        "feature_selection",
        "domain_adaptation",
        "model_interpretability",
        "fdr_by_correction",
        "linear_mixed_effects_glm",
        "group_level_glm",
        "two_way_anova",
        "repeated_measures_anova",
        "peak_spectral_power",
        "alff_falff",
        "mni_registration",
        "resolve_pathlength_factors",
        "dpf_calculation",
        "data_export",
    }
)
WEIGHTS = {
    "discoverability": 15,
    "parameter_contract": 20,
    "reference_result": 30,
    "invalid_input_rejected": 20,
    "traceability": 15,
}

_CATALOG = "test_atom_api_exposes_executable_contract"
_PROCESSED_HB_INTEGRATION = frozenset(
    {
        "frozen_manifest_discovery",
        "read_vendor_processed_hb",
        "ingest_frozen_events",
        "regularize_processed_hb_time",
        "compile_processed_hb_designs",
        "fit_processed_hb_first_level",
        "estimate_full_contrasts",
        "write_processed_hb_derivatives",
    }
)
_SHORT_RESULT = "test_existing_short_channel_reference_and_provenance"
_SHORT_RESULT_CASES = tuple(f"{_SHORT_RESULT}[{method}]" for method in ("linear", "joint_ols"))
_CARDIAC_RESULT = "test_cardiac_coupling_reference_and_artifact"
_PCA_RESULT = "test_pooled_pca_reference_and_dag_input"
_COMPILE = "test_design_operations_and_parameters_survive_compilation"
_NEW_CONTRACT = "test_research_method_requires_parameters_and_carries_ports_and_evidence"
_NATIVE_REFERENCES = {
    "short_channel_regression": (_SHORT_RESULT, "test_short_channel_rejects_unsupported_methods_and_bad_units"),
    "first_level_glm": ("test_glm_equivalence", "test_glm_rejects_unsupported_scientific_options"),
}
_ACQUISITION_INTEGRATED = frozenset(
    {
        "dark_current_correction",
        "intensity_validity_check",
        "select_channels",
        "shimadzu_native_hb",
        "write_snirf",
        "write_nirs_spm",
    }
)
_CASES = {
    "short_channel_regression": {
        "discoverability": (_CATALOG + "[short_channel_regression]",),
        "parameter_contract": ("test_short_channel_method_and_normalized_contract",),
        "reference_result": _SHORT_RESULT_CASES,
        "invalid_input_rejected": ("test_short_channel_rejects_unsupported_methods_and_bad_units",),
        "traceability": _SHORT_RESULT_CASES,
    },
    "first_level_glm": {
        "discoverability": (_CATALOG + "[first_level_glm]",),
        "parameter_contract": (_COMPILE,),
        "reference_result": ("test_glm_equivalence",),
        "invalid_input_rejected": ("test_glm_rejects_unsupported_scientific_options",),
        "traceability": (_COMPILE,),
    },
    "atom_cardiac_coupling_report": {
        "discoverability": (_CATALOG + "[atom_cardiac_coupling_report]",),
        "parameter_contract": (_NEW_CONTRACT + "[cardiac_coupling_report]",),
        "reference_result": (_CARDIAC_RESULT,),
        "invalid_input_rejected": ("test_cardiac_coupling_rejects_nyquist_and_incomplete_pairs",),
        "traceability": (_CARDIAC_RESULT,),
    },
    "atom_short_channel_pca_design": {
        "discoverability": (_CATALOG + "[atom_short_channel_pca_design]",),
        "parameter_contract": (_NEW_CONTRACT + "[short_channel_pca_design]",),
        "reference_result": (_PCA_RESULT,),
        "invalid_input_rejected": ("test_pooled_pca_rejects_unidentifiable_components_and_wrong_design",),
        "traceability": (_PCA_RESULT,),
    },
}

# These tests assert numerical outputs, serialized identities, or rejection paths
# on the same implementation reached by the dedicated/delegated route.
_ROUTE_CASES = {
    "generic_scientific": {
        "techen_reader": ("test_vendor_backend_reference_extended", "test_vendor_backend_rejects_extended"),
    },
    "dedicated_handler": {
        "nirs_spm_spatial_registration_projection": (
            "test_composite_template_execution",
            "test_composite_rejects_head_only_request",
        ),
        "dark_current_correction": ("test_dark_subtraction_does_not_wrap_or_repeat",) * 2,
        "select_channels": ("test_validity_and_pair_selection_preserve_time_and_ids",) * 2,
        "intensity_validity_check": (
            "test_validity_and_pair_selection_preserve_time_and_ids",
            "test_validity_serializes_missing_wavelength_and_rejects_concentrations",
        ),
        "shimadzu_native_hb": (
            "test_local_omm_native_hb_exactly_matches_official_exports",
            "test_native_contract_retains_pathlength_and_rejects_processed_input",
        ),
        "assign_probe_geometry": ("test_pos_units_reference_roles_and_duplicate_optodes",) * 2,
        "brainstorm_digitize_import": ("test_pos_units_reference_roles_and_duplicate_optodes",) * 2,
        "resolve_pathlength_factors": ("test_no_inferred_distance_or_path_factor",) * 2,
        "nirs_spm_spatial_registration": (
            "test_bundled_nfri_matches_saved_matlab_result",
            "test_nfri_insufficient_references",
        ),
        "nirs_spm_anatomical_labeling": (
            "test_boundary_counts_one_based_labels_empty_sphere_and_exports",
            "test_no_implicit_head_conversion_template_or_atlas_fallback",
        ),
        "write_snirf": (
            "test_standard_fiducials_and_optodes_roundtrip",
            "test_invalid_geometry_does_not_create_partial_file",
        ),
        "write_nirs_spm": (
            "test_standard_hb_export_retains_aligned_record_markers",
            "test_export_rejects_stale_record_markers_after_resampling",
        ),
        "read_vendor_processed_hb": (
            "test_vendor_reader_preserves_zero_row_and_maps_chromophores",
            "test_vendor_reader_rejects_non_monotonic_time",
        ),
        "ingest_frozen_events": (
            "test_event_audit_excludes_alias_and_out_of_coverage",
            "test_event_audit_rejects_non_finite_timing",
        ),
        "frozen_manifest_discovery": (
            "test_processed_hb_discover_dry_run_run_golden_path",
            "test_frozen_record_requires_signal_hash",
        ),
        "fit_processed_hb_first_level": (
            "test_ols_matches_statsmodels_reference",
            "test_rank_deficient_design_fails_closed",
        ),
        "estimate_full_contrasts": (
            "test_ols_beta_covariance_and_contrast_are_reconstructable",
            "test_non_finite_or_zero_contrast_weights_fail_closed",
        ),
        "compile_processed_hb_designs": (
            "test_frozen_designs_are_full_rank_and_do_not_duplicate_post5_alias",
            "test_authoritative_contrast_table_rejects_unknown_or_missing_models",
        ),
        "write_processed_hb_derivatives": ("test_processed_hb_discover_dry_run_run_golden_path", ""),
        "omm_reader": ("test_local_omm_native_hb_exactly_matches_official_exports", ""),
    },
    "delegated": {
        "study_design": ("test_study_design_compiles_numeric_contrast", "test_study_design_rejects_misaligned_weights"),
        "nirs_spm_surface_projection": (
            "test_nirsspm_surface_against_published_mesh_and_formula",
            "test_projection_stage_rejection",
        ),
        "dataset_discovery": (
            "test_discover_binds_each_acquisition_to_its_events",
            "test_discover_rejects_multiple_applicable_events_at_one_level",
        ),
        "localization_projection_import": (
            "test_registration_json_and_native_mat_import_preserve_identity",
            "test_mat_import_rejects_overwriting_saved_identity",
        ),
        "package_export": (
            "test_export_package_success",
            "test_export_rejects_snapshot_or_attempt_that_does_not_match_compiled_flow",
        ),
        "data_export": ("test_project_export_template_execution", "test_project_export_rejects_bad_contract"),
        "participant_table_input": (
            "test_participant_table_read_validate_and_artifacts",
            "test_participant_table_rejects_unsupported_suffix",
        ),
        "participant_metadata_validate": ("test_participant_table_read_validate_and_artifacts", ""),
        "group_design_matrix": ("test_group_design_matrix_two_sample", ""),
        "group_summary": ("test_compute_group_averages_repeated_runs_within_subject", ""),
        "fnirs_filename_inventory": (
            "test_inventory_fnirs_filenames_is_recursive_non_destructive_and_deterministic",
            "",
        ),
        "nirs_spm_header_inspection": ("test_inspect_nirs_spm_headers_redacts_subject_id_by_default", ""),
        "probe_layout_split": ("test_split_probe_layout_csv_handles_channel_prefix_before_source_prefix", ""),
        "group_level_glm": ("test_fit_group_glm_f_contrast", "test_group_glm_rejects_feature_specific_rank_deficiency"),
    },
}


def score_atom(
    template_id: str,
    outcomes: dict[str, str],
    *,
    candidate: bool,
    baseline: frozenset[str],
    operation: str = "",
    canonical: str = "",
    route: str = "",
    backend: str | None = None,
    blocked_reason: str | None = None,
) -> dict:
    """Report partial coverage and require each tested dimension to qualify."""
    tests = dict(_CASES.get(template_id, {}))
    authored = template_id in baseline
    integration = None
    if authored:
        integration = f"test_verified_template_execution[{template_id}]"
        for prefix in (
            "scored",
            "cedalion",
            "delegated",
            "project",
            "group_model",
            "dedicated",
            "remaining",
            "remaining_delegated",
            "project_export",
            "unblocked",
            "resolved",
            "extended_vendor",
            "composite",
            "adaptation",
            "spm_inference",
            "prepared_dcm",
        ):
            candidate_case = f"test_{prefix}_template_execution[{template_id}]"
            if candidate_case in outcomes:
                integration = candidate_case
                break
        if template_id in _ACQUISITION_INTEGRATED:
            integration = "test_compiled_acquisition_dag_runs_without_loading_mne"
        if template_id in _PROCESSED_HB_INTEGRATION:
            integration = "test_processed_hb_discover_dry_run_run_golden_path"
        if template_id in {"assign_probe_geometry", "resolve_pathlength_factors"}:
            integration = "test_compiled_standard_dag_resolves_geometry_and_pathlength_fan_in"
        if template_id in {"nirs_spm_spatial_registration", "nirs_spm_anatomical_labeling"}:
            integration = "test_compiled_registration_to_labeling_runs_in_python[direct-False]"
        if template_id == "localization_projection_import":
            integration = "test_group_executor_resolves_relative_mat_mapping"
        tests.update(
            {
                "parameter_contract": (f"test_atom_instance_and_execution_contract[{template_id}]",),
                "traceability": (f"test_atom_manifest_and_template_identity[{template_id}]", integration),
            }
        )
        engines = {
            "native_adapter": (
                ("cedalion_runtime",)
                if backend == "cedalion"
                else ("native_runtime",)
                if backend in (None, "mne_nirs")
                else ()
            ),
            "generic_scientific": (
                "priority_runtime",
                "additional_science",
                "generic_runtime",
                "vendor_backend",
                "unblocked_runtime",
                "resolved_runtime",
                "adaptation_runtime",
                "spm_inference_runtime",
                "prepared_dcm_runtime",
            )
            if backend in (None, "mne_nirs")
            else (),
            "dedicated_handler": ("dedicated_runtime",),
            "delegated": ("delegated_runtime",),
            "deep_learning": ("model_runtime", "adaptation_runtime"),
        }
        for name, suffix in (("reference_result", "reference"), ("invalid_input_rejected", "rejects")):
            for prefix in engines.get(route, ()):
                case = f"test_{prefix}_{suffix}[{operation}]"
                if case in outcomes:
                    tests[name] = (case,)
                    break
        route_cases = _ROUTE_CASES.get(route, {}).get(operation, ("", ""))
        if route == "native_adapter" and backend in (None, "mne_nirs"):
            route_cases = _NATIVE_REFERENCES.get(canonical, route_cases)
        for dimension, base in zip(
            ("reference_result", "invalid_input_rejected"),
            route_cases,
            strict=True,
        ):
            if base and dimension not in tests:
                tests[dimension] = tuple(
                    sorted(case for case in outcomes if case == base or case.startswith(base + "["))
                ) or (base,)
    dimensions = {}
    earned = coverage = 0
    for name, weight in WEIGHTS.items():
        evidence = tests.get(name, ())
        if name == "discoverability":
            evidence = ("test_catalogue_inventory_and_ui_contracts", *evidence)
        statuses = [outcomes.get(case, "unmeasured") for case in evidence]
        if "failed" in statuses:
            status = "failed"
        elif statuses and all(status == "passed" for status in statuses):
            status = "passed"
            earned += weight
        else:
            status = "unmeasured"
        if status != "unmeasured":
            coverage += weight
        dimensions[name] = {"status": status, "weight": weight, "cases": list(evidence)}
    tested_failure = any(item["status"] == "failed" for item in dimensions.values())
    has_operation_validation = all(
        dimensions[name]["status"] == "passed" for name in ("reference_result", "invalid_input_rejected")
    )
    priority = (
        "common"
        if canonical in _COMMON_OPERATIONS
        else "high_risk"
        if operation in _HIGH_RISK_OPERATIONS or route == "deep_learning" or blocked_reason
        else "standard"
    )
    status = (
        "failed"
        if tested_failure
        else "blocked"
        if blocked_reason
        else "evidence_candidate"
        if candidate
        else "qualified"
        if coverage == 100
        else "operation_verified"
        if has_operation_validation
        else "partially_measured"
        if coverage > 15
        else "unmeasured"
    )
    return {
        "template_id": template_id,
        "operation": operation,
        "execution_route": route,
        "backend": backend,
        "priority": priority,
        "baseline_unverified": authored,
        "score": earned if coverage == 100 and not candidate and not blocked_reason else None,
        "earned_weight": earned,
        "measured_weight": coverage,
        "status": status,
        "blocked_reason": blocked_reason,
        "unmeasured_dimensions": [name for name, item in dimensions.items() if item["status"] == "unmeasured"],
        "scope_rejection": (
            outcomes.get(f"test_atom_rejects_wrong_execution_scope[{template_id}]") if authored else None
        ),
        "authored_manifest_identity": (
            outcomes.get(f"test_atom_manifest_and_template_identity[{template_id}]") if authored else None
        ),
        "template_execution": {
            "case": integration,
            "status": outcomes.get(integration, "unmeasured"),
        }
        if integration
        else None,
        "dimensions": dimensions,
    }
