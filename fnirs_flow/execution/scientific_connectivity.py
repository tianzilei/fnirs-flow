"""Signal orientation, frequencies and undefined cases for connectivity atoms."""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import signal

from fnirs_flow.execution.scientific_inference import positive_count


def varying_signals(data: np.ndarray, *, minimum_channels: int = 2) -> np.ndarray:
    if not np.isrealobj(data) or data.ndim != 2 or data.shape[0] < minimum_channels or data.shape[1] < 3:
        raise ValueError("Provide a real channels-by-time matrix with at least three observations.")
    if not np.isfinite(data).all() or np.any(np.all(data == data[:, :1], axis=1)):
        raise ValueError("Connectivity is undefined for constant or nonfinite signals.")
    return data


def scaled_signals(data: np.ndarray) -> np.ndarray:
    """Change units independently only for scale-invariant signal measures."""
    x = varying_signals(data).astype(float, copy=False)
    exponents = np.frexp(np.max(np.abs(x), axis=1, keepdims=True))[1]
    return np.asarray(np.ldexp(x, -exponents))


def sampling_rate(raw: Any, value: Any) -> float:
    declared = getattr(raw, "info", {}).get("sfreq")
    if declared is not None and value is not None and not np.isclose(float(value), float(declared), rtol=1e-12, atol=0):
        raise ValueError("sfreq disagrees with the recording's sampling rate.")
    fs = float(declared if value is None and declared is not None else value if value is not None else np.nan)
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError("Provide a positive sampling rate sfreq in Hz.")
    return fs


def frequency_band(low: Any, high: Any, fs: float) -> tuple[float, float]:
    lo, hi = float(low), float(high)
    if not np.isfinite(fs) or not 0 < lo < hi < fs / 2:
        raise ValueError("The frequency band must be positive, ordered and below Nyquist.")
    return lo, hi


def fisher_z(data: np.ndarray, *, clip: float | None = None, exclude_diagonal: bool = False) -> np.ndarray:
    if not data.size or not np.isrealobj(data) or not np.isfinite(data).all() or (data < -1).any() or (data > 1).any():
        raise ValueError("Fisher z requires finite correlations in [-1, 1].")
    values = data.astype(float, copy=True)
    if exclude_diagonal:
        if values.ndim != 2 or values.shape[0] != values.shape[1]:
            raise ValueError("Diagonal exclusion requires a square correlation matrix.")
        np.fill_diagonal(values, np.nan)
    if clip is not None:
        if not np.isfinite(clip) or not 0 < clip < 1:
            raise ValueError("An explicit Fisher clip must be strictly between zero and one.")
        values = np.clip(values, -clip, clip)
    if np.any(np.abs(values) == 1):
        raise ValueError("Fisher z at ±1 is infinite; exclude self-pairs or select a clipping bound explicitly.")
    return np.asarray(np.arctanh(values))


def phase_locking(
    data: np.ndarray, *, fs: float | None, band: tuple[float, float] | None, prefiltered: bool,
) -> np.ndarray:
    data = scaled_signals(data)
    if band is not None:
        if fs is None:
            raise ValueError("Filtering for PLV requires sampling rate in Hz.")
        edges = frequency_band(*band, fs)
        sos = signal.butter(2, edges, fs=fs, btype="bandpass", output="sos")
        data = signal.sosfiltfilt(sos, data, axis=-1)
    elif not prefiltered:
        raise ValueError("PLV requires a declared narrow band or explicitly confirmed prefiltered data.")
    analytic = signal.hilbert(data, axis=-1)
    magnitude = np.abs(analytic)
    threshold = np.max(magnitude, axis=-1, keepdims=True) * np.finfo(float).eps
    if np.any(magnitude <= threshold):
        raise ValueError("PLV is undefined at samples with vanishing analytic amplitude.")
    unit = analytic / magnitude
    return np.asarray(np.clip(np.abs(unit @ unit.conj().T / data.shape[-1]), 0, 1))


def magnitude_squared_coherence(data: np.ndarray, *, fs: float, nperseg: Any, noverlap: Any) -> dict[str, Any]:
    if data.ndim != 2 or data.shape[0] != 2:
        raise ValueError("Select exactly two signals for pairwise coherence.")
    fs = sampling_rate(None, fs)
    data = scaled_signals(data)
    n = positive_count(nperseg, name="nperseg", minimum=4)
    overlap = n // 2 if noverlap is None else positive_count(noverlap, name="noverlap", minimum=0)
    if overlap >= n or data.shape[-1] < 2 * n - overlap:
        raise ValueError("Coherence requires at least two complete Welch segments with valid overlap.")
    options = dict(fs=fs, nperseg=n, noverlap=overlap)
    freq, power_x = signal.welch(data[0], **options)
    _, power_y = signal.welch(data[1], **options)
    _, cross = signal.csd(data[0], data[1], **options)
    denominator = np.sqrt(power_x) * np.sqrt(power_y)
    coherence = np.full(freq.shape, np.nan)
    np.divide(np.abs(cross), denominator, where=denominator > 0, out=coherence)
    return {
        "coherence": (freq, np.clip(coherence, 0, 1) ** 2), "defined_bins": (denominator > 0),
        "sfreq_hz": fs, "nperseg": n, "noverlap": overlap,
    }


def peak_spectral_power(data: np.ndarray, *, fs: float, fmin: float, fmax: float, nperseg: Any) -> dict[str, Any]:
    lo, hi = frequency_band(fmin, fmax, fs)
    n = min(256, data.shape[-1]) if nperseg is None else positive_count(nperseg, name="nperseg", minimum=3)
    if n > data.shape[-1] or not np.isfinite(data).all():
        raise ValueError("Welch window exceeds the recording length or the signal contains nonfinite samples.")
    f, power = signal.welch(data, fs=fs, nperseg=n, axis=-1)
    _, spectrum = signal.welch(data, fs=fs, nperseg=n, scaling="spectrum", axis=-1)
    mask = (lo <= f) & (f <= hi)
    if not mask.any():
        raise ValueError("The frequency band contains no Welch frequency bin.")
    return {
        "psp": np.max(spectrum[..., mask], axis=-1).tolist(),
        "peak_psd": np.max(power[..., mask], axis=-1).tolist(),
        "band_power": (np.sum(power[..., mask], axis=-1) * (f[1] - f[0])).tolist(),
        "frequencies": f[mask].tolist(), "psp_unit": "signal²", "peak_psd_unit": "signal²/Hz",
        "sfreq_hz": fs, "nperseg": n,
    }
