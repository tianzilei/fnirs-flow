"""MNE-NIRS preprocessing and quality-control operations."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.adapters.mne_nirs_io import require_cw_intensity
from fnirs_flow.flow.operation_parameters import SHORT_CHANNEL_METHODS

__all__ = [
    "beer_lambert_law",
    "cbsi_motion_correction",
    "compute_coefficient_of_variation",
    "compute_snr",
    "detect_bad_channels",
    "filter_raw",
    "ica_motion_correction",
    "notch_filter",
    "optical_density",
    "pca_motion_correction",
    "scalp_coupling_index",
    "short_channel_regression",
    "short_channels",
    "source_detector_distances",
    "spline_motion_correction",
    "temporal_derivative_distribution_repair",
    "wavelet_motion_correction",
]


def optical_density(raw: Any) -> Any:
    """Convert raw intensity to optical density.

    Args:
        raw: MNE Raw object with fnirs_cw_amplitude channels

    Returns:
        MNE Raw object with fnirs_od channels
    """
    try:
        from mne.preprocessing.nirs import optical_density as _od

        require_cw_intensity(raw)
        result = _od(raw)
        if hasattr(result, "_fnirs_flow_acquisition"):
            acquisition = result._fnirs_flow_acquisition
            acquisition["stage"] = "optical_density"
            acquisition["metadata"]["history"] = [*acquisition["metadata"].get("history", []), "optical_density"]
        return result
    except ImportError:
        raise ImportError("MNE-Python is required. Install with: pip install fnirs-flow[mne]") from None


def scalp_coupling_index(
    raw: Any,
    l_freq: float = 0.7,
    h_freq: float = 1.5,
) -> Any:
    """Compute Scalp Coupling Index.

    Args:
        raw: MNE Raw object with fnirs_od channels
        l_freq: Low frequency bound for cardiac band
        h_freq: High frequency bound for cardiac band

    Returns:
        Array of SCI values per channel
    """
    try:
        from mne.preprocessing.nirs import scalp_coupling_index as _sci

        return _sci(raw, l_freq=l_freq, h_freq=h_freq)
    except ImportError:
        raise ImportError("MNE-Python is required. Install with: pip install fnirs-flow[mne]") from None


def temporal_derivative_distribution_repair(raw: Any) -> Any:
    """Apply TDDR motion correction.

    Args:
        raw: MNE Raw object with fnirs_od or haemoglobin channels

    Returns:
        Motion-corrected MNE Raw object
    """
    try:
        from mne.preprocessing.nirs import temporal_derivative_distribution_repair as _tddr

        return _tddr(raw)
    except ImportError:
        raise ImportError("MNE-Python is required. Install with: pip install fnirs-flow[mne]") from None


def beer_lambert_law(raw: Any, ppf: Any = 6.0, sd_distances: Any = None) -> Any:
    """Convert optical density to haemoglobin concentration.

    Args:
        raw: MNE Raw object with fnirs_od channels
        ppf: Partial pathlength factor

    Returns:
        MNE Raw object with HbO/HbR channels
    """
    try:
        from mne.preprocessing.nirs import beer_lambert_law as _bll

        if sd_distances is not None:
            from fnirs_flow.acquisition.mbll import explicit_distance_mbll

            return explicit_distance_mbll(raw, ppf, sd_distances)
        return _bll(raw, ppf=ppf)
    except ImportError:
        raise ImportError("MNE-Python is required. Install with: pip install fnirs-flow[mne]") from None


def source_detector_distances(info: Any) -> Any:
    """Compute source-detector distances.

    Args:
        info: MNE Info object

    Returns:
        Array of distances in meters
    """
    try:
        from mne.preprocessing.nirs import source_detector_distances as _sdd

        return _sdd(info)
    except ImportError:
        raise ImportError("MNE-Python is required. Install with: pip install fnirs-flow[mne]") from None


def short_channels(info: Any, threshold: float = 0.01) -> Any:
    """Identify short-separation channels.

    Args:
        info: MNE Info object
        threshold: Distance threshold in meters

    Returns:
        Boolean array indicating short channels
    """
    try:
        from mne.preprocessing.nirs import short_channels as _sc

        return _sc(info, threshold=threshold)
    except ImportError:
        raise ImportError("MNE-Python is required. Install with: pip install fnirs-flow[mne]") from None


def filter_raw(
    raw: Any,
    l_freq: float | None = None,
    h_freq: float | None = None,
    method: str = "iir",
    **kwargs: Any,
) -> Any:
    """Apply bandpass filter to raw data.

    Args:
        raw: MNE Raw object
        l_freq: Low cutoff frequency
        h_freq: High cutoff frequency
        method: Filter method ('iir' for fast, 'fir' for precise)
        **kwargs: Additional arguments to raw.filter()

    Returns:
        Filtered MNE Raw object (new copy, original unchanged)
    """
    raw = raw.copy()
    if method in {"iir", "scipy_butterworth_sos"}:
        from scipy.signal import butter, sosfiltfilt

        sfreq = raw.info["sfreq"]
        # Build IIR bandpass via second-order sections
        low = l_freq / (sfreq / 2) if l_freq else None
        high = h_freq / (sfreq / 2) if h_freq else None
        if low and high:
            sos = butter(4, [low, high], btype="band", output="sos")
        elif low:
            sos = butter(4, low, btype="high", output="sos")
        elif high:
            sos = butter(4, high, btype="low", output="sos")
        else:
            return raw
        # Reattaching annotations without an absolute origin would add first_time twice.
        raw.load_data().apply_function(
            lambda x: sosfiltfilt(sos, x, axis=-1), picks="all", channel_wise=False,
        )
        # apply_function bypasses MNE's filter metadata update. Preserve the
        # intersection of pass bands so later cardiac QC cannot use removed data.
        with raw.info._unlock():
            raw.info["highpass"] = max(raw.info["highpass"] or 0.0, l_freq or 0.0)
            raw.info["lowpass"] = min(raw.info["lowpass"] or sfreq / 2, h_freq or sfreq / 2)
    elif method == "fir":
        raw.filter(l_freq=l_freq, h_freq=h_freq, **kwargs)
    else:
        raise ValueError("filter implementation must be 'fir', 'iir', or 'scipy_butterworth_sos'")
    return raw


def notch_filter(
    raw: Any,
    freqs: list[float] | None = None,
    method: str = "fir",
    **kwargs: Any,
) -> Any:
    """Apply notch filter to remove line noise.

    Args:
        raw: MNE Raw object
        freqs: Frequencies to notch out (default: [50, 100])
        **kwargs: Additional arguments to raw.notch_filter()

    Returns:
        Filtered MNE Raw object (new copy, original unchanged)
    """
    if freqs is None:
        freqs = [50.0, 100.0]
    raw = raw.copy()
    if method == "scipy_butterworth_sos":
        method = "iir"
    if method not in {"fir", "iir"}:
        raise ValueError("notch filter implementation must be 'fir', 'iir', or 'scipy_butterworth_sos'")
    raw.notch_filter(freqs=freqs, method=method, **kwargs)
    return raw


# ============================================================================
# QC METRICS
# ============================================================================


def _rescale(data: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Scale each finite trace by a power of two before sums or products."""
    exponents = np.frexp(np.max(np.abs(data), axis=-1, keepdims=True))[1]
    return np.ldexp(data, -exponents), exponents


def compute_coefficient_of_variation(
    data: np.ndarray,
) -> np.ndarray:
    """Compute Coefficient of Variation for signal quality assessment.

    Args:
        data: Signal data array (channels x samples)
    Returns:
        Array of CV values per channel
    """
    data = np.asarray(data, dtype=float)
    if data.ndim != 2:
        raise ValueError("QC data must be a 2D channels-by-samples array")
    n_channels = data.shape[0]
    cv_values = np.zeros(n_channels)

    for ch in range(n_channels):
        signal = data[ch, :]
        if signal.size == 0 or not np.isfinite(signal).all():
            cv_values[ch] = np.inf
            continue
        signal, _ = _rescale(signal)
        mean_val = np.mean(signal)
        if mean_val != 0:
            cv_values[ch] = np.std(signal) / abs(mean_val)
        else:
            cv_values[ch] = np.inf

    return cv_values


def compute_snr(
    data: np.ndarray,
    fs: float = 10.0,
    signal_band: tuple[float, float] = (0.01, 0.2),
    noise_band: tuple[float, float] = (0.5, 2.0),
) -> np.ndarray:
    """Compute Signal-to-Noise Ratio.

    Args:
        data: Signal data array (channels x samples)
        fs: Sampling frequency in Hz
        signal_band: Frequency band for signal (Hz)
        noise_band: Frequency band for noise (Hz)

    Returns:
        Array of SNR values per channel (in dB)
    """
    from scipy.signal import butter, sosfiltfilt

    data = np.asarray(data, dtype=float)
    if data.ndim != 2:
        raise ValueError("QC data must be a 2D channels-by-samples array")
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError("Sampling frequency must be finite and positive")
    n_channels = data.shape[0]
    snr_values = np.full(n_channels, -np.inf)

    nyquist = fs / 2.0
    signal_high = min(float(signal_band[1]), np.nextafter(nyquist, 0.0))
    noise_high = min(float(noise_band[1]), np.nextafter(nyquist, 0.0))
    if not 0 < signal_band[0] < signal_high or not 0 < noise_band[0] < noise_high:
        return snr_values

    # Second-order sections keep the filter numerically stable at high
    # sampling rates; the (b, a) form loses precision and returns garbage
    # SNR values above roughly 25 Hz.
    sos_signal = butter(4, [signal_band[0], signal_high], btype="band", fs=fs, output="sos")
    sos_noise = butter(4, [noise_band[0], noise_high], btype="band", fs=fs, output="sos")
    min_samples = 3 * (2 * max(len(sos_signal), len(sos_noise)) + 1)

    for ch in range(n_channels):
        if data.shape[1] <= min_samples or not np.isfinite(data[ch, :]).all():
            continue
        if np.all(data[ch] == data[ch, 0]):
            continue
        trace, _ = _rescale(data[ch])
        signal_filtered = sosfiltfilt(sos_signal, trace)
        noise_filtered = sosfiltfilt(sos_noise, trace)

        signal_power = np.mean(signal_filtered**2)
        noise_power = np.mean(noise_filtered**2)

        if np.isfinite(signal_power) and np.isfinite(noise_power) and signal_power > 0 and noise_power > 0:
            snr_values[ch] = 10 * (np.log10(signal_power) - np.log10(noise_power))

    return snr_values


def snr_threshold_db(power_ratio: float) -> float:
    """Compare dB estimates against the linear power ratio configured in Flow."""
    if not np.isfinite(power_ratio) or power_ratio < 0:
        raise ValueError("snr_threshold must be a finite non-negative power ratio")
    return 10.0 * float(np.log10(power_ratio)) if power_ratio else -np.inf


def detect_bad_channels(
    data: np.ndarray,
    sci_values: np.ndarray | None = None,
    cv_threshold: float = 0.15,
    snr_threshold: float = 2.0,
    sci_threshold: float = 0.8,
    *,
    fs: float,
) -> dict[str, Any]:
    """Detect bad channels using multiple QC metrics.

    Args:
        data: Signal data array (channels x samples)
        sci_values: Optional SCI values for each channel
        cv_threshold: CV threshold for bad channel detection
        snr_threshold: SNR threshold for bad channel detection
        sci_threshold: SCI threshold for bad channel detection
        fs: Actual sampling rate in Hz.  This is keyword-only and required:
            the previous implementation always used 10 Hz internally, so the
            SNR mask disagreed with the SNR reported at the real rate.

    Returns:
        Dictionary with bad channel masks and QC metrics
    """
    data = np.asarray(data, dtype=float)
    if data.ndim != 2:
        raise ValueError("QC data must be a 2D channels-by-samples array")
    n_channels = data.shape[0]

    # Compute CV
    if not np.isfinite(cv_threshold) or cv_threshold < 0 or not np.isfinite(sci_threshold):
        raise ValueError("CV and SCI thresholds must be finite and the CV threshold non-negative.")
    cv_values = compute_coefficient_of_variation(data)
    invalid_data = ~np.isfinite(data).all(axis=1) if data.shape[1] else np.ones(n_channels, dtype=bool)
    cv_bad = ~np.isfinite(cv_values) | (cv_values > cv_threshold)

    # Compute SNR at the actual sampling rate (not the removed 10 Hz default).
    snr_values = compute_snr(data, fs=fs)
    snr_bad = ~np.isfinite(snr_values) | (snr_values < snr_threshold_db(snr_threshold))

    # SCI-based detection
    sci_bad = np.zeros(n_channels, dtype=bool)
    if sci_values is not None:
        sci_values = np.asarray(sci_values, dtype=float)
        if sci_values.shape != (n_channels,):
            raise ValueError(
                f"SCI values must contain one value per channel: expected {n_channels}, got {sci_values.size}"
            )
        sci_bad = ~np.isfinite(sci_values) | (sci_values < sci_threshold)

    # Combine bad channel masks
    bad_mask = invalid_data | cv_bad | snr_bad | sci_bad

    return {
        "bad_mask": bad_mask,
        "cv_values": cv_values,
        "snr_values": snr_values,
        "snr_unit": "dB",
        "snr_threshold_unit": "power ratio",
        "sci_values": sci_values,
        "cv_bad": cv_bad,
        "snr_bad": snr_bad,
        "sci_bad": sci_bad,
        "n_bad": int(bad_mask.sum()),
        "bad_percentage": float(bad_mask.sum() / n_channels * 100) if n_channels else 0.0,
    }


# ============================================================================
# MOTION CORRECTION (evidence-backed implementations)
# ============================================================================


def wavelet_motion_correction(
    data: np.ndarray,
    wavelet_level: int = 5,
    threshold_type: str = "soft",
) -> np.ndarray:
    """Wavelet-based motion artifact correction.

    Evidence: 339 studies in literature use wavelet motion correction.

    Args:
        data: Signal data array (channels x samples)
        wavelet_level: Decomposition level for wavelet transform
        threshold_type: Threshold type ('soft' or 'hard')

    Returns:
        Motion-corrected signal data
    """
    try:
        import pywt
    except ImportError:
        raise ImportError("PyWavelets is required. Install with: pip install PyWavelets") from None

    wavelet = pywt.Wavelet("db4")
    max_level = pywt.dwt_max_level(data.shape[1], wavelet.dec_len)
    if type(wavelet_level) is not int or not 1 <= wavelet_level <= max_level:
        raise ValueError(f"Wavelet level must be between 1 and {max_level} for this recording.")
    if threshold_type not in {"soft", "hard"}:
        raise ValueError("Wavelet shrinkage supports soft or hard thresholding.")
    corrected = np.zeros_like(data, dtype=float)
    n_channels = data.shape[0]

    for ch in range(n_channels):
        signal = data[ch, :]

        # Wavelet decomposition
        coeffs = pywt.wavedec(signal, wavelet, level=wavelet_level)

        # Threshold detail coefficients (remove motion artifacts)
        for i in range(1, len(coeffs)):
            threshold = np.std(coeffs[i]) * np.sqrt(2 * np.log(len(signal)))
            if threshold > 0:
                coeffs[i] = pywt.threshold(coeffs[i], threshold, mode=threshold_type)

        # Reconstruct
        corrected[ch, :] = pywt.waverec(coeffs, wavelet)[: data.shape[1]]

    return corrected


def spline_motion_correction(
    data: np.ndarray,
    spline_segments: int = 3,
    threshold: float = 1.0,
    artifact_mask: Any = None,
) -> np.ndarray:
    """Spline-based motion artifact correction.

    Evidence: 95 studies in literature use spline motion correction.

    Args:
        data: Signal data array (channels x samples)
        spline_segments: Number of spline segments
        threshold: Threshold for artifact detection (in standard deviations)

    Returns:
        Motion-corrected signal data
    """
    from scipy.interpolate import CubicSpline

    if type(spline_segments) is not int or spline_segments < 1 or not 0 < threshold < np.inf:
        raise ValueError("Use a positive segment count and a positive finite spline threshold.")
    explicit_mask = np.asarray(artifact_mask) if artifact_mask is not None else None
    if explicit_mask is not None:
        if explicit_mask.shape == (data.shape[1],):
            explicit_mask = np.broadcast_to(explicit_mask, data.shape)
        if explicit_mask.dtype.kind != "b" or explicit_mask.shape != data.shape:
            raise ValueError("Spline artifact mask must contain one Boolean per sample or per channel and sample.")
    corrected = np.array(data, dtype=float, copy=True)
    n_channels = data.shape[0]
    n_samples = data.shape[1]

    for ch in range(n_channels):
        signal = data[ch, :]

        if explicit_mask is None:
            window = max(n_samples // spline_segments, 10)
            moving_std = np.array([
                np.std(signal[max(0, i - window):min(n_samples, i + window)]) for i in range(n_samples)
            ])
            detected = moving_std > np.median(moving_std) * threshold
        else:
            detected = explicit_mask[ch]
        if detected.any():
            clean = np.flatnonzero(~detected)
            if len(clean) < 4 or detected[0] or detected[-1]:
                raise ValueError("Spline repair requires unmasked anchors on both sides of the artifact.")
            corrected[ch, detected] = CubicSpline(clean, signal[clean], extrapolate=False)(np.flatnonzero(detected))

    return corrected


def ica_motion_correction(
    data: np.ndarray,
    n_components: int | None = None,
    threshold: float = 3.0,
) -> tuple[np.ndarray, np.ndarray]:
    """ICA-based motion artifact removal.

    Evidence: 405 studies in literature use ICA motion correction (most common).

    Args:
        data: Signal data array (channels x samples)
        n_components: Number of ICA components (None for automatic)
        threshold: Threshold for artifact component detection (in standard deviations)

    Returns:
        Tuple of (corrected_data, component_weights)
    """
    try:
        from sklearn.decomposition import FastICA
    except ImportError:
        raise ImportError("scikit-learn is required. Install with: pip install scikit-learn") from None

    # Transpose for ICA (samples x channels)
    data_t = data.T
    rank = np.linalg.matrix_rank(data_t - data_t.mean(axis=0))
    if not 0 < threshold < np.inf or rank == 0 or (
        n_components is not None and (type(n_components) is not int or not 1 <= n_components <= rank)
    ):
        raise ValueError(
            "ICA requires a varying signal, a positive threshold and a component count within signal rank."
        )

    # Apply ICA
    ica = FastICA(n_components=n_components or rank, random_state=42, max_iter=500)
    sources = ica.fit_transform(data_t)

    # Detect artifact components (high kurtosis or variance)
    from scipy.stats import kurtosis

    kurt_values = kurtosis(sources, axis=0)
    artifact_mask = np.abs(kurt_values) > threshold

    # Zero out artifact components
    sources_clean = sources.copy()
    sources_clean[:, artifact_mask] = 0

    # Reconstruct
    corrected_t = ica.inverse_transform(sources_clean)
    corrected = corrected_t.T

    return corrected, ica.components_


def pca_motion_correction(
    data: np.ndarray,
    n_components: float = 0.95,
    threshold: float = 3.0,
) -> np.ndarray:
    """PCA-based motion artifact removal.

    Evidence: 56 studies in literature use PCA motion correction.

    Args:
        data: Signal data array (channels x samples)
        n_components: Number of components or variance to retain
        threshold: Threshold for artifact component detection

    Returns:
        Motion-corrected signal data
    """
    from sklearn.decomposition import PCA

    if not 0 < threshold < np.inf:
        raise ValueError("PCA motion correction requires a positive finite variance threshold.")
    # Transpose for PCA (samples x channels)
    data_t = data.T

    # Apply PCA
    pca = PCA(n_components=n_components, random_state=42)
    sources = pca.fit_transform(data_t)

    # Detect artifact components (high variance)
    variances = np.var(sources, axis=0)
    median_var = np.median(variances)
    artifact_mask = variances > (median_var * threshold)

    # Zero out artifact components
    sources_clean = sources.copy()
    sources_clean[:, artifact_mask] = 0

    # Reconstruct
    corrected_t = pca.inverse_transform(sources_clean)
    corrected: np.ndarray = corrected_t.T

    return corrected


def cbsi_motion_correction(
    hbo: np.ndarray,
    hbr: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Correlation-Based Signal Improvement (CBSI).

    Evidence: 5 studies in literature use CBSI motion correction.

    Args:
        hbo: HbO signal data (channels x samples)
        hbr: HbR signal data (channels x samples)

    Returns:
        Tuple of (corrected_hbo, corrected_hbr)
    """
    hbo = np.asarray(hbo, dtype=float)
    hbr = np.asarray(hbr, dtype=float)
    if hbo.ndim != 2 or hbo.shape != hbr.shape or not hbo.size:
        raise ValueError("CBSI requires aligned, non-empty HbO and HbR channels and samples.")
    if not np.isfinite(hbo).all() or not np.isfinite(hbr).all():
        raise ValueError("CBSI requires finite HbO and HbR samples.")
    n_channels = hbo.shape[0]
    corrected_hbo = np.zeros_like(hbo)
    corrected_hbr = np.zeros_like(hbr)

    for ch in range(n_channels):
        # CBSI (Cui et al. 2010): remove the negatively correlated HbR
        # component from HbO, then reconstruct HbR from the corrected HbO.
        oxy, eo = _rescale(hbo[ch])
        deoxy, er = _rescale(hbr[ch])
        if np.all(deoxy == deoxy[0]):
            corrected_hbo[ch] = hbo[ch] / 2 - hbr[ch] / 2
            corrected_hbr[ch] = -corrected_hbo[ch]
        elif np.all(oxy == oxy[0]):
            corrected_hbo[ch] = hbo[ch] / 2
        else:
            alpha = np.std(oxy) / np.std(deoxy)
            corrected = (oxy - alpha * deoxy) / 2
            corrected_hbo[ch] = np.ldexp(corrected, eo)
            corrected_hbr[ch] = np.ldexp(-corrected / alpha, er)

    return corrected_hbo, corrected_hbr


# ============================================================================
# SHORT CHANNEL REGRESSION
# ============================================================================


def short_channel_regression(
    haemoglobin: np.ndarray,
    short_channel_mask: np.ndarray,
    method: str = "linear",
) -> np.ndarray:
    """Remove systemic physiological noise using short-separation channels.

    Evidence: 17 studies in literature report short-channel regression.

    Args:
        haemoglobin: Haemoglobin data (channels x samples)
        short_channel_mask: Boolean mask indicating short channels
        method: Historical sequential regression ('linear') or joint least squares ('joint_ols')

    Returns:
        Cleaned haemoglobin data
    """
    if method not in SHORT_CHANNEL_METHODS:
        raise ValueError(f"Unsupported short-channel regression method {method!r}.")
    haemoglobin = np.asarray(haemoglobin, dtype=float)
    short_channel_mask = np.asarray(short_channel_mask)
    if haemoglobin.ndim != 2 or not haemoglobin.shape[1]:
        raise ValueError("Short-channel regression requires a channels-by-samples array with samples.")
    if short_channel_mask.dtype.kind != "b" or short_channel_mask.shape != (len(haemoglobin),):
        raise ValueError("Provide one Boolean short-channel indicator per channel.")
    if not short_channel_mask.any():
        return haemoglobin

    short_channels = haemoglobin[short_channel_mask, :]
    if method == "linear":
        # Historical workflows used sample covariance with population variance.
        # Preserve their coefficient and original regressor order during replay.
        cleaned = haemoglobin.copy()
        regressors = []
        for trace in short_channels:
            if np.isfinite(trace).all() and np.any(trace != trace[0]):
                scaled, _ = _rescale(trace)
                centered = scaled - scaled[0]
                centered -= centered.mean()
                regressors.append((scaled, centered, np.var(centered)))
        for index in np.flatnonzero(~short_channel_mask):
            signal = haemoglobin[index]
            if not np.isfinite(signal).all():
                continue
            for regressor, centered, variance in regressors:
                scaled, exponent = _rescale(signal)
                beta = np.cov(scaled - scaled[0], centered)[0, 1] / variance
                with np.errstate(over="ignore"):
                    signal = np.ldexp(scaled - beta * regressor, exponent)
                if not np.isfinite(signal).all():
                    raise ValueError("Short-channel regression exceeds numeric range.")
            cleaned[index] = signal
        return cleaned

    short_channels = short_channels[np.isfinite(short_channels).all(axis=1)]
    if not short_channels.size:
        return haemoglobin.copy()
    short_channels = short_channels[np.any(short_channels != short_channels[:, :1], axis=1)]
    if not short_channels.size:
        return haemoglobin.copy()
    usable = ~short_channel_mask & np.isfinite(haemoglobin).all(axis=1)
    cleaned = haemoglobin.copy()
    if not usable.any():
        return cleaned
    # Remove the offset first, then equilibrate the design so the rank cutoff
    # cannot drop an independent channel solely because of its measurement unit.
    short, _ = _rescale(short_channels)
    short -= short[:, :1].copy()
    nuisance, _ = _rescale(short - short.mean(axis=1, keepdims=True))
    signals, powers = _rescale(haemoglobin[usable])
    centered = signals - signals[:, :1]
    centered -= centered.mean(axis=1, keepdims=True)
    coefficients = np.linalg.lstsq(nuisance.T, centered.T, rcond=None)[0]
    with np.errstate(over="ignore"):
        cleaned[usable] = np.ldexp(signals - coefficients.T @ nuisance, powers)
    if not np.isfinite(cleaned[usable]).all():
        raise ValueError("Short-channel regression exceeds numeric range.")
    return cleaned


# ============================================================================
# BLOCK/TRIAL AVERAGING

# ============================================================================
