"""Translate composite MethodAtom inputs to Cedalion's typed APIs.

Keep live scientific objects for downstream edges. Produce numerical results,
including uncertainty and labels, instead of exposing opaque fitted objects.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from fnirs_flow.analysis.numerics import finite_matmul


def _signal(value, key="conc"):
    return value.get_timeseries(key) if hasattr(value, "get_timeseries") else value


def _check_sensitivity_column(column, source, detector, mappings, normalization, volume):
    """Independently integrate voxel contributions in float64 for non-unit grids."""
    if not np.isfinite(normalization) or normalization <= 0:
        raise ValueError("Missing positive source-detector fluence for normalization")
    if source.shape != detector.shape or source.ndim != 3:
        raise ValueError("Fluence grids do not match")
    left, right = source.ravel(), detector.ravel()
    expected = []
    for mapping in mappings:
        if mapping.shape[0] != left.size:
            raise ValueError("Fluence grid does not match the vertex map")
        # Accumulate individual voxel weights directly by vertex rather than
        # validating one sparse matrix product against another.
        weights = left[mapping.row].astype(float) * right[mapping.row] * mapping.data
        expected.append(np.bincount(mapping.col, weights=weights, minlength=mapping.shape[1]))
    reference = np.concatenate(expected) * (volume / normalization)
    if not np.isfinite(reference).all() or not np.any(reference > 0):
        raise ValueError("Invalid voxel integral for sensitivity")
    # Cedalion stores the fluence and final sensitivity in float32.
    if column.shape != reference.shape or not np.allclose(
        column, reference, rtol=2e-5, atol=1e-12 * np.max(reference)
    ):
        raise ValueError("Sensitivity normalization disagrees with the voxel integral")


def _forward(method, /, head_model, geo3d, measurement_list, **parameters):
    import pandas as pd
    from cedalion.io.forward_model import FluenceFile, load_Adot

    if isinstance(geo3d, dict):
        geo3d = geo3d["optode_positions"]
    measurements = pd.DataFrame(measurement_list)
    with TemporaryDirectory() as directory:
        fluence = Path(parameters.pop("fluence_path", Path(directory) / "fluence.h5"))
        if fluence.exists():
            raise FileExistsError(f"Refusing to overwrite {fluence}")
        sensitivity = Path(directory) / "sensitivity.nc"
        model = method(head_model, geo3d, measurements, fluence_path=fluence, **parameters)
        model.compute_sensitivity(fluence, sensitivity)
        matrix = load_Adot(sensitivity)
        transform = model.head_model.t_ijk2ras.pint.to("mm").pint.dequantify()
        volume = abs(float(np.linalg.det(np.asarray(transform, dtype=float)[:3, :3])))
        if not np.isfinite(volume) or volume <= 0:
            raise ValueError("Invalid voxel volume")
        check_integral = not np.isclose(volume, 1.0, rtol=1e-7, atol=0)
        if matrix.attrs.get("units") != "mm" or not np.isfinite(matrix.values).all() or np.any(matrix.values < 0):
            raise ValueError("Expected finite nonnegative sensitivity in mm")
        if not np.all(np.any(matrix.values > 0, axis=1)):
            raise ValueError("No usable sensitivity for a channel. Check geometry and photon count.")
        with FluenceFile(fluence, "r") as file:
            at_optodes = file.get_fluence_at_optodes().load()
            if check_integral:
                mappings = [getattr(model.head_model, f"voxel_to_vertex_{key}").tocoo()
                            for key in ("brain", "scalp")]
            values = []
            for index, (s, d) in enumerate(zip(matrix.source.values, matrix.detector.values, strict=True)):
                direct = at_optodes.sel(optode1=s, optode2=d, wavelength=matrix.wavelength).values
                reverse = at_optodes.sel(optode1=d, optode2=s, wavelength=matrix.wavelength).values
                if not np.isfinite([direct, reverse]).all() or np.any(direct <= 0) or np.any(reverse < 0):
                    raise ValueError("Invalid source-detector fluence. Check geometry and photon count.")
                values.append(direct)
                if check_integral:
                    for j, wavelength in enumerate(matrix.wavelength.values):
                        _check_sensitivity_column(
                            matrix.values[index, :, j], file.get_fluence(s, wavelength),
                            file.get_fluence(d, wavelength), mappings,
                            (float(direct[j]) + float(reverse[j])) / 2, volume,
                        )
        return {
            "fluence_per_channel": np.asarray(values), "fluence_units": "1/mm^2", "sensitivity_matrix": matrix,
            "voxel_volume_mm3": volume, "voxel_integral_checked": check_integral,
        }


def _fit(method, /, design_matrix, data, confidence_level=0.95, **parameters):
    data = _signal(data)
    if not 0 < confidence_level < 1:
        raise ValueError("confidence_level must be between 0 and 1")
    if not np.array_equal(design_matrix.common.time.values, data.time.values):
        raise ValueError("Design and data must have identical time coordinates")
    parameters.setdefault("max_jobs", 1)
    fits = method(design_matrix, data, **parameters)
    models = list(fits.values.flat)
    if any(m.df_resid <= 0 or m.model.rank < len(m.params) for m in models):
        raise ValueError("GLM uncertainty requires full rank and positive residual degrees of freedom")
    alpha = 1 - confidence_level

    def collect(extract):
        values = np.stack([np.asarray(extract(m)) for m in models])
        if not np.isfinite(values).all():
            raise ValueError("Nonfinite GLM estimate or interval")
        return values.reshape(*fits.shape, *values.shape[1:])

    return {
        "dimensions": list(fits.dims),
        "coordinates": {d: fits[d].values for d in fits.dims},
        "regressors": design_matrix.regressors,
        "time": data.time.values,
        "units": str(data.pint.units),
        "confidence_level": confidence_level,
        "beta_estimates": collect(lambda m: m.params),
        "residuals": collect(lambda m: m.resid),
        "r_squared": collect(lambda m: m.rsquared),
        "confidence_intervals": collect(lambda m: m.conf_int(alpha=alpha)),
        "prediction_intervals": collect(lambda m: m.get_prediction().conf_int(alpha=alpha, obs=True)),
    }


def _hrf(method, /, brain_surface, seed_vertices, timeseries, stimulus_df, basis_functions, **parameters):
    import pandas as pd
    from cedalion.sim.synthetic_hrf import build_synthetic_hrf_timeseries

    if hasattr(brain_surface, "brain"):
        head = brain_surface
        brain_surface = head.brain.apply_transform(head.t_ijk2ras) if head.crs == "ijk" else head.brain
    spatial = method(brain_surface, seed_vertices, **parameters)
    stim = pd.DataFrame(stimulus_df)
    if stim.empty or not np.isfinite(stim.value).all() or stim.value.max() <= 0:
        raise ValueError("Expected nonempty, positive stimulus events")
    series = build_synthetic_hrf_timeseries(_signal(timeseries), stim, basis_functions, spatial)
    if not np.isfinite(series.pint.dequantify().values).all():
        raise ValueError("Invalid HRF timecourse. Check the event and sampling times.")
    return {"hrf_timecourse": series, "spatial_activation_map": spatial, "stimulus_dataframe": stim}


def _artifacts(method, /, clean_signal, n_artifacts=5, artifact_types=None, timing=None, **parameters):
    import pandas as pd
    from cedalion.sim.synthetic_artifact import random_events_num

    signal = _signal(clean_signal, None)
    if artifact_types is None:
        artifact_types = ["baseline_shift", "spike"]
    if type(n_artifacts) is not int or n_artifacts < 1 or not artifact_types:
        raise ValueError("Expected positive artifact count and at least one artifact type")
    timing = random_events_num(signal.time, n_artifacts, artifact_types) if timing is None else pd.DataFrame(timing)
    if "channel" not in timing:
        timing["channel"] = None
    if (
        timing.empty
        or not np.isfinite(timing[["onset", "duration"]]).all().all()
        or (timing.duration <= 0).any()
        or (timing.onset < signal.time.values[0]).any()
        or (timing.onset + timing.duration > signal.time.values[-1]).any()
        or not timing.trial_type.isin(artifact_types).all()
    ):
        raise ValueError("Invalid or out-of-range artifact timing")
    result = method(signal, len(timing), artifact_types, timing=timing, **parameters)
    mask = result != signal
    if not mask.any() or not np.isfinite(result.pint.dequantify().values).all():
        raise ValueError("Artifact injection did not produce a valid signal change")
    return {"signal_with_artifacts": result, "artifact_mask": mask, "artifact_parameters": timing}


def _tissue(method, /, segmentation_masks, wavelengths):
    import xarray as xr

    if isinstance(segmentation_masks, list):
        segmentation_masks = xr.DataArray(
            np.arange(1, len(segmentation_masks) + 1)[:, None],
            dims=["segmentation_type", "label"],
            coords={"segmentation_type": segmentation_masks},
        )
    if hasattr(segmentation_masks, "segmentation_masks"):
        segmentation_masks = segmentation_masks.segmentation_masks
    properties = method(segmentation_masks, wavelengths)
    labels = ["background"] + [""] * (len(properties) - 1)
    for name in segmentation_masks.segmentation_type.values:
        labels[int(segmentation_masks.sel(segmentation_type=name).max())] = str(name)
    return {
        "tissue_labels": labels,
        "wavelengths_nm": wavelengths,
        "absorption_coefficient": properties[:, 0],
        "reduced_scattering_coefficient": properties[:, 1] * (1 - properties[:, 2]),
        "refractive_index": properties[:, 3],
        "coefficient_units": "1/mm",
        "wavelength_dependent": False,
        "optical_properties": properties,
    }


def _decompose(name, method, /, fnirs_data, chromophore=None, **parameters):
    x = _signal(fnirs_data)
    if chromophore is not None:
        x = x.sel(chromo=chromophore, drop=True)
    if name == "spoc_decomposition":
        return method(x, return_components=True, **parameters)
    if name == "multimodal_decomposition":
        if parameters.get("method", "MSPoC").upper() not in {"MSPOC", "TCCA"}:
            raise ValueError("Paired multimodal components require MSPoC or tCCA")
        return method(x, **parameters)
    from fnirs_flow.adapters.cedalion_steps import _decomposition_matrix

    matrix = _decomposition_matrix(x)
    if not matrix.size:
        raise ValueError("ICA requires nonempty channels and samples")
    weights = method(matrix, **parameters)
    if weights.shape != (len(matrix), len(matrix)) or not np.isfinite(weights).all():
        raise ValueError("ICA returned invalid weights")
    if np.linalg.matrix_rank(weights) != len(matrix):
        raise ValueError("ICA returned a rank-deficient unmixing matrix")
    mixing = np.linalg.inv(weights)
    if not np.isfinite(mixing).all():
        raise ValueError("ICA returned a nonfinite mixing matrix")
    components = finite_matmul(weights, matrix)
    # Full rank alone does not guarantee a useful inverse. Require the round
    # trip to retain half the float64 precision at each channel's own scale.
    peak = np.max(np.abs(matrix), axis=1)
    error = np.max(np.abs(finite_matmul(mixing, components) - matrix), axis=1)
    if np.any(error > np.sqrt(np.finfo(float).eps) * peak):
        raise ValueError("ICA reconstruction is unstable. Check for nearly dependent channels.")
    return {
        "independent_components": components,
        "unmixing_matrix": weights,
        "mixing_matrix": mixing,
        "channel_names": x.channel.values if hasattr(x, "channel") else np.arange(len(matrix)),
    }


def execute_method(name, method, observations, parameters):
    """Accept an input_data packet, or a primary object plus named arguments."""
    import pandas as pd

    p = dict(parameters)
    args = []
    if isinstance(observations, dict) and "sensitivity_matrix" in observations and name == "reconstruct_image":
        observations = observations["sensitivity_matrix"]
    if isinstance(observations, dict):
        if p.keys() & observations.keys():
            raise ValueError("Duplicate configured and connected Cedalion inputs")
        p.update(observations)
    elif observations is not None and not (
        hasattr(observations, "get_timeseries") and name in {"create_glm_basis_function", "create_head_model"}
    ):
        args.append(observations)
    targeted = {
        "run_forward_model": _forward,
        "get_tissue_properties": _tissue,
        "generate_synthetic_hrf": _hrf,
        "generate_synthetic_artifacts": _artifacts,
        "fit_glm": _fit,
    }
    try:
        if name in targeted:
            return targeted[name](method, *args, **p)
        if name in {"spoc_decomposition", "ica_decomposition", "multimodal_decomposition"}:
            return _decompose(name, method, *args, **p)
        if name == "reconstruct_image":
            if p.setdefault("recon_mode", "conc") not in {"conc", "mua2conc"}:
                raise ValueError("ConcentrationImage requires conc or mua2conc")
            p["od_data"] = _signal(p["od_data"], "od")
        if name == "create_glm_design_matrix":
            if args and callable(args[0]):
                p["basis_functions"] = args.pop()
            if "stimulus_df" in p:
                p["stimulus_df"] = pd.DataFrame(p["stimulus_df"])
            p["timeseries"] = _signal(p["timeseries"])
        return method(*args, **p)
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError(f"Invalid inputs for {name}: {exc}") from exc


def scientific_view(value):
    """Represent live Cedalion objects without serializing Python runtime state."""
    from cedalion.dot.head_model import TwoSurfaceHeadModel
    from cedalion.models.glm.basis_functions import TemporalBasisFunction
    from cedalion.models.glm.design_matrix import DesignMatrix

    if isinstance(value, DesignMatrix):
        return {"common": value.common, "channel_wise": value.channel_wise, "regressors": value.regressors}
    if isinstance(value, TemporalBasisFunction):
        return {"basis": type(value).__name__, "parameters": {k: str(v) for k, v in vars(value).items()}}
    if isinstance(value, TwoSurfaceHeadModel):
        result = {
            "crs": value.crs,
            "landmarks": value.landmarks,
            "ijk_to_ras": value.t_ijk2ras,
            "segmentation_masks": value.segmentation_masks,
        }
        for key in ("brain", "scalp"):
            mesh = getattr(value, key).mesh
            mapping = getattr(value, "voxel_to_vertex_" + key).tocoo()
            result[key] = {
                "vertices": np.asarray(mesh.vertices),
                "faces": np.asarray(mesh.faces),
                "voxel_map": [mapping.row, mapping.col, mapping.data, mapping.shape],
            }
        return result
    raise ValueError(f"Unsupported Cedalion result {type(value).__name__}")
