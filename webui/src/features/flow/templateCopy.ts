import type { AtomTemplate } from '../../api/client';

type DisplayTemplate = AtomTemplate & { webui_managed?: boolean };

// Presentation only. Keep the registered template and its serialized blueprint intact.
const names: Record<string, string> = {
  atom_mbll_conversion: 'MBLL conversion',
  atom_first_level_glm: 'First-level GLM',
  atom_short_channel_regression: 'Short-channel regression',
  participant_metadata_validate: 'Participant metadata validation',
};

const descriptions: Record<string, string> = {
  omm_reader: 'Read an OMM acquisition and its companion files to recover measurements and event timing.',
  dark_current_correction: 'Use dark measurements to correct the intensity signal for detector background.',
  intensity_validity_check: 'Check intensity measurements for invalid values before optical density conversion.',
  select_channels: 'Use the channel selection to keep or exclude optical measurement pairs.',
  brainstorm_digitize_import: 'Read digitized points from Brainstorm files with their units and coordinate frame.',
  assign_probe_geometry: 'Use optode coordinates and reference points to locate channels and derive probe geometry.',
  nirs_spm_spatial_registration: 'Register measured probe positions to a reference space for spatial analysis.',
  nirs_spm_anatomical_labeling: 'Use registered positions and the selected atlases to assign anatomical labels to channels.',
  resolve_pathlength_factors: 'Select or calculate optical pathlength factors for the configured wavelengths.',
  shimadzu_native_hb: 'Reproduce hemoglobin changes from Shimadzu measurements using the instrument conventions.',
  write_snirf: 'Write intensity measurements to SNIRF with the selected auxiliary signals and events.',
  write_nirs_spm: 'Export hemoglobin time series in the selected classic NIRS-SPM formats.',
  ingest_frozen_window_set: 'Load predefined analysis windows and preserve their boundaries for feature extraction.',
  join_channel_annotation_table: 'Match channel annotations to the corresponding measurements for downstream analysis.',
  evaluate_processed_hb_window_qc: 'Check each hemoglobin window against the sample coverage and artifact duration limits.',
  aggregate_window_modality_availability: 'Summarize usable channels by modality and window using the minimum channel fraction.',
  extract_processed_hb_channel_window_features: 'Calculate the selected features for each channel within each analysis window.',
  freeze_processed_hb_feature_artifacts: 'Record a fixed set of hemoglobin features and its approval status for later modeling.',
  write_processed_hb_ml_derivatives: 'Write derived hemoglobin features and associated records for machine learning.',
  nested_grouped_regression: 'Evaluate regression with separate inner and outer folds while keeping each group together.',
  validate_information_boundary: 'Check whether information crosses the specified training and evaluation boundaries.',
  run_continuous_vas_models: 'Compare the configured regression models for continuous visual analog scale (VAS) scores.',
  atom_data_import: 'Read the source recordings and organize measurements and metadata for the analysis.',
  atom_optical_density: 'Convert measured light intensity into changes in optical density.',
  atom_bandpass_filter: 'Keep signal frequencies between the lower and upper cutoffs.',
  atom_short_channel_regression: 'Use short-channel signals as regressors to account for superficial signal changes.',
  atom_mbll_conversion: 'Use the modified Beer–Lambert law (MBLL) to estimate hemoglobin changes from optical density.',
  atom_signal_qc: 'Assess recording quality and flag channels that do not meet the selected criteria.',
  atom_first_level_glm: 'Fit a general linear model (GLM) to a recording to estimate task effects.',
  atom_resting_connectivity: 'Estimate associations between signals recorded at rest.',
  atom_ml_feature_extraction: 'Calculate signal features for use as model inputs.',
  atom_ml_classification: 'Use the selected classifier to predict class labels from input features.',
  atom_methods_report: 'Summarize the analysis steps and their settings for the methods report.',
};

export function templateTitle(template: DisplayTemplate) {
  if (template.webui_managed) return template.display_name;
  return Object.prototype.hasOwnProperty.call(names, template.id)
    ? names[template.id] : template.display_name || template.atom_type;
}

export function templateDescription(template: DisplayTemplate) {
  const text = template.description?.trim();
  if (text && text !== template.display_name && text !== 'Consolidated reusable atom from literature synthesis') return text;
  return !template.webui_managed && Object.prototype.hasOwnProperty.call(descriptions, template.id)
    ? descriptions[template.id] : text;
}

export function templateLabels(templates: DisplayTemplate[]) {
  const counts = new Map<string, number>();
  for (const template of templates) {
    const key = templateTitle(template).toLowerCase();
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return new Map(templates.map((template) => {
    const title = templateTitle(template);
    if (counts.get(title.toLowerCase()) === 1) return [template.id, title];
    const source = template.origin === 'builtin' ? 'built-in'
      : template.origin === 'evidence_derived' ? 'literature-derived' : 'custom';
    return [template.id, `${title} (${source} · ${template.id})`];
  }));
}
