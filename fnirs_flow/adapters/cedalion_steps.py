"""Cedalion step implementations: wrappers for Cedalion operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    import xarray as xr

from fnirs_flow.flow.operation_parameters import validate_recording_index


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

    Returns:
        Cedalion Recording object
    """
    validate_recording_index(recording_index)
    try:
        import cedalion.io

        recordings = cedalion.io.read_snirf(filepath)
        if recording_index is None:
            if len(recordings) != 1:
                raise ValueError(
                    f"SNIRF file contains {len(recordings)} recordings; "
                    "set recording_index explicitly"
                )
            recording_index = 0
        try:
            return recordings[recording_index]
        except IndexError as exc:
            raise IndexError(
                f"recording_index={recording_index} is out of range for "
                f"{len(recordings)} recordings"
            ) from exc
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to read SNIRF file: {e}") from e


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
                    f"{nonpositive_count} non-positive intensity samples cannot be "
                    "converted to optical density"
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
        if (len(wavelengths) < 2 or len(set(wavelengths)) != len(wavelengths)
                or not np.isfinite(wavelengths).all() or min(wavelengths) <= 0):
            raise ValueError("Expected distinct positive wavelengths")
        if isinstance(ppf, Mapping):
            mapping = {float(key): value for key, value in ppf.items()}
            if len(mapping) != len(ppf) or set(mapping) != set(wavelengths):
                raise ValueError("ppf must match the measured wavelengths")
            factors: list[Any] = [mapping[wavelength] for wavelength in wavelengths]
        elif isinstance(ppf, (Sequence, np.ndarray)) and not isinstance(ppf, (str, bytes)):
            factors = list(ppf)
            if len(factors) != len(wavelengths):
                raise ValueError(
                    "ppf sequence length must match the number of wavelengths"
                )
        else:
            factors = [ppf] * len(wavelengths)
        dpf_values = [float(value) for value in factors]
        if (any(isinstance(v, (bool, np.bool_)) for v in factors)
                or not np.isfinite(dpf_values).all() or min(dpf_values) <= 0):
            raise ValueError("ppf values must be finite and positive")
        distances = cedalion.nirs.cw.channel_distances(od, recording.geo3d).pint.to("mm").pint.dequantify()
        if not np.isfinite(distances.values).all() or np.any(distances.values <= 0):
            raise ValueError("Expected finite positive source-detector distances")
        # Cedalion 26.5.1 treats dpf[0] == 1 as a sentinel for 1 mm on
        # every channel. The adapter accepts physical pathlength factors.
        # A common factor cancels through the linear inverse.
        scale = 2.0 if dpf_values[0] == 1 else 1.0
        dpf = xr.DataArray(
            [scale * value for value in dpf_values],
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
        if scale != 1:
            concentration = concentration * scale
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


def _time_summary(axis: Any) -> tuple[int, float, float]:
    """One unit conversion and rate definition for all Cedalion metadata."""
    unit = getattr(axis.data, "units", None) or axis.attrs.get("units", "s")
    times = np.asarray(getattr(axis.data, "magnitude", axis.data), dtype=float)
    if str(unit) not in {"s", "second", "seconds"}:
        from cedalion import units

        with np.errstate(over="ignore"):
            times = (times * units.Unit(unit)).to("s").magnitude
    if times.ndim != 1 or not np.isfinite(times).all() or np.any(times[1:] <= times[:-1]):
        raise ValueError("Expected strictly increasing finite sample times")
    duration = float(times[-1]) - float(times[0]) if len(times) > 1 else 0.0
    rate = (len(times) - 1) / duration if duration else 0.0
    if not np.isfinite([duration, rate]).all():
        raise ValueError("Unrepresentable duration or sampling rate")
    return len(times), duration, rate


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
        count, duration, sfreq = _time_summary(timeseries.time)
        info.update(n_times=count, duration_s=duration, sfreq=sfreq)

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
    if isinstance(threshold_mm, (bool, np.bool_)) or not np.isfinite(threshold_mm) or threshold_mm <= 0:
        raise ValueError("Separation threshold must be finite and positive in millimetres.")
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


def _check_mask_grids(directory: str, masks: dict[str, str]) -> None:
    """Verify physical alignment before Cedalion combines tissue masks by index."""
    import nibabel as nib

    reference = None
    for name in masks.values():
        image = nib.load(str(Path(directory) / name))
        if not isinstance(image, (nib.Nifti1Image, nib.Nifti2Image)):
            raise ValueError(f"Expected a NIfTI segmentation mask: {name}")
        affine = image.affine
        if (affine is None or len(image.shape) != 3 or image.header.get_xyzt_units()[0] not in {"mm", "unknown"}
                or not np.isfinite(affine).all() or np.linalg.matrix_rank(affine[:3, :3]) != 3):
            raise ValueError(f"Invalid segmentation grid or unsupported length unit in {name}")
        if reference is None:
            reference = (image.shape, affine)
        elif image.shape != reference[0] or not np.allclose(affine, reference[1], rtol=0, atol=1e-5):
            raise ValueError(f"Segmentation masks must share the same physical grid: {name}")


def _mcx_voxel_volume(affine_mm: np.ndarray) -> float:
    """MCX uses a scalar step. A single number cannot represent shear or unequal axes."""
    if affine_mm.shape != (4, 4) or not np.isfinite(affine_mm).all():
        raise ValueError("Expected a finite 4 x 4 voxel transform")
    axes = affine_mm[:3, :3]
    singular = np.linalg.svd(axes, compute_uv=False)
    if singular[-1] <= 0 or not np.allclose(singular, singular[0], rtol=1e-6, atol=0):
        raise ValueError("MCX requires orthogonal, cubic voxels. Resample the head model first.")
    return abs(float(np.linalg.det(axes)))


def create_head_model(segmentation_dir: str, mask_files: dict[str, str] | None = None,
                      landmarks_file: str | None = None, **kwargs) -> Any:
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
        if mask_files is None:
            mask_files = {key: f"{key}.nii" for key in ("csf", "gm", "scalp", "skull", "wm")}
        _check_mask_grids(segmentation_dir, mask_files)
        return TwoSurfaceHeadModel.from_segmentation(
            segmentation_dir, mask_files, landmarks_file, **kwargs
        )
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to create head model: {e}") from e


def get_tissue_properties(segmentation_masks: Any, wavelengths: list[float]) -> Any:
    """Return Cedalion optical properties for labeled tissue masks."""
    try:
        from cedalion.dot.tissue_properties import get_tissue_properties as cedalion_get

        if not len(wavelengths) or not np.isfinite(wavelengths).all() or np.min(wavelengths) <= 0:
            raise ValueError("Tissue properties require positive wavelengths in nm")
        labels = segmentation_masks.segmentation_type.values
        ids = [np.unique(mask.values[mask.values > 0]).item() for mask in segmentation_masks.transpose(
            "segmentation_type", ...
        )]
        if len(set(labels)) != len(labels) or sorted(ids) != list(range(1, len(labels) + 1)):
            raise ValueError("Use distinct tissue labels numbered from 1, reserving 0 for background")
        return cedalion_get(segmentation_masks, wavelengths)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to get tissue properties: {e}") from e


def run_forward_model(head_model: Any, geo3d: Any, measurement_list: Any,
                      n_photons: int = 1000000, method: str = "MCX", *, fluence_path: str, **kwargs) -> Any:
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
        if type(n_photons) is not int or n_photons <= 0:
            raise ValueError("n_photons must be a positive integer")
        if measurement_list[["channel", "source", "detector", "wavelength"]].isna().any().any():
            raise ValueError("Forward measurements must have complete optode identities and wavelengths")
        wavelengths = measurement_list["wavelength"].to_numpy(dtype=float)
        if not np.isfinite(wavelengths).all() or (wavelengths <= 0).any():
            raise ValueError("Expected positive finite forward wavelengths")
        if measurement_list.empty or measurement_list.duplicated(["channel", "wavelength"]).any():
            raise ValueError("Expected a unique measurement per channel and wavelength")
        if measurement_list.groupby("channel")[["source", "detector"]].nunique().gt(1).any().any():
            raise ValueError("Channel labels must identify unique optode pairs")
        fm = ForwardModel(head_model, geo3d, measurement_list, log_file=kwargs.pop("log_file", None))
        if method.upper() == "MCX":
            import sys

            affine = np.asarray(head_model.t_ijk2ras.pint.to("mm").pint.dequantify(), dtype=float)
            volume = _mcx_voxel_volume(affine)
            if not np.isclose(fm.unitinmm**3, volume, rtol=1e-6, atol=0):
                raise ValueError("MCX voxel scale disagrees with the head model transform")
            for key, expected in (("unitinmm", fm.unitinmm), ("isnormalized", 1), ("outputtype", "fluence")):
                if key in kwargs and kwargs[key] != expected:
                    raise ValueError(f"MCX {key} conflicts with the forward model normalization")
            kwargs.setdefault("cuda", sys.platform != "darwin")
            fm.compute_fluence_mcx(fluence_path, nphoton=n_photons, **kwargs)
        else:
            fm.compute_fluence_nirfaster(fluence_path, **kwargs)
        return fm
    except ImportError as exc:
        raise ImportError(f"Missing Cedalion or {method} simulation dependency: {exc}") from exc
    except Exception as e:
        raise RuntimeError(f"Failed to run forward model: {e}") from e


def reconstruct_image(sensitivity: Any, od_data: Any, method: str = "Tikhonov",
                      alpha_meas: float = 0.001, alpha_spatial: float = 0.01, **kwargs) -> Any:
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
        if not np.isfinite([alpha_meas, alpha_spatial]).all() or min(alpha_meas, alpha_spatial) < 0:
            raise ValueError("Regularization must be finite and nonnegative")
        for axis in ("channel", "wavelength"):
            if not np.array_equal(sensitivity[axis].values, od_data[axis].values):
                raise ValueError(f"Sensitivity and optical density must have identical {axis} coordinates")
        recon = ImageRecon(sensitivity, alpha_meas=alpha_meas, alpha_spatial=alpha_spatial, **kwargs)
        return recon.reconstruct(od_data)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to reconstruct image: {e}") from e


def spoc_decomposition(fnirs_data: Any, target_signal: Any, n_components: int = 5,
                       method: str = "spoc", **kwargs) -> Any:
    """Perform SPoC (Source Power Comodulation) decomposition.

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
        x, z = _numeric_timeseries(fnirs_data).transpose("channel", "time"), _numeric_timeseries(target_signal)
        if type(n_components) is not int or not 1 <= n_components <= x.sizes["channel"]:
            raise ValueError("Invalid number of SPoC components")
        if (z.dims != ("time",) or z.size < 2 or z.size * 2 > x.sizes["time"]
                or not np.isfinite(z).all() or not np.isfinite(x).all() or np.all(z.values == z.values[0])):
            raise ValueError("SPoC requires a varying target and at least two samples per epoch")
        return_components = kwargs.pop("return_components", False)
        target = np.ldexp(z.values.astype(float), -np.frexp(np.max(np.abs(z.values)))[1])
        z = z.copy(data=target - target[0])
        # 26.5.1's bounded eigensolver includes one extra eigenpair. Select
        # explicitly from the full solution so n_components == n_channels works.
        model = SPoC(n_comp=None, **kwargs)
        scores = model.fit(x, z)[:n_components]
        if not return_components:
            return scores
        weights = model.W.isel(component=slice(n_components))
        components = model.transform(x, get_bandpower=False).isel(component=slice(n_components))
        return {"scores": scores, "spatial_filters": weights, "temporal_components": components,
                "covariance_patterns": np.cov(x.values) @ weights.values}
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform SpOC decomposition: {e}") from e


def ica_decomposition(fnirs_data: Any, method: str = "EBM", n_components: int | None = None,
                      **kwargs) -> Any:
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
        if n_components is not None and (type(n_components) is not int or n_components != matrix.shape[0]):
            raise ValueError("Cedalion ICA operates on all input channels; reduce dimensions explicitly first")
        if matrix.shape[0] < 2 or np.linalg.matrix_rank(matrix - matrix.mean(axis=1, keepdims=True)) < len(matrix):
            raise ValueError("ICA requires independent, nonconstant channels")
        return ICAClass(matrix.copy(), **kwargs)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform ICA decomposition: {e}") from e


def multimodal_decomposition(fnirs_data: Any, auxiliary_data: Any, method: str = "MSPoC",
                             n_components: int | None = None, **kwargs) -> Any:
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
            matrix = _decomposition_matrix(fnirs_data)
            spectral = method.upper() == "ARC_ERBM" or kwargs.get("constraint") == "psd"
            samples = matrix.shape[1] // 2 + 1 if spectral else matrix.shape[1]
            if hasattr(auxiliary_data, "dims"):
                reference = _decomposition_matrix(auxiliary_data).T
            else:
                reference = _decomposition_matrix(auxiliary_data)
                if reference.shape[0] != samples and reference.shape[1] == samples:
                    reference = reference.T
            if reference.shape[0] != samples or not 1 <= reference.shape[1] <= len(matrix):
                raise ValueError("ARC requires one reference row per sample or real FFT bin")
            return arc(matrix.copy(), reference.copy(), **kwargs)
        else:
            raise ValueError("Unknown multimodal method; choose MSPoC, tCCA, ARC_EBM or ARC_ERBM")
        x, y = _numeric_timeseries(fnirs_data), _numeric_timeseries(auxiliary_data)
        if method.upper() == "TCCA" and not np.array_equal(x.time.values, y.time.values):
            raise ValueError("tCCA requires identical time coordinates")
        shifts = np.asarray(kwargs.pop("time_shifts", [0] if method.upper() == "TCCA" else [0, 1]), dtype=float)
        if shifts.ndim != 1 or not shifts.size or not np.isfinite(shifts).all() or np.any(shifts < 0):
            raise ValueError("time_shifts must be finite nonnegative times")
        limit = min(x.sizes["channel"], y.sizes["channel"])
        if method.upper() == "MSPOC":
            limit -= 1  # Cedalion deflates at most min(nx, ny)-1 components.
            if not np.any(shifts > 0) or limit < 1:
                raise ValueError("MSPoC requires multiple features and a nonzero time shift")
        if n_components is None:
            n_components = limit
        if type(n_components) is not int or not 1 <= n_components <= limit:
            raise ValueError("Requested component count exceeds the available paired features")
        decomp = DecompClass(N_components=n_components, time_shifts=shifts, **kwargs)
        decomp.fit(x, y)
        a, b = decomp.transform(x, y)
        if not np.array_equal(a.time.values, b.time.values) or a.shape != b.shape or a.shape[1] != n_components:
            raise ValueError("Cedalion returned misaligned components")
        correlations = []
        for u, v in zip(a.values.T, b.values.T, strict=True):
            pair = np.stack([u, v]).astype(float)
            if not np.isfinite(pair).all() or np.any(np.all(pair == pair[:, :1], axis=1)):
                raise ValueError("Undefined multimodal correlation")
            pair = np.ldexp(pair, -np.frexp(np.max(np.abs(pair), axis=1, keepdims=True))[1])
            correlations.append(float(np.corrcoef(pair - pair[:, :1])[0, 1]))
        if not np.isfinite(correlations).all():
            raise ValueError("Undefined multimodal correlation")
        return {"shared_components": [a, b], "modality_weights": [decomp.Wx, decomp.Wy],
                "optimal_shift": decomp.optimal_shift,
                "time_weights": getattr(decomp, "Wt", None), "canonical_correlations": correlations}
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform multimodal decomposition: {e}") from e


def generate_synthetic_hrf(brain_surface: Any, seed_vertices: list[int],
                           spatial_scale_cm: float = 1.0, intensity_uM: float = 1.0,
                           **kwargs) -> Any:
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
        if not seed_vertices or any(not 0 <= i < brain_surface.nvertices for i in seed_vertices):
            raise ValueError("Invalid seed vertex")
        if not np.isfinite([intensity_uM, spatial_scale_cm]).all() or spatial_scale_cm <= 0:
            raise ValueError("HRF requires finite intensity and a positive spatial scale")
        if not (1 * brain_surface.units).check("[length]"):
            raise ValueError("Transform the brain surface to physical length units before HRF generation")
        activation = build_spatial_activation(
            brain_surface, seed_vertices,
            spatial_scale=spatial_scale_cm * units.cm,
            intensity_scale=intensity_uM * units.micromolar,
            **kwargs
        )
        return activation
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to generate synthetic HRF: {e}") from e


def generate_synthetic_artifacts(clean_signal: Any, n_artifacts: int = 5,
                                 artifact_types: list[str] | None = None, **kwargs) -> Any:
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
            if type(n_artifacts) is not int or n_artifacts < 1:
                raise ValueError("Expected a positive integer number of artifacts")
            timing = random_events_num(clean_signal.time, n_artifacts, artifact_types)
        mode = kwargs.pop("mode", "auto")
        scale = kwargs.pop("scale", 1.0)
        window = kwargs.pop("window_size", 120)
        if not np.isfinite(scale):
            raise ValueError("Artifact scale must be finite")
        if kwargs:
            raise TypeError(f"Unexpected artifact parameters: {sorted(kwargs)}")
        available = list(clean_signal.channel.values)
        selections = []
        for _, row in timing.iterrows():
            onset, duration = float(row["onset"]), float(row["duration"])
            if (not np.isfinite([onset, duration]).all() or duration <= 0
                    or onset < float(clean_signal.time[0]) or onset + duration > float(clean_signal.time[-1])):
                raise ValueError("Invalid or out-of-range artifact timing")
            selected = row.get("channel")
            if selected is None:
                selected = available
            selected = [selected] if isinstance(selected, str) else list(selected)
            if not selected or len(set(selected)) != len(selected) or set(selected) - set(available):
                raise ValueError("Artifact timing names an unknown channel")
            if row["trial_type"] not in artifact_types:
                raise ValueError(f"Unknown artifact type {row['trial_type']}")
            selections.append(selected)

        if mode == "manual":
            # 26.5.1's bulk manual branch builds a dict then calls .sel on it.
            result = clean_signal.copy()
            for (_, row), selected in zip(timing.iterrows(), selections, strict=True):
                result.loc[{"channel": selected}] = add_artifact_direct(
                    result.sel(channel=selected), (float(row["onset"]), float(row["duration"])),
                    generators[row["trial_type"]], scale=scale,
                )
            return result
        if mode != "auto" or type(window) is not int or not 2 <= window <= clean_signal.sizes["time"]:
            raise ValueError("Automatic artifact scaling requires a complete window of at least two samples")
        # Cedalion performs set intersection with each channel list. Passing a
        # single label as a string would instead intersect individual characters.
        return add_artifacts(clean_signal, timing.assign(channel=selections),
                             {name: generators[name] for name in artifact_types}, scale=scale, window_size=window)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to generate synthetic artifacts: {e}") from e


def extract_epoch_features(epochs: Any, feature_types: list[str] | None = None,
                           reltime_slices: dict | None = None) -> Any:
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
        windows = {name: value if isinstance(value, slice) else slice(*value)
                   for name, value in (reltime_slices or {}).items()}
        for feature, window in windows.items():
            if feature not in feature_types or epochs.sel(reltime=window).sizes["reltime"] < 2:
                raise ValueError(f"Invalid epoch window for {feature}")
        return epoch_features(epochs, feature_types, windows)
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to extract epoch features: {e}") from e


def compute_psp(amplitudes: Any, window_length_s: float = 10.0,
                psp_threshold: float = 0.1, **kwargs) -> Any:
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
    if isinstance(p, (bool, np.bool_)) or not 0 <= p <= 1:
        raise ValueError("Spline smoothing must be in [0, 1].")
    # Cedalion applies the inclusion mask by sample index after selecting labels.
    if hasattr(ts, "dims"):
        if (dict(ts.sizes) != dict(t_inc_ch.sizes)
                or any(not ts[dim].equals(t_inc_ch[dim]) for dim in ("channel", "wavelength", "time"))):
            raise ValueError("Spline mask must match the channel, wavelength and time coordinates.")
        if not np.isin(t_inc_ch.values, [0, 1]).all():
            raise ValueError("Spline mask must be binary.")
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
        if any(not np.isfinite(v) or v <= 0 for k, v in kwargs.items() if k in {
            "sigma_s", "t_delta_s", "t_std_s"
        }):
            raise ValueError("Basis widths must be finite and positive")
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


def create_glm_design_matrix(stimulus_df: Any, basis_functions: Any,
                             drift_order: int | None = 3, *, timeseries: Any, **kwargs) -> Any:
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

        if stimulus_df.empty or (drift_order is not None and (type(drift_order) is not int or drift_order < 0)):
            raise ValueError("Provide events and a nonnegative drift order")
        matrix = hrf_regressors(timeseries, stimulus_df, basis_functions, **kwargs)
        if drift_order is not None:
            matrix = matrix & drift_regressors(timeseries, drift_order)
        return matrix
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to create design matrix: {e}") from e


def fit_glm(design_matrix: Any, data: Any, method: str = "OLS",
            confidence_level: float | None = None, **kwargs) -> Any:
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


def photogrammetry_coregistration(scan_file: str | Path | xr.DataArray, head_model: Any,
                                  method: str = "colored_sticker", **kwargs) -> Any:
    """Perform photogrammetric optode co-registration.

    Args:
        scan_file: Mesh path for colored stickers. Manual registration accepts
            a Cedalion labelled point cloud or a digitized text file containing
            one "label: x y z" per line (millimetres unless scan_unit is set).
        head_model: Head model for registration
        method: Registration method ("colored_sticker" or "fiducial_manual")
        **kwargs: Additional parameters

    Returns:
        Registered optode positions
    """
    try:
        import trimesh
        import xarray as xr
        from cedalion import units
        from cedalion.dataclasses import PointType, TrimeshSurface
        from cedalion.geometry.photogrammetry.processors import ColoredStickerProcessor
        from cedalion.geometry.registration import register_trans_rot_isoscale

        if method == "fiducial_manual":
            if isinstance(scan_file, (str, Path)):
                from cedalion.io import read_digpts

                try:
                    points = read_digpts(str(scan_file), units=kwargs.pop("scan_unit", "mm"))
                except (ValueError, UnicodeError) as exc:
                    raise ValueError("Manual registration requires digitized points (label: x y z)") from exc
                points = points.rename({"pos": kwargs.pop("scan_crs", "digitized")})
                labels = list(points.label.values)
                types = [PointType.LANDMARK if k in head_model.landmarks.label else
                         PointType.SOURCE if k.startswith("S") else
                         PointType.DETECTOR if k.startswith("D") else PointType.UNKNOWN for k in labels]
                points = points.assign_coords(type=("label", types))
            elif isinstance(scan_file, xr.DataArray):
                points = scan_file
            else:
                raise ValueError("Manual registration requires a digitized points path or labelled point cloud")
            if (points.ndim != 2 or points.dims[0] != "label" or "label" not in points.coords
                    or points.shape[1] != 3 or points.pint.units is None
                    or not np.isfinite(points.pint.to("mm").pint.dequantify().values).all()):
                raise ValueError("Expected finite labelled 3-D coordinates with length units")
        elif method == "colored_sticker":
            if not isinstance(scan_file, (str, Path)):
                raise ValueError("Colored sticker registration requires a mesh path")
            scan_crs = kwargs.pop("scan_crs", None)
            scan_unit = kwargs.pop("scan_unit", None)
            mapping = kwargs.pop("label_mapping", {})
            fiducials = kwargs.pop("fiducials_mm", {})
            if not scan_crs or scan_unit != "mm" or not (mapping or fiducials):
                raise ValueError("Specify scan_crs, scan_unit='mm' and labeled fiducials")
            mesh = trimesh.load(scan_file, force="mesh")
            surface = TrimeshSurface(mesh, crs=scan_crs, units=units.mm)
            points, _ = ColoredStickerProcessor(**kwargs).process(surface)
            if set(mapping) - set(points.label.values):
                raise ValueError("Unknown sticker in label_mapping")
            labels = [mapping.get(str(k), str(k)) for k in points.label.values] + list(fiducials)
            values = np.vstack([points.pint.to("mm").pint.dequantify().values, *fiducials.values()])
            types = [PointType.LANDMARK if k in head_model.landmarks.label else
                     PointType.SOURCE if k.startswith("S") else
                     PointType.DETECTOR if k.startswith("D") else PointType.UNKNOWN for k in labels]
            points = xr.DataArray(values, dims=["label", scan_crs],
                                  coords={"label": labels, "type": ("label", types)}).pint.quantify("mm")
        else:
            raise ValueError("Unknown photogrammetry method")
        labels = list(points.label.values)
        common = sorted(set(labels) & set(head_model.landmarks.label.values))
        if len(set(labels)) != len(labels) or len(common) < 3 or len(labels) == len(common):
            raise ValueError("Expected distinct optodes and at least three common landmarks")
        transform = register_trans_rot_isoscale(head_model.landmarks, points)
        aligned = points.points.apply_transform(transform)
        snapped = head_model.scalp.snap(aligned.sel(label=[k for k in labels if k not in common]))
        return {"optode_positions": snapped, "alignment_transform": transform,
                "fiducial_points": aligned.sel(label=common)}
    except ImportError:
        raise ImportError("Cedalion is required. Install with: pip install cedalion") from None
    except Exception as e:
        raise RuntimeError(f"Failed to perform photogrammetry co-registration: {e}") from e
