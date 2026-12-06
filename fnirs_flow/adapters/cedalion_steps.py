"""Cedalion step implementations: wrappers for Cedalion operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def _timeseries(recording: Any, key: str | None = None) -> Any:
    return recording.get_timeseries(key) if hasattr(recording, "get_timeseries") else recording


def _replace_timeseries(recording: Any, result: Any, key: str | None = None) -> Any:
    if not hasattr(recording, "set_timeseries"):
        return result
    selected = key if key is not None else next(reversed(recording.timeseries))
    recording.set_timeseries(selected, result, overwrite=True)
    return recording


def _numeric_timeseries(value: Any) -> Any:
    """Explicitly remove Pint quantities before covariance/decomposition calls."""
    return value.pint.dequantify() if hasattr(value, "pint") else value


def _decomposition_matrix(value: Any) -> Any:
    """Prepare the channels-by-time ndarray required by ICA and ARC."""
    import numpy as np

    value = _numeric_timeseries(value)
    if hasattr(value, "dims"):
        if set(value.dims) != {"channel", "time"}:
            raise ValueError("ICA/ARC needs channel and time dimensions; select a wavelength or chromophore first")
        value = value.transpose("channel", "time")
    matrix = np.asarray(value, dtype=float)
    if matrix.ndim != 2 or not np.isfinite(matrix).all():
        raise ValueError("ICA/ARC requires a finite channels-by-time matrix")
    return matrix


def read_snirf(filepath: str, recording_index: int | None = None) -> Any:
    """Read a SNIRF file using Cedalion.

    Args:
        filepath: Path to the SNIRF file.
        recording_index: Zero-based index of the recording to read.  Required
            to be explicit when the file contains multiple recordings.  A
            negative index is rejected instead of silently selecting from the
            end of the list.

    Returns:
        Cedalion Recording object
    """
    if recording_index is not None:
        if isinstance(recording_index, bool) or not isinstance(recording_index, int):
            raise ValueError("recording_index must be a non-negative integer or None")
        if recording_index < 0:
            raise ValueError("recording_index must be a non-negative integer or None")
    try:
        import cedalion.io

        recordings = cedalion.io.read_snirf(filepath)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to read SNIRF file: {e}") from e
    if recording_index is None:
        if len(recordings) != 1:
            raise ValueError(f"SNIRF file contains {len(recordings)} recordings; set recording_index explicitly")
        recording_index = 0
    try:
        return recordings[recording_index]
    except IndexError as exc:
        raise IndexError(f"recording_index={recording_index} is out of range for {len(recordings)} recordings") from exc


def intensity_to_od(
    recording: Any,
    amplitude_key: str = "amp",
    output_key: str = "od",
    nonpositive_policy: str = "nan",
) -> Any:
    """Convert intensity to optical density using Cedalion.

    Args:
        recording: Cedalion Recording with intensity data

    Returns:
        Cedalion Recording with optical density data
    """
    try:
        import cedalion.nirs.cw

        if nonpositive_policy not in {"nan", "raise"}:
            raise ValueError("nonpositive_policy must be 'nan' or 'raise'")
        amplitudes = recording.get_timeseries(amplitude_key)
        nonpositive_count = int((amplitudes <= 0).sum().item())
        if nonpositive_count:
            if nonpositive_policy == "raise":
                raise ValueError(
                    f"{nonpositive_count} non-positive intensity samples cannot be converted to optical density"
                )
            amplitudes = amplitudes.where(amplitudes > 0)

        od = cedalion.nirs.cw.int2od(amplitudes)
        od.attrs["fnirs_flow_nonpositive_policy"] = nonpositive_policy
        od.attrs["fnirs_flow_nonpositive_count"] = nonpositive_count
        recording.set_timeseries(output_key, od, overwrite=True)
        return recording
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to convert intensity to OD: {e}") from e


def od_to_concentration(
    recording: Any,
    ppf: float | Sequence[float] | Mapping[float, float] = 6.0,
    od_key: str = "od",
    output_key: str = "conc",
    spectrum: str = "prahl",
) -> Any:
    """Convert optical density to concentration using Cedalion.

    Args:
        recording: Cedalion Recording with optical density data
        ppf: Partial path length factor

    Returns:
        Cedalion Recording with concentration data
    """
    try:
        import cedalion.nirs.cw
        import xarray as xr

        od = recording.get_timeseries(od_key)
        wavelengths = [float(value) for value in od.wavelength.values]
        if isinstance(ppf, Mapping):
            dpf_values = [float(ppf[wavelength]) for wavelength in wavelengths]
        elif isinstance(ppf, Sequence) and not isinstance(ppf, (str, bytes)):
            dpf_values = [float(value) for value in ppf]
            if len(dpf_values) != len(wavelengths):
                raise ValueError("ppf sequence length must match the number of wavelengths")
        else:
            dpf_values = [float(ppf)] * len(wavelengths)

        dpf = xr.DataArray(
            dpf_values,
            dims=["wavelength"],
            coords={"wavelength": wavelengths},
            name="dpf",
        )
        concentration = cedalion.nirs.cw.od2conc(
            od,
            recording.geo3d,
            dpf,
            spectrum=spectrum,
        )
        concentration.attrs["fnirs_flow_dpf"] = dpf_values
        concentration.attrs["fnirs_flow_spectrum"] = spectrum
        recording.set_timeseries(output_key, concentration, overwrite=True)
        return recording
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to convert OD to concentration: {e}") from e


def compute_sci(recording: Any, window_length_s: float = 10.0, sci_threshold: float = 0.8) -> Any:
    """Compute Scalp Coupling Index using Cedalion.

    Args:
        recording: Cedalion Recording

    Returns:
        SCI values
    """
    try:
        from cedalion import units
        from cedalion.sigproc.quality import sci

        return sci(_timeseries(recording, "amp"), window_length_s * units.s, sci_threshold)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to compute SCI: {e}") from e


def apply_filter(recording: Any, l_freq: float = 0.01, h_freq: float = 0.2) -> Any:
    """Apply bandpass filter using Cedalion.

    Args:
        recording: Cedalion Recording
        l_freq: Low frequency cutoff
        h_freq: High frequency cutoff

    Returns:
        Filtered Cedalion Recording
    """
    try:
        from cedalion import units
        from cedalion.sigproc.frequency import freq_filter

        filtered = freq_filter(_timeseries(recording), l_freq * units.Hz, h_freq * units.Hz)
        return _replace_timeseries(recording, filtered)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to apply filter: {e}") from e


def motion_correction_tddr(recording: Any) -> Any:
    """Apply Temporal Derivative Distribution Repair using Cedalion.

    Args:
        recording: Cedalion Recording

    Returns:
        Corrected Cedalion Recording
    """
    try:
        from cedalion.sigproc.motion import tddr

        return _replace_timeseries(recording, tddr(_timeseries(recording)))
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to apply TDDR: {e}") from e


def get_recording_info(recording: Any) -> dict[str, Any]:
    """Extract information from a Cedalion Recording.

    Args:
        recording: Cedalion Recording

    Returns:
        Dictionary with recording information
    """
    timeseries = recording
    timeseries_keys: list[str] = []
    if hasattr(recording, "timeseries") and hasattr(recording, "get_timeseries"):
        timeseries_keys = list(recording.timeseries)
        timeseries = recording.get_timeseries()

    info = {
        "type": type(recording).__name__,
        "dims": list(timeseries.dims) if hasattr(timeseries, "dims") else [],
        "shape": timeseries.shape if hasattr(timeseries, "shape") else None,
    }
    if timeseries_keys:
        info["timeseries_keys"] = timeseries_keys

    # Extract time information
    if hasattr(timeseries, "time"):
        times = timeseries.time.values
        info["n_times"] = len(times)
        info["duration_s"] = float(times[-1] - times[0]) if len(times) > 1 else 0.0
        info["sfreq"] = 1.0 / (times[1] - times[0]) if len(times) > 1 else 0.0

    # Extract channel information
    if hasattr(timeseries, "channel"):
        info["n_channels"] = len(timeseries.channel)
        info["channel_labels"] = timeseries.channel.values.tolist()[:20]  # First 20

    # Extract wavelength information
    if hasattr(timeseries, "wavelength"):
        info["wavelengths"] = sorted(timeseries.wavelength.values.tolist())

    # Extract chromophore information
    chromo = getattr(timeseries, "chromo", None)
    if chromo is not None:
        info["chromophores"] = sorted(chromo.values.tolist())

    return info


def get_extinction_coefficients(wavelengths: list[float], spectrum: str = "prahl") -> Any:
    """Get molar extinction coefficients for given wavelengths.

    Args:
        wavelengths: List of wavelengths in nm
        spectrum: Spectrum source ("prahl" or "matlab_hb")

    Returns:
        Extinction coefficients array
    """
    try:
        import cedalion.nirs.common

        return cedalion.nirs.common.get_extinction_coefficients(spectrum, wavelengths)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to get extinction coefficients: {e}") from e


def compute_channel_distances(amplitudes: Any, geo3d: Any) -> Any:
    """Compute source-detector channel distances.

    Args:
        geo3d: 3D optode positions

    Returns:
        Channel distances array
    """
    try:
        import cedalion.nirs.common

        return cedalion.nirs.common.channel_distances(amplitudes, geo3d)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to compute channel distances: {e}") from e


def split_long_short_channels(amplitudes: Any, geo3d: Any, threshold_mm: float = 15.0) -> Any:
    """Split channels into long and short separation channels.

    Args:
        amplitudes: Input time series
        geo3d: 3D optode positions
        threshold_mm: Distance threshold in mm

    Returns:
        Tuple of (long_channels, short_channels)
    """
    try:
        import cedalion.nirs.common
        from cedalion import units

        return cedalion.nirs.common.split_long_short_channels(
            amplitudes,
            geo3d,
            threshold_mm * units.mm,
        )
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to split channels: {e}") from e


def create_head_model(
    segmentation_dir: str, mask_files: dict[str, str] | None = None, landmarks_file: str | None = None, **kwargs
) -> Any:
    """Create a two-surface head model from segmentation masks.

    Args:
        segmentation_dir: Directory containing segmentation masks
        mask_files: Dictionary mapping tissue types to mask files
        landmarks_file: File containing anatomical landmarks
        **kwargs: Additional parameters for head model construction

    Returns:
        TwoSurfaceHeadModel instance
    """
    try:
        from cedalion.dot.head_model import TwoSurfaceHeadModel

        return TwoSurfaceHeadModel.from_segmentation(segmentation_dir, mask_files, landmarks_file, **kwargs)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to create head model: {e}") from e


def get_tissue_properties(segmentation_masks: Any, wavelengths: list[float]) -> Any:
    """Return Cedalion optical properties for labeled tissue masks."""
    try:
        from cedalion.dot.tissue_properties import get_tissue_properties as cedalion_get

        return cedalion_get(segmentation_masks, wavelengths)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to get tissue properties: {e}") from e


def run_forward_model(
    head_model: Any,
    geo3d: Any,
    measurement_list: Any,
    n_photons: int = 1000000,
    method: str = "MCX",
    *,
    fluence_path: str,
    **kwargs,
) -> Any:
    """Run forward model simulation for light transport.

    Args:
        head_model: TwoSurfaceHeadModel instance
        geo3d: Optode positions
        measurement_list: DataFrame with source, detector, channel and wavelength
        fluence_path: HDF5 output path required by Cedalion's simulation API
        n_photons: Number of photons for simulation
        method: Simulation method ("MCX" or "NIRFASTer")
        **kwargs: Additional parameters

    Returns:
        ForwardModel instance with computed fluence
    """
    try:
        from cedalion.dot.forward_model import ForwardModel

        if method.upper() not in {"MCX", "NIRFASTER"}:
            raise ValueError("Forward method must be MCX or NIRFASTer")
        fm = ForwardModel(head_model, geo3d, measurement_list, log_file=kwargs.pop("log_file", None))
        if method.upper() == "MCX":
            fm.compute_fluence_mcx(fluence_path, nphoton=n_photons, **kwargs)
        else:
            fm.compute_fluence_nirfaster(fluence_path, **kwargs)
        return fm
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to run forward model: {e}") from e


def reconstruct_image(
    sensitivity: Any,
    od_data: Any,
    method: str = "Tikhonov",
    alpha_meas: float = 0.001,
    alpha_spatial: float = 0.01,
    **kwargs,
) -> Any:
    """Perform DOT image reconstruction.

    Args:
        sensitivity: Sensitivity DataArray returned by ForwardModel.compute_sensitivity
        od_data: Optical density data
        method: Reconstruction method ("Tikhonov" or "SBF_gaussians")
        alpha_meas: Measurement regularization parameter
        alpha_spatial: Spatial regularization parameter
        **kwargs: Additional parameters

    Returns:
        Reconstructed image; units follow the explicit recon_mode
    """
    try:
        from cedalion.dot.image_recon import ImageRecon

        if method not in {"Tikhonov", "SBF_gaussians"}:
            raise ValueError("Reconstruction method must be Tikhonov or SBF_gaussians")
        if method == "SBF_gaussians" and kwargs.get("spatial_basis_functions") is None:
            raise ValueError("SBF_gaussians requires an explicit spatial_basis_functions object")
        recon = ImageRecon(sensitivity, alpha_meas=alpha_meas, alpha_spatial=alpha_spatial, **kwargs)
        return recon.reconstruct(od_data)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to reconstruct image: {e}") from e


def spoc_decomposition(
    fnirs_data: Any, target_signal: Any, n_components: int = 5, method: str = "spoc", **kwargs
) -> Any:
    """Perform SpOC (Spatial Patterns of Covariance) decomposition.

    Args:
        fnirs_data: fNIRS time series data
        target_signal: Target signal for covariance optimization
        n_components: Number of components to extract
        method: Decomposition method ("spoc" or "cca")
        **kwargs: Additional parameters

    Returns:
        SpOC decomposition results
    """
    try:
        from cedalion.sigdecomp.unimodal.spoc import SPoC

        if method.lower() != "spoc":
            raise ValueError("SpOC wrapper supports method='spoc'; use the multimodal wrapper for CCA")
        spoc = SPoC(n_comp=n_components, **kwargs)
        return spoc.fit(_numeric_timeseries(fnirs_data), _numeric_timeseries(target_signal))
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform SpOC decomposition: {e}") from e


def ica_decomposition(fnirs_data: Any, method: str = "EBM", n_components: int | None = None, **kwargs) -> Any:
    """Perform ICA-based signal decomposition.

    Args:
        fnirs_data: fNIRS time series data
        method: ICA method ("EBM" or "ERBM")
        n_components: Number of components (None for auto)
        **kwargs: Additional parameters

    Returns:
        ICA decomposition results
    """
    try:
        if method.upper() == "EBM":
            from cedalion.sigdecomp.unimodal.ica_ebm import ICA_EBM as ICAClass
        elif method.upper() == "ERBM":
            from cedalion.sigdecomp.unimodal.ica_erbm import ICA_ERBM as ICAClass
        else:
            raise ValueError("ICA method must be EBM or ERBM")
        matrix = _decomposition_matrix(fnirs_data)
        if n_components is not None and n_components != matrix.shape[0]:
            raise ValueError("Cedalion ICA operates on all input channels; reduce dimensions explicitly first")
        return ICAClass(matrix, **kwargs)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform ICA decomposition: {e}") from e


def multimodal_decomposition(
    fnirs_data: Any, auxiliary_data: Any, method: str = "MSPoC", n_components: int | None = None, **kwargs
) -> Any:
    """Perform multimodal signal decomposition.

    Args:
        fnirs_data: fNIRS time series data
        auxiliary_data: Auxiliary modality data (EEG, MEG, etc.)
        method: Decomposition method ("MSPoC", "tCCA", "ARC_EBM", "ARC_ERBM")
        n_components: Number of components
        **kwargs: Additional parameters

    Returns:
        Multimodal decomposition results
    """
    try:
        if method.upper() == "MSPOC":
            from cedalion.sigdecomp.multimodal.mspoc import mSPoC as DecompClass
        elif method.upper() == "TCCA":
            from cedalion.sigdecomp.multimodal.tcca import tCCA as DecompClass
        elif method.upper() in {"ARC_EBM", "ARC_ERBM"}:
            if n_components is not None:
                raise ValueError("ARC does not accept n_components; provide its reference/guess matrix explicitly")
            if method.upper() == "ARC_EBM":
                from cedalion.sigdecomp.multimodal.arc_ebm import arc_ebm as arc
            else:
                from cedalion.sigdecomp.multimodal.arc_erbm import arc_erbm as arc
            return arc(_decomposition_matrix(fnirs_data), _decomposition_matrix(auxiliary_data), **kwargs)
        else:
            raise ValueError("Unknown multimodal method; choose MSPoC, tCCA, ARC_EBM or ARC_ERBM")
        decomp = DecompClass(N_components=n_components, **kwargs)
        return decomp.fit(_numeric_timeseries(fnirs_data), _numeric_timeseries(auxiliary_data))
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform multimodal decomposition: {e}") from e


def generate_synthetic_hrf(
    brain_surface: Any, seed_vertices: list[int], spatial_scale_cm: float = 1.0, intensity_uM: float = 1.0, **kwargs
) -> Any:
    """Generate synthetic hemodynamic response functions.

    Args:
        brain_surface: Brain surface mesh
        seed_vertices: Vertex indices for activation centers
        spatial_scale_cm: Spatial scale in cm
        intensity_uM: Intensity in micromolar
        **kwargs: Additional parameters

    Returns:
        Synthetic HRF data
    """
    try:
        from cedalion import units
        from cedalion.sim.synthetic_hrf import build_spatial_activation

        activation = build_spatial_activation(
            brain_surface,
            seed_vertices,
            spatial_scale=spatial_scale_cm * units.cm,
            intensity_scale=intensity_uM * units.micromolar,
            **kwargs,
        )
        return activation
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to generate synthetic HRF: {e}") from e


def generate_synthetic_artifacts(
    clean_signal: Any, n_artifacts: int = 5, artifact_types: list[str] | None = None, **kwargs
) -> Any:
    """Generate synthetic motion artifacts in clean signals.

    Args:
        clean_signal: Clean fNIRS signal
        n_artifacts: Number of artifacts to inject
        artifact_types: Types of artifacts to generate
        **kwargs: Additional parameters

    Returns:
        Signal with injected artifacts
    """
    try:
        from cedalion.sim.synthetic_artifact import (
            add_artifact_direct,
            add_artifacts,
            gen_bl_shift,
            gen_spike,
            random_events_num,
        )

        if artifact_types is None:
            artifact_types = ["baseline_shift", "spike"]
        generators = {"baseline_shift": gen_bl_shift, "spike": gen_spike}
        if not artifact_types or set(artifact_types) - generators.keys():
            raise ValueError("Supported artifact types are baseline_shift and spike")
        timing = kwargs.pop("timing", None)
        if timing is None:
            timing = random_events_num(clean_signal.time, n_artifacts, artifact_types)
        if kwargs.get("mode") == "manual":
            # 26.5.1's bulk manual branch builds a dict then calls .sel on it.
            # Its single-event function implements the documented direct scaling.
            kwargs.pop("mode")
            kwargs.pop("window_size", None)
            scale = kwargs.pop("scale", 1.0)
            if kwargs:
                raise TypeError(f"Unexpected artifact parameters: {sorted(kwargs)}")
            result = clean_signal.copy()
            available = list(result.channel.values)
            for _, row in timing.iterrows():
                onset, duration = float(row["onset"]), float(row["duration"])
                if onset < float(result.time[0]) or onset + duration > float(result.time[-1]):
                    continue
                selected = row.get("channel") or available
                selected = [selected] if isinstance(selected, str) else list(selected)
                if set(selected) - set(available):
                    raise ValueError("Artifact timing names an unknown channel")
                kind = row["trial_type"]
                if kind not in artifact_types:
                    raise ValueError(f"Unknown artifact type {kind}")
                result.loc[{"channel": selected}] = add_artifact_direct(
                    result.sel(channel=selected),
                    (onset, duration),
                    generators[kind],
                    scale=scale,
                )
            return result
        return add_artifacts(clean_signal, timing, {name: generators[name] for name in artifact_types}, **kwargs)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to generate synthetic artifacts: {e}") from e


def extract_epoch_features(
    epochs: Any, feature_types: list[str] | None = None, reltime_slices: dict | None = None
) -> Any:
    """Extract features from epoched data for ML.

    Args:
        epochs: Epoched fNIRS data
        feature_types: Feature types to extract (slope, mean, max, min, auc)
        reltime_slices: Time windows for each feature type

    Returns:
        Feature matrix for ML classifiers
    """
    try:
        from cedalion.mlutils.features import epoch_features

        if feature_types is None:
            feature_types = ["slope", "mean", "max", "min", "auc"]
        return epoch_features(epochs, feature_types, reltime_slices)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to extract epoch features: {e}") from e


def compute_psp(amplitudes: Any, window_length_s: float = 10.0, psp_threshold: float = 0.1, **kwargs) -> Any:
    """Compute Peak Spectral Power quality metric.

    Args:
        amplitudes: Input time series
        window_length_s: Window length in seconds
        psp_threshold: Threshold for good channels
        **kwargs: Additional parameters

    Returns:
        PSP values and channel quality mask
    """
    try:
        from cedalion import units
        from cedalion.sigproc.quality import psp

        window_length = window_length_s * units.seconds
        return psp(amplitudes, window_length, psp_threshold, **kwargs)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to compute PSP: {e}") from e


def motion_correction_spline(ts: Any, t_inc_ch: Any, p: float = 0.99) -> Any:
    """Apply spline interpolation motion correction.

    Args:
        ts: Time series to correct
        t_inc_ch: Motion artifact mask
        p: Smoothing factor

    Returns:
        Motion-corrected time series
    """
    try:
        from cedalion.sigproc.motion import spline

        return spline(ts, t_inc_ch, p)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to apply spline motion correction: {e}") from e


def create_glm_basis_function(basis_type: str = "gamma", **kwargs) -> Any:
    """Create temporal basis functions for GLM.

    Args:
        basis_type: Type of basis function ("gamma", "gaussian_kernels", "dirac_delta")
        **kwargs: Upstream basis parameters. A suffix ``_s`` converts seconds
            to a quantity, e.g. tau_s/sigma_s or t_pre_s/t_post_s/t_delta_s/t_std_s.

    Returns:
        Basis function set
    """
    try:
        from cedalion import units
        from cedalion.models.glm.basis_functions import DiracDelta, Gamma, GaussianKernels

        parameters = {
            key[:-2] if key.endswith("_s") else key: value * units.s if key.endswith("_s") else value
            for key, value in kwargs.items()
        }
        if basis_type == "gamma":
            basis = Gamma(**parameters)
        elif basis_type == "gaussian_kernels":
            basis = GaussianKernels(**parameters)
        elif basis_type == "dirac_delta":
            basis = DiracDelta(**parameters)
        else:
            raise ValueError("Unknown GLM basis type")
        return basis
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to create basis function: {e}") from e


def create_glm_design_matrix(
    stimulus_df: Any, basis_functions: Any, drift_order: int | None = 3, *, timeseries: Any, **kwargs
) -> Any:
    """Create GLM design matrix.

    Args:
        stimulus_df: Stimulus DataFrame
        basis_functions: Temporal basis functions
        timeseries: Target time series defining the sampling grid
        drift_order: Polynomial drift order
        **kwargs: Additional parameters

    Returns:
        Design matrix
    """
    try:
        from cedalion.models.glm.design_matrix import drift_regressors, hrf_regressors

        matrix = hrf_regressors(timeseries, stimulus_df, basis_functions, **kwargs)
        if drift_order is not None:
            matrix = matrix & drift_regressors(timeseries, drift_order)
        return matrix
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to create design matrix: {e}") from e


def fit_glm(design_matrix: Any, data: Any, method: str = "OLS", confidence_level: float | None = None, **kwargs) -> Any:
    """Fit GLM model to data.

    Args:
        design_matrix: GLM design matrix
        data: Input data
        method: Fitting method ("OLS" or "weighted_LS")
        confidence_level: Unsupported by the upstream fit function. Retrieve
            coefficient intervals explicitly from its fitted model results.
        **kwargs: Additional parameters

    Returns:
        GLM fit results with uncertainty estimates
    """
    try:
        from cedalion.models.glm import fit

        if confidence_level is not None:
            raise ValueError("Cedalion fit has no confidence_level argument; request intervals from the fitted models")
        noise_model = {"weighted_ls": "wls"}.get(method.lower(), method.lower())
        return fit(data, design_matrix, noise_model=noise_model, **kwargs)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to fit GLM: {e}") from e


def photogrammetry_coregistration(scan_file: str, head_model: Any, method: str = "colored_sticker", **kwargs) -> Any:
    """Perform photogrammetric optode co-registration.

    Args:
        scan_file: Path to 3D scan file
        head_model: Head model for registration
        method: Registration method ("colored_sticker" or "fiducial_manual")
        **kwargs: Additional parameters

    Returns:
        Registered optode positions
    """
    try:
        import trimesh
        from cedalion import units
        from cedalion.dataclasses import PointType, TrimeshSurface
        from cedalion.geometry.photogrammetry.processors import ColoredStickerProcessor

        if method != "colored_sticker":
            raise ValueError("Photogrammetry wrapper supports colored_sticker only")
        scan_crs = kwargs.pop("scan_crs", None)
        scan_unit = kwargs.pop("scan_unit", None)
        label_mapping = kwargs.pop("label_mapping", None)
        if not scan_crs or scan_unit != "mm" or not label_mapping:
            raise ValueError("Photogrammetry requires scan_crs, scan_unit='mm' and an explicit sticker label_mapping")
        surface = TrimeshSurface(trimesh.load(scan_file, force="mesh"), crs=scan_crs, units=units.mm)
        processor = ColoredStickerProcessor(**kwargs)
        points, _normals = processor.process(surface)
        labels = [label_mapping.get(str(label), str(label)) for label in points.label.values]
        if len(set(labels)) != len(labels):
            raise ValueError("Photogrammetry label_mapping must produce unique point labels")
        landmarks = {"Nz", "Iz", "LPA", "RPA", "Cz"}
        points = points.assign_coords(
            label=labels,
            type=("label", [PointType.LANDMARK if label in landmarks else PointType.UNKNOWN for label in labels]),
        )
        return head_model.align_and_snap_to_scalp(points)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform photogrammetry co-registration: {e}") from e
