"""MNE-NIRS preprocessing and quality-control operations."""

from __future__ import annotations

from fractions import Fraction
from typing import Any, cast

import numpy as np

from fnirs_flow.analysis.contrasts import contrast_covariance, weighted_estimates
from fnirs_flow.analysis.hrf import canonical_hrf as _canonical_hrf


class GLMInputDataError(ValueError):
    """Raised when first-level GLM input contains non-finite values."""

    def __init__(self, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.details = details


__all__ = [
    "block_averaging",
    "build_design_matrix",
    "channel_output",
    "estimate_contrast",
    "first_level_glm",
    "roi_output",
]


def _finite_average(values: Any) -> float:
    return float(sum(Fraction(float(x)) for x in values) / len(values))


def _valid_indices(indices: list[Any]) -> bool:
    return len(set(indices)) == len(indices) and all(
        isinstance(i, (int, np.integer)) and not isinstance(i, (bool, np.bool_)) and i >= 0 for i in indices
    )


def block_averaging(
    data: np.ndarray,
    events: np.ndarray,
    sfreq: float = 10.0,
    baseline_window: tuple[float, float] = (-5.0, 0.0),
    response_window: tuple[float, float] = (0.0, 20.0),
    baseline_correction: str = "mean",
) -> dict[str, Any]:
    """Average haemodynamic responses across trials/blocks.

    Evidence: 78 studies in literature report block averaging.

    Args:
        data: Haemoglobin data (channels x samples)
        events: Event array (n_events x 3) with [sample, duration, event_id]
        sfreq: Sampling frequency in Hz
        baseline_window: Baseline window in seconds (start, end)
        response_window: Response window in seconds (start, end)
        baseline_correction: Baseline correction method ('mean' or 'zscore')

    Returns:
        Dictionary with average response and metadata
    """
    data = np.asarray(data, dtype=float)
    if data.ndim != 2 or not data.size or not np.isfinite(data).all():
        raise ValueError("Block averaging requires a finite channels-by-time matrix.")
    if events.ndim != 2 or events.shape[1] != 3:
        raise ValueError("Block averaging events require sample, duration and event ID columns.")
    samples = events[:, 0]
    if not np.isfinite(events).all() or np.any(events != np.floor(events)) or np.any(events[:, 1] < 0):
        raise ValueError("Block averaging requires integer event samples and IDs and nonnegative durations.")
    if (
        not np.isfinite([sfreq, *baseline_window, *response_window]).all()
        or sfreq <= 0 or baseline_window[1] > 0 or response_window[0] < 0
    ):
        raise ValueError("Use finite windows with a pre-event baseline and a post-event response.")
    if baseline_correction not in {"mean", "zscore"}:
        raise ValueError("baseline_correction must be 'mean' or 'zscore'.")
    bounds = [float(bound) * float(sfreq) for bound in (*baseline_window, *response_window)]
    if not np.isfinite(bounds).all():
        raise ValueError("Block windows exceed the numeric range.")
    baseline_start, baseline_end, response_start, response_end = map(round, bounds)
    if baseline_start >= baseline_end or response_start >= response_end:
        raise ValueError("Baseline and response windows must each contain at least one sample.")

    epochs = []
    for sample in map(int, samples):
        bl_start, bl_end = sample + baseline_start, sample + baseline_end
        start, end = sample + response_start, sample + response_end
        if bl_start < 0 or end > data.shape[1]:
            continue
        baseline = data[:, bl_start:bl_end]
        response = data[:, start:end]
        if baseline_correction == "zscore":
            if np.any(np.all(baseline == baseline[:, :1], axis=1)):
                raise ValueError("Z-scored block averaging requires nonconstant trial baselines.")
            powers = np.frexp(np.max(np.abs(baseline), axis=1, keepdims=True))[1]
            baseline = np.ldexp(baseline, -powers)
            with np.errstate(over="ignore"):
                response = np.ldexp(response, -powers)
            centered = baseline - baseline[:, :1]
            epoch = (response - baseline[:, :1]) - centered.mean(axis=1, keepdims=True)
            with np.errstate(over="ignore"):
                epoch /= centered.std(axis=1, keepdims=True)
        else:
            # Preserve the reference order of operations for nearly equal trials.
            powers = np.frexp(np.max(np.abs(baseline), axis=1, keepdims=True))[1]
            mean = np.ldexp(np.ldexp(baseline, -powers).mean(axis=1, keepdims=True), powers)
            with np.errstate(over="ignore"):
                epoch = response - mean
        if not np.isfinite(epoch).all():
            raise ValueError("Block response exceeds the numeric range.")
        epochs.append(epoch)
    if not epochs:
        raise ValueError("No events have both a complete baseline and response window.")

    epoch_array = np.stack(epochs)
    n_trials = len(epochs)
    powers = np.frexp(np.max(np.abs(epoch_array), axis=0))[1]
    scaled = np.ldexp(epoch_array, -powers)
    with np.errstate(over="ignore"):
        std = np.ldexp(scaled.std(axis=0, ddof=1), powers) if n_trials > 1 else None
        average = np.ldexp(scaled.mean(axis=0), powers)
    if std is not None and not np.isfinite(std).all():
        raise ValueError("Block dispersion exceeds the numeric range.")
    cancellation = np.abs(average) < 1e-7 * np.max(np.abs(epoch_array), axis=0)
    for channel, sample in zip(*np.nonzero(cancellation | ~np.isfinite(average)), strict=True):
        average[channel, sample] = _finite_average(epoch_array[:, channel, sample])
    return {
        "average": average,
        "std": std,
        "sem": std / np.sqrt(n_trials) if std is not None else None,
        "n_trials": n_trials,
        "n_channels": data.shape[0],
        "n_excluded_trials": len(samples) - n_trials,
        "epoch_length": response_end - response_start,
        "sfreq": sfreq,
        "time_axis": np.arange(response_start, response_end) / sfreq,
    }


# ============================================================================
# GLM ANALYSIS (from MNE-NIRS)
# ============================================================================


def stimulus_sample_bounds(onset: int, duration: int, n_samples: int) -> tuple[int, int] | None:
    """Return the half-open interval assigned to the GLM stimulus regressor."""
    if not np.isfinite([onset, duration]).all() or int(onset) != onset or int(duration) != duration:
        raise ValueError("Event onset and duration must be finite integer sample counts")
    start = max(0, int(onset))
    if duration < 0:
        raise ValueError("Event duration must be nonnegative")
    end = min(int(onset) + max(1, int(duration)), n_samples)
    return (start, end) if start < end else None


def build_design_matrix(
    raw: Any,
    events: np.ndarray,
    event_id: dict[str, int],
    sfreq: float,
    hrf_model: str = "glover",
    drift_order: int = 1,
    high_pass: float = 0.01,
) -> dict[str, Any]:
    """Build a GLM design matrix from events.

    Args:
        raw: MNE Raw object (used for time axis)
        events: MNE events array (n_events, 3)
        event_id: Mapping of condition names to event IDs
        sfreq: Sampling frequency
        hrf_model: HRF model type ('glover' or 'spm')
        drift_order: Drift polynomial order
        high_pass: High-pass filter cutoff for drift removal

    Returns:
        Dictionary with design matrix and metadata
    """
    if events.ndim != 2 or events.shape[1] < 3:
        raise ValueError("events must be an (n_events, 3) array")
    if not np.isfinite(sfreq) or sfreq <= 0:
        raise ValueError("sfreq must be positive")
    if not np.isfinite(events[:, :3]).all() or np.any(events[:, :3] != np.floor(events[:, :3])):
        raise ValueError("GLM event samples, durations and identifiers must be finite integers")
    if (len(set(event_id.values())) != len(event_id)
            or any(isinstance(code, (bool, np.bool_)) or not isinstance(code, (int, np.integer))
                   for code in event_id.values())
            or not set(events[:, 2]).issubset(event_id.values())):
        raise ValueError("GLM event identifiers must be unique integers and cover the input events")
    if (isinstance(drift_order, (bool, np.bool_)) or not isinstance(drift_order, (int, np.integer))
            or drift_order < 0 or not 0 <= high_pass < sfreq / 2):
        raise ValueError("GLM requires a nonnegative integer drift order and high-pass below Nyquist.")

    # Build duration-aware stimulus functions, then convolve with the selected
    # canonical HRF. The second events column stores duration in samples for
    # fnirs-flow. Integrate sustained stimuli in seconds and preserve unit impulses.
    n_samples = len(raw.times)
    n_conditions = len(event_id)
    hrf = _canonical_hrf(sfreq, hrf_model)
    condition_columns: list[np.ndarray] = []

    for cond_name, cond_id in event_id.items():
        stimulus = np.zeros(n_samples, dtype=float)
        mask = events[:, 2] == cond_id
        for onset_sample, duration_samples in events[mask, :2]:
            bounds = stimulus_sample_bounds(onset_sample, duration_samples, n_samples)
            if bounds is not None:
                start, end = bounds
                stimulus[start:end] += 1.0 if duration_samples == 0 else 1.0 / sfreq
        condition_columns.append(np.convolve(stimulus, hrf, mode="full")[:n_samples])

    regressor_names = list(event_id.keys())
    nuisance_columns: list[np.ndarray] = []
    sample_axis = np.linspace(-1.0, 1.0, n_samples)
    for degree in range(1, max(0, drift_order) + 1):
        nuisance_columns.append(sample_axis**degree)
        regressor_names.append(f"drift_{degree}")

    duration_seconds = n_samples / sfreq
    n_cosines = max(0, int(np.floor(2 * duration_seconds * max(0.0, high_pass))))
    sample_numbers = np.arange(n_samples, dtype=float) + 0.5
    for harmonic in range(1, n_cosines + 1):
        nuisance_columns.append(np.cos(np.pi * sample_numbers * harmonic / n_samples))
        regressor_names.append(f"high_pass_{harmonic}")

    columns = [*condition_columns, *nuisance_columns, np.ones(n_samples)]
    regressor_names.append("constant")
    if len(set(regressor_names)) != len(regressor_names):
        raise ValueError("Condition names must be distinct from the generated GLM regressors.")
    X = np.column_stack(columns)

    return {
        "design_matrix": X,
        "stimulus_scaling": "seconds_or_unit_impulse_v1",
        "n_samples": n_samples,
        "n_conditions": n_conditions,
        "conditions": list(event_id.keys()),
        "regressor_names": regressor_names,
        "n_regressors": X.shape[1],
        "hrf_model": hrf_model,
        "drift_order": drift_order,
        "high_pass": high_pass,
        "sfreq": sfreq,
    }


def qc_exclusion_indices(raw: Any, report: dict[str, Any]) -> list[int]:
    """Transfer a named measurement mask to paired Hb channels without reindexing data."""
    if not isinstance(report, dict):
        raise ValueError("QC_REPORT_REQUIRED: bind a named channel report")
    names = report.get("channel_names", [])
    mask = report.get("bad_channel_mask", [])
    if (not names or len(names) != len(mask) or len(set(names)) != len(names)
            or any(not isinstance(bad, (bool, np.bool_)) for bad in mask)):
        raise ValueError("QC_MASK_INVALID: require one flag per unique channel name")
    pairs = [name.rsplit(" ", 1)[0] for name in names]
    hb_pairs = [name.rsplit(" ", 1)[0] for name in raw.ch_names]
    if set(pairs) != set(hb_pairs):
        raise ValueError("QC_PAIR_MISMATCH: the QC and Hb source-detector sets differ")
    bad_pairs = {pair for pair, bad in zip(pairs, mask, strict=True) if bad}
    return [i for i, pair in enumerate(hb_pairs) if pair in bad_pairs]


def first_level_glm(
    raw: Any,
    design_matrix: dict[str, Any],
    hrf_model: str = "glover",
    noise_model: str = "ols",
    nonfinite_policy: str = "error",
) -> dict[str, Any]:
    """Fit a first-level GLM.

    Args:
        raw: MNE Raw object with haemoglobin channels
        design_matrix: Output from build_design_matrix
        hrf_model: HRF model type
        noise_model: Ordinary least squares ('ols') or Prais-Winsten AR(1) ('ar1')
        nonfinite_policy: ``error`` fails closed and records input quality;
            ``drop_channels`` explicitly excludes affected channels while
            retaining their original channel indices in downstream outputs.

    Returns:
        Dictionary with GLM results (beta maps, statistics)
    """
    requested_hrf = hrf_model
    # X has already been constructed. A downstream option cannot change its basis.
    hrf_model = design_matrix.get("hrf_model", requested_hrf)
    data = raw.get_data()
    short_channels = set(design_matrix.get("short_channel_indices", ()))
    qc_excluded = set(design_matrix.get("qc_excluded_indices", ()))
    excluded = short_channels | qc_excluded
    if any(isinstance(i, (bool, np.bool_)) or not isinstance(i, (int, np.integer))
           or not 0 <= i < data.shape[0] for i in excluded):
        raise ValueError("GLM excluded channel indices must address original signal rows.")
    channel_indices = [index for index in range(data.shape[0]) if index not in excluded]
    if qc_excluded and not channel_indices:
        raise ValueError("QC_NO_USABLE_PAIRS: all GLM channels excluded")
    if not channel_indices:
        raise ValueError("The Task GLM requires at least one non-short channel.")
    if short_channels:
        from fnirs_flow.adapters.mne_nirs_nuisance import nuisance_signal_identity

        if not design_matrix.get("short_channel_input_identity") or (
            design_matrix["short_channel_input_identity"] != nuisance_signal_identity(raw, data)
        ):
            raise ValueError("The nuisance design and GLM must consume the same haemoglobin recording and channels.")
    if excluded:
        data = data[channel_indices]
    X = np.asarray(design_matrix["design_matrix"], dtype=float)
    if X.ndim != 2 or X.shape[0] != data.shape[1] or X.shape[1] == 0:
        raise ValueError("GLM design matrix requires one row per sample and at least one regressor")

    finite_mask = np.isfinite(data)
    data_quality: dict[str, Any] = {
        "status": "passed",
        "nonfinite_policy": nonfinite_policy,
        "nonfinite_value_count": 0,
        "affected_channel_count": 0,
        "affected_channel_indices": [],
        "excluded_channel_indices": sorted(excluded),
    }
    if not finite_mask.all():
        affected_channels = [channel_indices[index] for index in np.flatnonzero(~finite_mask.all(axis=1))]
        details = {
            "status": "failed",
            "reason": "non_finite_haemoglobin_data",
            "nonfinite_value_count": int((~finite_mask).sum()),
            "affected_channel_count": len(affected_channels),
            "affected_channel_indices": affected_channels,
            "n_channels": int(data.shape[0]),
            "n_samples": int(data.shape[1]),
            "nonfinite_policy": nonfinite_policy,
        }
        if nonfinite_policy == "drop_channels":
            keep = finite_mask.all(axis=1)
            if not keep.any():
                details["reason"] = "no_finite_haemoglobin_channels"
                raise GLMInputDataError("GLM input has no fully finite channels", details)
            channel_indices = [index for index, usable in zip(channel_indices, keep, strict=True) if usable]
            data = data[keep]
            data_quality = {
                **details,
                "status": "adjusted",
                "reason": "non_finite_channels_dropped",
                "excluded_channel_indices": sorted(excluded.union(affected_channels)),
                "included_channel_count": len(channel_indices),
            }
        elif nonfinite_policy == "error":
            raise GLMInputDataError(
                "GLM input data contains non-finite values "
                f"(count={details['nonfinite_value_count']}, "
                f"affected_channels={details['affected_channel_count']})",
                details,
            )
        else:
            raise ValueError("nonfinite_policy must be 'error' or 'drop_channels'")
    elif nonfinite_policy not in {"error", "drop_channels"}:
        raise ValueError("nonfinite_policy must be 'error' or 'drop_channels'")
    if qc_excluded:
        data_quality.update(status="adjusted", qc_excluded_indices=sorted(qc_excluded),
                            included_channel_count=len(channel_indices))
    n_channels = data.shape[0]
    types = raw.get_channel_types() if hasattr(raw, "get_channel_types") else []
    chromophores = [types[i] if i < len(types) and types[i] in {"hbo", "hbr"} else "" for i in channel_indices]
    if not np.isfinite(X).all():
        raise ValueError("GLM design matrix contains non-finite values")
    if X.shape[0] <= X.shape[1]:
        raise ValueError("GLM requires more samples than regressors")
    requested_noise_model = str(noise_model).strip().casefold()
    if requested_noise_model not in {"ols", "ar1"}:
        raise ValueError(f"noise_model must be 'ols' or 'ar1', got {noise_model!r}")

    if requested_noise_model == "ar1":
        from fnirs_flow.analysis.first_level_solvers import fit_first_level

        descriptions = getattr(getattr(raw, "annotations", None), "description", ())
        if any(str(description).strip().casefold() in {"bad boundary", "edge boundary"}
               for description in descriptions):
            raise ValueError("AR(1) requires a contiguous recording without boundary annotations.")

        ar_betas: list[np.ndarray] = []
        ar_stats: list[np.ndarray] = []
        ar_residuals: list[np.ndarray] = []
        ar_covariances: list[np.ndarray] = []
        ar_factors: list[np.ndarray] = []
        ar_rhos: list[float | None] = []
        ar_iterations: list[int] = []
        ar_df = X.shape[0] - X.shape[1]
        for channel_index, row in zip(channel_indices, data, strict=True):
            # Fit in unit-scale space so rho and convergence are independent of
            # the haemoglobin concentration unit. Convert back for the outputs.
            scale = float(np.max(np.abs(row))) or 1.0
            try:
                fit = fit_first_level(row / scale, X, solver_requested="ar1")
            except (ValueError, np.linalg.LinAlgError) as exc:
                raise ValueError(f"AR(1) fit failed for channel index {channel_index}: {exc}") from exc
            if fit["df"] != ar_df:
                raise ValueError(f"AR(1) whitening made the design rank deficient for channel index {channel_index}.")
            with np.errstate(over="ignore"):
                beta = np.asarray(fit["beta"], dtype=float) * scale
                covariance = (np.asarray(fit["covariance"], dtype=float) * scale) * scale
                residuals = np.asarray(fit["residuals"], dtype=float) * scale
                factors = np.asarray(fit["covariance_factor"], dtype=float) * scale
            if not all(np.isfinite(value).all() for value in (beta, covariance, residuals, factors)):
                raise ValueError(f"AR(1) fit exceeds the numeric range for channel index {channel_index}.")
            ar_betas.append(beta)
            ar_stats.append(np.asarray(fit["statistic"], dtype=float))
            ar_residuals.append(residuals)
            ar_covariances.append(covariance)
            ar_factors.append(factors)
            ar_rhos.append(float(cast(Any, fit["ar1_rho"])) if fit["ar1_rho_estimable"] else None)
            ar_iterations.append(int(cast(Any, fit["ar_iterations"])))
        return {
            "betas": np.asarray(ar_betas),
            "t_stats": np.asarray(ar_stats),
            "residuals": np.asarray(ar_residuals),
            "covariances": np.asarray(ar_covariances),
            "covariance_factors": np.asarray(ar_factors),
            "n_channels": n_channels,
            "channel_indices": channel_indices,
            "chromophores": chromophores,
            "n_conditions": len(design_matrix.get("conditions", [])),
            "n_regressors": X.shape[1],
            "conditions": design_matrix["conditions"],
            "regressor_names": design_matrix.get("regressor_names", []),
            "df": ar_df,
            "hrf_model": hrf_model,
            "requested_hrf_model": requested_hrf,
            "noise_model": requested_noise_model,
            "ar1_rho": ar_rhos,
            "ar1_iterations": ar_iterations,
            "covariance_method": "model_based_prais_winsten",
            "data_quality": data_quality,
        }

    # Scale columns and responses independently. A change of units must not
    # change the numerical rank or t statistics of a short-channel PCA design.
    # Exact powers of two preserve small differences between nearly equal columns.
    _, exponents = np.frexp(np.max(np.abs(X), axis=0))
    column_scale = np.ldexp(1.0, exponents - 1)
    data_scale = np.max(np.abs(data), axis=1, keepdims=True)
    data_scale[data_scale == 0] = 1.0
    scaled_data = data / data_scale
    u, singular, vt = np.linalg.svd(X / column_scale, full_matrices=False)
    cutoff = max(X.shape) * np.finfo(float).eps * singular[0]
    if singular[-1] <= cutoff:
        raise ValueError("GLM design matrix is rank deficient. Check missing or identical condition regressors.")

    # Use the same singular directions for the fit and the diagonal of
    # (X'X)^-1. Project in the orthogonal basis to avoid cancellation in X beta.
    projected = np.einsum("cn,nk->ck", scaled_data, u)
    basis = vt.T / singular
    scaled_betas = np.einsum("ck,rk->cr", projected, basis)
    scaled_residuals = scaled_data - np.einsum("ck,nk->cn", projected, u)
    mantissa, power = np.frexp(data_scale)
    with np.errstate(over="ignore"):
        betas = np.ldexp(scaled_betas * mantissa, power - (exponents - 1))
        residuals = scaled_residuals * data_scale
    df = X.shape[0] - X.shape[1]
    residual_norm = np.linalg.norm(scaled_residuals, axis=1)
    sigma = residual_norm / np.sqrt(df)
    se = sigma[:, None] * np.linalg.norm(basis, axis=1)
    # Projection roundoff accumulates over long recordings. Compare norms
    # per channel so the decision is independent of concentration units.
    tolerance = np.finfo(float).eps * max(32.0, 8.0 * np.sqrt(X.shape[0]))
    perfect = residual_norm <= tolerance * np.linalg.norm(scaled_data, axis=1)
    t_stats = np.divide(
        scaled_betas, se, out=np.full_like(scaled_betas, np.nan), where=(se > 0) & ~perfect[:, None],
    )
    if perfect.any():
        data_quality["not_estimable_channel_indices"] = [channel_indices[i] for i in np.flatnonzero(perfect)]
    if not np.isfinite(betas).all() or not np.isfinite(residuals).all() or not np.isfinite(t_stats[~perfect]).all():
        raise ValueError("OLS fit exceeds the numeric range.")

    return {
        "betas": betas,
        "t_stats": t_stats,
        "residuals": residuals,
        "n_channels": n_channels,
        "channel_indices": channel_indices,
        "chromophores": chromophores,
        "n_conditions": len(design_matrix.get("conditions", [])),
        "n_regressors": X.shape[1],
        "conditions": design_matrix["conditions"],
        "regressor_names": design_matrix.get("regressor_names", []),
        "df": df,
        "hrf_model": hrf_model,
        "requested_hrf_model": requested_hrf,
        "noise_model": requested_noise_model,
        "data_quality": data_quality,
    }


def estimate_contrast(
    glm_result: dict[str, Any],
    contrasts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Estimate linear contrasts from GLM results.

    Args:
        glm_result: Output from first_level_glm
        contrasts: List of contrast definitions, each with 'name', 'weights'

    Returns:
        Dictionary with contrast results
    """
    betas = np.asarray(glm_result["betas"], dtype=float)
    if betas.ndim != 2 or not betas.size or not np.isfinite(betas).all():
        raise ValueError("Contrast estimation requires a finite channels-by-regressors beta matrix.")
    n_channels = glm_result["n_channels"]
    channel_indices = list(glm_result.get("channel_indices", range(n_channels)))
    n_conditions = glm_result.get("n_conditions", len(glm_result.get("conditions", [])))
    n_regressors = glm_result.get("n_regressors", betas.shape[1])
    model_conditions = [str(value) for value in glm_result.get("conditions", [])]
    regressor_names = [str(value) for value in glm_result.get("regressor_names", [])]
    if (any(isinstance(size, (bool, np.bool_)) or not isinstance(size, (int, np.integer))
            for size in (n_channels, n_conditions, n_regressors))
            or betas.shape != (n_channels, n_regressors) or len(channel_indices) != n_channels
            or not _valid_indices(channel_indices) or n_conditions != len(model_conditions)):
        raise ValueError("GLM contrast dimensions and original channel indices must match the beta matrix.")
    if ((regressor_names and len(regressor_names) != n_regressors)
            or len(set(regressor_names)) != len(regressor_names)
            or len(set(model_conditions)) != len(model_conditions)):
        raise ValueError("GLM contrast names must be unique and aligned to the model.")

    contrast_names = [str(item.get("name", "unknown")) for item in contrasts]
    if len(set(contrast_names)) != len(contrast_names):
        raise ValueError("Contrast names must be unique to identify channel results.")
    contrast_results = []

    for contrast in contrasts:
        name = contrast.get("name", "unknown")
        source_weights = list(contrast.get("weights", []))
        source_conditions = [str(value) for value in contrast.get("conditions", [])]
        weights: np.ndarray
        if source_conditions:
            if len(set(source_conditions)) != len(source_conditions):
                raise ValueError(f"Contrast '{name}' contains duplicate conditions.")
            if len(source_weights) != len(source_conditions):
                raise ValueError(
                    f"Contrast '{name}' has {len(source_weights)} weights for "
                    f"{len(source_conditions)} named conditions"
                )
            missing = [condition for condition in source_conditions if condition not in regressor_names]
            if missing:
                raise ValueError(f"Contrast '{name}' references unknown conditions: {missing}")
            weights = np.zeros(n_regressors, dtype=float)
            for condition, weight in zip(source_conditions, source_weights, strict=True):
                weights[regressor_names.index(condition)] = float(weight)
        elif len(source_weights) == n_conditions and model_conditions:
            weights = np.zeros(n_regressors, dtype=float)
            for condition, weight in zip(model_conditions, source_weights, strict=True):
                if condition not in regressor_names:
                    raise ValueError(f"GLM condition '{condition}' is absent from regressor_names")
                weights[regressor_names.index(condition)] = float(weight)
        elif len(source_weights) == n_regressors:
            weights = np.asarray(source_weights, dtype=float)
        else:
            raise ValueError(
                f"Contrast '{name}' has {len(source_weights)} weights; expected "
                f"{n_conditions} condition weights or {n_regressors} regressor weights"
            )

        if weights.shape != (betas.shape[1],) or not np.isfinite(weights).all():
            raise ValueError(f"Contrast '{name}' must use finite weights.")
        if not weights.any():
            raise ValueError(f"Contrast '{name}' cannot have all-zero weights.")
        c_betas = weighted_estimates(weights[None, :], betas)[0]
        result = {
            "name": name,
            "weights": weights.tolist(),
            "contrast_values": c_betas,
            "n_channels": n_channels,
            "channel_indices": channel_indices,
        }
        if glm_result.get("noise_model") == "ar1":
            from scipy import stats

            covariance = np.asarray(glm_result["covariances"], dtype=float)
            if covariance.shape != (n_channels, n_regressors, n_regressors) or not np.isfinite(covariance).all():
                raise ValueError("AR(1) contrast estimation requires finite coefficient covariance for each channel.")
            if "covariance_factors" in glm_result:
                factors = np.asarray(glm_result["covariance_factors"], dtype=float)
                if factors.shape != covariance.shape or not np.isfinite(factors).all():
                    raise ValueError("AR(1) covariance factors do not match the model.")
                projection = weighted_estimates(weights[None, :], factors.transpose(0, 2, 1).reshape(-1, n_regressors))
                with np.errstate(over="ignore"):
                    standard_errors = np.hypot.reduce(projection.reshape(n_channels, n_regressors), axis=1)
            else:
                exponent = np.frexp(np.max(np.abs(weights)))[1]
                contrast_weights = np.ldexp(weights[None, :], -exponent)
                variances = contrast_covariance(covariance, contrast_weights, contrast_weights)[:, 0, 0]
                if not np.isfinite(variances).all() or (variances < 0).any():
                    raise ValueError(f"Contrast '{name}' produced an invalid variance.")
                with np.errstate(over="ignore"):
                    standard_errors = np.ldexp(np.sqrt(variances), exponent)
            if not np.isfinite(standard_errors).all():
                raise ValueError("AR(1) contrast standard error exceeds the numeric range.")
            with np.errstate(over="ignore"):
                statistics = np.divide(
                    c_betas, standard_errors, out=np.full_like(c_betas, np.nan), where=standard_errors > 0,
                )
            if np.isinf(statistics).any():
                raise ValueError("AR(1) contrast statistic exceeds the numeric range.")
            df = glm_result["df"]
            if (isinstance(df, (bool, np.bool_)) or not isinstance(df, (int, float, np.integer, np.floating))
                    or not np.isfinite(df) or df < 1 or int(df) != df):
                raise ValueError("AR(1) inference requires positive integral degrees of freedom.")
            df = int(df)
            result.update({
                "standard_error": standard_errors,
                "t_statistic": statistics,
                "p_value": 2 * stats.t.sf(np.abs(statistics), df),
                "df": df,
            })
        contrast_results.append(result)

    return {
        "contrasts": contrast_results,
        "n_contrasts": len(contrasts),
        "n_channels": n_channels,
        "channel_indices": channel_indices,
        "chromophores": glm_result.get("chromophores", []),
        "conditions": glm_result.get("conditions", []),
    }


def channel_output(contrast_result: dict[str, Any]) -> dict[str, Any]:
    """Export channel-level results.

    Args:
        contrast_result: Output from estimate_contrast

    Returns:
        Dictionary with channel-level results table
    """
    channels = []
    channel_indices = list(contrast_result.get("channel_indices", range(contrast_result["n_channels"])))
    chromophores = contrast_result.get("chromophores", [])
    rows = contrast_result["contrasts"]
    if (len(channel_indices) != contrast_result["n_channels"] or not _valid_indices(channel_indices)
            or len(rows) != contrast_result["n_contrasts"] or len({str(row["name"]) for row in rows}) != len(rows)
            or any(list(row.get("channel_indices", channel_indices)) != channel_indices
                   or np.shape(row["contrast_values"]) != (len(channel_indices),) for row in rows)):
        raise ValueError("Channel indices, estimates, and unique contrast names must align.")
    if chromophores and len(chromophores) != len(channel_indices):
        raise ValueError("Channel types and contrast rows must align")
    for i, original_index in enumerate(channel_indices):
        ch_data: dict[str, Any] = {"channel_idx": original_index}
        if chromophores and chromophores[i]:
            ch_data["chromophore"] = chromophores[i]
        for contrast in contrast_result["contrasts"]:
            name = contrast["name"]
            ch_data[f"{name}_beta"] = float(contrast["contrast_values"][i])
            if "t_statistic" in contrast:
                for field in ("standard_error", "t_statistic", "p_value"):
                    value = float(contrast[field][i])
                    ch_data[f"{name}_{field}"] = value if np.isfinite(value) else None
                ch_data[f"{name}_df"] = contrast["df"]
        channels.append(ch_data)

    return {
        "channels": channels,
        "n_channels": contrast_result["n_channels"],
        "n_contrasts": contrast_result["n_contrasts"],
    }


def roi_output(
    channel_results: dict[str, Any],
    atlas: str = "mni",
    roi_mapping: dict[str, list[int]] | None = None,
    aggregation: str = "mean",
) -> dict[str, Any]:
    """Export ROI-level results by averaging channels within ROIs.

    Args:
        channel_results: Output from channel_output
        atlas: Atlas name for ROI mapping
        roi_mapping: Optional mapping of ROI names to channel indices.
                     If None, returns empty results with warning.

    Returns:
        Dictionary with ROI-level results
    """
    if aggregation != "mean":
        raise ValueError("roi_output currently supports only aggregation='mean'")
    if roi_mapping is None:
        return {
            "rois": [],
            "n_rois": 0,
            "atlas": atlas,
            "warning": "No ROI mapping provided. Only channel-level results available.",
        }

    channels = channel_results["channels"]
    if not _valid_indices([channel.get("channel_idx") for channel in channels]):
        raise ValueError("ROI input must contain unique nonnegative channel indices.")
    rois = []
    for roi_name, channel_indices in roi_mapping.items():
        if (
            not isinstance(channel_indices, (tuple, list)) or not channel_indices
            or any(type(index) is not int or index < 0 for index in channel_indices)
            or len(set(channel_indices)) != len(channel_indices)
        ):
            raise ValueError(f"ROI {roi_name!r} must contain unique nonnegative channel indices.")
        selected_channels = [
            channel
            for channel in channels
            if int(channel.get("channel_idx", -1)) in channel_indices
        ]
        if not selected_channels:
            rois.append({"roi_name": roi_name, "n_channels": 0, "status": "no_retained_channels"})
        for kind in sorted({channel.get("chromophore", "") for channel in selected_channels}):
            members = [channel for channel in selected_channels if channel.get("chromophore", "") == kind]
            roi_data: dict[str, Any] = {"roi_name": roi_name, "n_channels": len(members)}
            if kind:
                roi_data["chromophore"] = kind
            for key in sorted({k for channel in members for k in channel if k.endswith("_beta")}):
                values = [channel[key] for channel in members if key in channel]
                if len(values) == len(members) and np.isfinite(values).all():
                    roi_data[f"{key}_mean"] = _finite_average(values)
            rois.append(roi_data)

    return {
        "rois": rois,
        "n_rois": len(rois),
        "atlas": atlas,
        "aggregation": aggregation,
    }
