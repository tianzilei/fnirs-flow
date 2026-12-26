"""Evidence-backed configuration manager for fnirs-flow.

Loads and manages parameter presets derived from literature extraction.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from fnirs_flow.registry.acquisition_presets import (
    BUILTIN_ACQUISITION_PRESETS,
    get_builtin_acquisition_preset,
)
from fnirs_flow.registry.scenarios import ScenarioRegistry

PRESET_FILENAME = "evidence_backed_presets.json"
DEFAULT_CONFIG_DIR = Path(__file__).parent.parent.parent / "configs"

# PresetLibrary and the evidence-backed JSON historically used different IDs for
# the same device profile. Normalize the preset-library IDs before lookup so a
# known device cannot silently fall through to the generic defaults.
DEVICE_ID_ALIASES: dict[str, str] = {
    "standard_cw_fnirs_defaults": "standard_cw_fnirs",
    "nirx_nirscout_defaults": "nirx_nirscout",
    "nirx_nirsport_defaults": "nirx_nirsport",
    "hitachi_etg4000_defaults": "hitachi_etg4000",
    "shimadzu_omm_defaults": "shimadzu_omm",
}

# Analysis presets exist for task GLM and resting connectivity. Scenarios that
# share the same model parameters are mapped explicitly instead of falling
# through to an implicit "everything is a task GLM" branch.
ANALYSIS_PRESET_BY_SCENARIO: dict[str, str] = {
    "task": "task_glm",
    "multi_site": "task_glm",
    "machine_learning": "task_glm",
    "real_world": "task_glm",
    "resting_state": "resting_connectivity",
    "hyperscanning": "resting_connectivity",
}


class AcquisitionConfig(BaseModel, allow_inf_nan=False):
    """Acquisition configuration derived from literature."""

    device_brand_model: str = ""
    wavelengths_nm: list[int] = Field(default_factory=lambda: [760, 850])
    source_detector_distance_mm: int | None = 30
    short_channel_distance_mm: int | None = 8
    sampling_rate_hz: float = Field(default=10.0, gt=0)
    # Shimadzu OMM metadata.  These fields are deliberately separate from
    # ``wavelengths_nm``: the values shown in the OMM AnalysisInfo "Applied
    # Voltage" table are source drive voltages, not optical wavelengths.
    applied_voltage: list[float] = Field(default_factory=list)
    amp_gain: list[str] = Field(default_factory=list)
    collection_interval_ms: float | None = None
    get_data_time_ms: float | None = None
    average: int | None = None
    data_format: str = ""
    condition_file: str = ""
    protocol: str = ""
    measurement_mode: str = ""
    gain_change: str = ""
    task_change: bool | None = None
    hb_calculation_formula_id: str = ""
    hb_calculation_coefficients: dict[str, Any] = Field(default_factory=dict)


class PreprocessingConfig(BaseModel, allow_inf_nan=False):
    """Preprocessing configuration derived from literature."""

    sequence: list[str] = Field(
        default_factory=lambda: [
            "optical_density",
            "bandpass_filter",
            "motion_correction",
            "beer_lambert_law",
        ]
    )
    filter_l_freq: float = Field(default=0.01, ge=0)
    filter_h_freq: float = 0.2
    filter_method: str = "fir"
    motion_correction_method: str = "tddr"
    motion_correction_params: dict[str, Any] = Field(default_factory=dict)
    short_channel_regression: bool = False
    short_channel_threshold: float = 0.01

    @model_validator(mode="after")
    def validate_band(self) -> PreprocessingConfig:
        if self.filter_h_freq <= self.filter_l_freq:
            raise ValueError("Filter frequencies must be strictly increasing")
        return self


class QCConfig(BaseModel, allow_inf_nan=False):
    """QC configuration derived from literature."""

    sci_threshold: float = Field(default=0.8, ge=-1, le=1)
    cv_threshold: float = Field(default=0.15, ge=0)
    snr_threshold: float = 2.0
    sd_distance_min_mm: float = Field(default=10.0, ge=0)
    sd_distance_max_mm: float = 50.0
    max_bad_channel_percentage: float = Field(default=30.0, ge=0, le=100)

    @model_validator(mode="after")
    def validate_distances(self) -> QCConfig:
        if self.sd_distance_max_mm < self.sd_distance_min_mm:
            raise ValueError("Maximum distance cannot be less than minimum distance")
        return self


class AnalysisConfig(BaseModel, allow_inf_nan=False):
    """Analysis configuration derived from literature."""

    scenario: str = "task"
    hrf_model: str = "canonical"
    drift_model: str = "polynomial"
    drift_order: int = 3
    connectivity_method: str = "pearson"
    fisher_z_transform: bool = True
    frequency_band: list[float] = Field(default_factory=lambda: [0.01, 0.1])
    multiple_comparison_method: str = "fdr"
    multiple_comparison_alpha: float = Field(default=0.05, gt=0, lt=1)

    @model_validator(mode="after")
    def validate_band(self) -> AnalysisConfig:
        if len(self.frequency_band) != 2 or not 0 <= self.frequency_band[0] < self.frequency_band[1]:
            raise ValueError("Analysis frequency band requires two increasing nonnegative frequencies")
        return self


class MLConfig(BaseModel):
    """ML configuration with leakage prevention."""

    split_strategy: str = "subject_wise"
    cv_scheme: str = "leave_one_out"
    cv_folds: int = Field(default=5, ge=2, strict=True)
    nested_cv: bool = True
    preprocessing_in_fold: bool = True
    validation_unit: str = "subject"
    model_type: str = "svm"
    features: list[str] = Field(
        default_factory=lambda: [
            "mean",
            "std",
            "variance",
            "skewness",
            "kurtosis",
            "connectivity",
            "correlation",
            "entropy",
        ]
    )
    prohibited_strategies: list[str] = Field(default_factory=lambda: ["random_trial_split", "random_window_split"])


class EvidenceBackedConfig(BaseModel):
    """Complete evidence-backed configuration."""

    acquisition: AcquisitionConfig = Field(default_factory=AcquisitionConfig)
    preprocessing: PreprocessingConfig = Field(default_factory=PreprocessingConfig)
    qc: QCConfig = Field(default_factory=QCConfig)
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    ml: MLConfig = Field(default_factory=MLConfig)


class ConfigManager:
    """Manages evidence-backed configurations."""

    def __init__(self, config_dir: Path | str | None = None):
        """Initialize configuration manager.

        Args:
            config_dir: Directory containing configuration files. Defaults to the
                repository ``configs/`` directory. A directory without the
                packaged presets raises ``FileNotFoundError`` instead of silently
                producing empty preprocessing chains.

        Raises:
            FileNotFoundError: If ``evidence_backed_presets.json`` is missing.
            ValueError: If the preset file is malformed.
        """
        self._config_dir = Path(config_dir) if config_dir is not None else DEFAULT_CONFIG_DIR
        self._presets: dict[str, dict[str, Any]] = {}
        self._load_presets()

    def _load_presets(self) -> None:
        """Load presets from configuration files, failing closed when absent."""
        preset_file = self._config_dir / PRESET_FILENAME
        if not preset_file.is_file():
            raise FileNotFoundError(
                f"Evidence-backed presets not found: {preset_file}. "
                "Pass config_dir pointing at a directory containing "
                f"{PRESET_FILENAME!r}; an installed package must ship that resource."
            )
        with open(preset_file, encoding="utf-8") as f:
            try:
                data = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid {PRESET_FILENAME} at {preset_file}: {exc}") from exc
        presets = data.get("presets") if isinstance(data, dict) else None
        if not isinstance(presets, dict) or not presets:
            raise ValueError(f"Invalid {PRESET_FILENAME} at {preset_file}: expected a non-empty 'presets' object")
        self._presets = presets

    def _preset_section(self, name: str) -> dict[str, Any]:
        section = self._presets.get(name)
        if not isinstance(section, dict) or not section:
            raise ValueError(
                f"Preset section {name!r} is missing from {self._config_dir / PRESET_FILENAME}. "
                f"Available sections: {sorted(self._presets)}"
            )
        return section

    @staticmethod
    def _normalize_device_id(device: str) -> str:
        return DEVICE_ID_ALIASES.get(device, device)

    def get_acquisition_config(
        self,
        device: str = "standard_cw_fnirs",
    ) -> AcquisitionConfig:
        """Get acquisition configuration for a device.

        Args:
            device: Device name (e.g., 'standard_cw_fnirs', 'nirx_nirscout', or
                the PresetLibrary alias 'nirx_nirscout_defaults')

        Returns:
            Acquisition configuration

        Raises:
            ValueError: If the device preset is unknown.
        """
        acq_presets = self._preset_section("acquisition")
        canonical = self._normalize_device_id(device)
        preset = acq_presets.get(canonical)
        if preset is None:
            preset = get_builtin_acquisition_preset(canonical)
        if preset is None:
            known = sorted({*acq_presets, *BUILTIN_ACQUISITION_PRESETS, *DEVICE_ID_ALIASES})
            raise ValueError(f"Unknown acquisition device preset '{device}'. Known presets: {known}")

        return AcquisitionConfig(
            device_brand_model=preset.get("device_brand_model", ""),
            wavelengths_nm=preset.get("wavelengths_nm", [760, 850]),
            source_detector_distance_mm=preset.get("source_detector_distance_mm", 30),
            short_channel_distance_mm=preset.get("short_channel_distance_mm", 8),
            sampling_rate_hz=preset.get("sampling_rate_hz", 10.0),
            applied_voltage=preset.get("applied_voltage", []),
            amp_gain=preset.get("amp_gain", []),
            collection_interval_ms=preset.get("collection_interval_ms"),
            get_data_time_ms=preset.get("get_data_time_ms"),
            average=preset.get("average"),
            data_format=preset.get("data_format", ""),
            condition_file=preset.get("condition_file", ""),
            protocol=preset.get("protocol", ""),
            measurement_mode=preset.get("measurement_mode", ""),
            gain_change=preset.get("gain_change", ""),
            task_change=preset.get("task_change"),
            hb_calculation_formula_id=preset.get("hb_calculation_formula_id", ""),
            hb_calculation_coefficients=preset.get("hb_calculation_coefficients", {}),
        )

    def get_preprocessing_config(
        self,
        scenario: str = "task",
        motion_correction: str = "tddr",
    ) -> PreprocessingConfig:
        """Get preprocessing configuration for a scenario.

        Args:
            scenario: Analysis scenario ('task' or 'resting_state')
            motion_correction: Motion correction method

        Returns:
            Preprocessing configuration
        """
        pp_presets = self._preset_section("preprocessing")

        if scenario == "resting_state":
            preset_key = "standard_resting_pipeline"
        elif scenario in {"task", "multi_site", "machine_learning", "real_world", "hyperscanning"}:
            preset_key = "standard_task_pipeline"
        else:
            raise ValueError(
                f"Unknown preprocessing scenario '{scenario}'. Known scenarios: {sorted(ScenarioRegistry().list_ids())}"
            )

        preset = pp_presets.get(preset_key)
        if not isinstance(preset, dict):
            raise ValueError(f"Preprocessing preset '{preset_key}' is missing. Available presets: {sorted(pp_presets)}")
        sequence = preset.get("sequence")
        if not isinstance(sequence, list) or not sequence:
            raise ValueError(
                f"Preprocessing preset '{preset_key}' has no sequence; refusing to return an empty "
                "preprocessing chain. Fix the preset file or pass config_dir with a complete preset."
            )

        filter_config = preset.get("filter", {})

        return PreprocessingConfig(
            sequence=list(sequence),
            filter_l_freq=filter_config.get("l_freq", 0.01),
            filter_h_freq=filter_config.get("h_freq", 0.2),
            filter_method=filter_config.get("method", "fir"),
            motion_correction_method=motion_correction,
            short_channel_regression=(scenario == "resting_state"),
        )

    def get_qc_config(
        self,
        strictness: str = "conservative",
    ) -> QCConfig:
        """Get QC configuration.

        Args:
            strictness: QC strictness level ('conservative' or 'relaxed')

        Returns:
            QC configuration

        Raises:
            ValueError: If the strictness preset is unknown.
        """
        qc_presets = self._preset_section("qc")
        preset = qc_presets.get(strictness)
        if not isinstance(preset, dict):
            raise ValueError(f"Unknown QC strictness preset '{strictness}'. Known presets: {sorted(qc_presets)}")

        return QCConfig(
            sci_threshold=preset.get("sci_threshold", 0.8),
            cv_threshold=preset.get("cv_threshold", 0.15),
            snr_threshold=preset.get("snr_threshold", 2.0),
            sd_distance_min_mm=preset.get("sd_distance_min_mm", 10.0),
            sd_distance_max_mm=preset.get("sd_distance_max_mm", 50.0),
        )

    def get_analysis_config(
        self,
        scenario: str = "task",
    ) -> AnalysisConfig:
        """Get analysis configuration for a scenario.

        Args:
            scenario: Analysis scenario ('task', 'resting_state', etc.)

        Returns:
            Analysis configuration

        Raises:
            ValueError: If the scenario has no explicit analysis preset.
        """
        preset_key = ANALYSIS_PRESET_BY_SCENARIO.get(scenario)
        if preset_key is None:
            raise ValueError(
                f"Unknown analysis scenario '{scenario}'. Known scenarios: {sorted(ANALYSIS_PRESET_BY_SCENARIO)}"
            )
        ana_presets = self._preset_section("analysis")
        preset = ana_presets.get(preset_key)
        if not isinstance(preset, dict):
            raise ValueError(f"Analysis preset '{preset_key}' is missing. Available presets: {sorted(ana_presets)}")

        if scenario in {"resting_state", "hyperscanning"}:
            return AnalysisConfig(
                scenario=scenario,
                connectivity_method=preset.get("method", "pearson"),
                fisher_z_transform=preset.get("fisher_z_transform", True),
                frequency_band=preset.get("frequency_band", [0.01, 0.1]),
            )
        return AnalysisConfig(
            scenario=scenario,
            hrf_model=preset.get("hrf_model", "canonical"),
            drift_model=preset.get("drift_model", "polynomial"),
            drift_order=preset.get("drift_order", 3),
        )

    def get_ml_config(
        self,
        model_type: str = "svm",
        cv_scheme: str = "leave_one_out",
    ) -> MLConfig:
        """Get ML configuration with leakage prevention.

        Args:
            model_type: ML model type
            cv_scheme: Cross-validation scheme

        Returns:
            ML configuration with leakage-safe settings
        """
        ml_presets = self._preset_section("ml")
        leakage_config = ml_presets.get("leakage_safe_config")
        if not isinstance(leakage_config, dict):
            raise ValueError(f"ML preset 'leakage_safe_config' is missing. Available presets: {sorted(ml_presets)}")
        features_config = ml_presets.get("common_features", {})

        return MLConfig(
            split_strategy=leakage_config.get("split_strategy", "subject_wise"),
            cv_scheme=cv_scheme,
            cv_folds=5,
            nested_cv=leakage_config.get("nested_cv", True),
            preprocessing_in_fold=leakage_config.get("preprocessing_in_fold", True),
            validation_unit=leakage_config.get("validation_unit", "subject"),
            model_type=model_type,
            features=features_config.get(
                "features",
                [
                    "mean",
                    "std",
                    "variance",
                    "skewness",
                    "kurtosis",
                    "connectivity",
                    "correlation",
                    "entropy",
                ],
            ),
        )

    def get_full_config(
        self,
        scenario: str = "task",
        device: str = "standard_cw_fnirs",
        motion_correction: str = "tddr",
        qc_strictness: str = "conservative",
        ml_model: str = "svm",
    ) -> EvidenceBackedConfig:
        """Get complete evidence-backed configuration.

        Args:
            scenario: Analysis scenario
            device: Device type
            motion_correction: Motion correction method
            qc_strictness: QC strictness level
            ml_model: ML model type

        Returns:
            Complete configuration
        """
        return EvidenceBackedConfig(
            acquisition=self.get_acquisition_config(device),
            preprocessing=self.get_preprocessing_config(scenario, motion_correction),
            qc=self.get_qc_config(qc_strictness),
            analysis=self.get_analysis_config(scenario),
            ml=self.get_ml_config(ml_model),
        )

    def get_motion_correction_info(self) -> list[dict[str, Any]]:
        """Get information about available motion correction methods.

        Returns:
            List of motion correction methods with evidence
        """
        pp_presets = self._preset_section("preprocessing")
        ranking = pp_presets.get("motion_correction_ranking", {})
        methods = ranking.get("methods", []) if isinstance(ranking, dict) else []
        # Return copies so callers cannot mutate the cached preset data.
        return [dict(item) for item in methods]

    def get_device_list(self) -> list[str]:
        """Get list of available device configurations.

        Returns:
            List of device names, including PresetLibrary-compatible aliases
        """
        acq_presets = self._preset_section("acquisition")
        return sorted({*acq_presets, *BUILTIN_ACQUISITION_PRESETS, *DEVICE_ID_ALIASES})

    def get_scenario_list(self) -> list[str]:
        """Get list of available scenarios.

        The scenario registry is the single source of truth so every advertised
        scenario (including multi_site) is listed here.
        """
        return ScenarioRegistry().list_ids()
