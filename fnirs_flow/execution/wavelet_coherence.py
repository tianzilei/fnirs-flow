"""Scale-normalized Morlet wavelet coherence with an explicit cone of influence."""

from __future__ import annotations

from itertools import combinations
from typing import Any

import numpy as np
from scipy.signal import convolve2d

from fnirs_flow.execution.scientific_connectivity import frequency_band, scaled_signals


def wavelet_coherence(
    observations: np.ndarray,
    sfreq: float,
    *,
    band_hz=(0.01, 0.1),
    voices_per_octave: int = 12,
    pairs: Any = None,
) -> dict[str, Any]:
    data = scaled_signals(observations)
    channels, samples = data.shape
    if samples < 32 or type(voices_per_octave) is not int or not 4 <= voices_per_octave <= 48:
        raise ValueError("WTC requires at least 32 samples and 4–48 scales per octave.")
    if not isinstance(band_hz, (list, tuple)) or len(band_hz) != 2:
        raise ValueError("WTC requires two frequency limits in hertz.")
    if not np.isfinite(sfreq) or sfreq <= 0:
        raise ValueError("WTC requires a positive finite sampling rate.")
    lower, upper = frequency_band(band_hz[0], band_hz[1], sfreq)
    if pairs is None:
        if channels > 2:
            raise ValueError("Select channel pairs explicitly when estimating WTC on more than two channels.")
        pairs = list(combinations(range(channels), 2))
    if (
        not isinstance(pairs, (tuple, list))
        or not pairs
        or any(
            not isinstance(pair, (tuple, list))
            or len(pair) != 2
            or any(type(index) is not int for index in pair)
            or not 0 <= pair[0] < pair[1] < channels
            for pair in pairs
        )
        or len({tuple(pair) for pair in pairs}) != len(pairs)
    ):
        raise ValueError("Provide distinct WTC pairs as ascending zero-based channel indices.")

    dt = 1 / sfreq
    wavelength = 4 * np.pi / (6 + np.sqrt(38))
    min_scale = 2 * dt / wavelength
    count = round(np.log2(samples * dt / min_scale) * voices_per_octave) + 1
    scales = min_scale * np.exp2(np.arange(count) / voices_per_octave)
    periods = wavelength * scales
    frequencies = 1 / periods
    edge_distance = np.minimum(np.arange(samples) + 0.5, samples - 0.5 - np.arange(samples))
    cone = wavelength / np.sqrt(2.0) * dt * edge_distance
    inside = periods[:, None] <= cone[None, :]
    band = (frequencies >= lower) & (frequencies <= upper)
    if not band.any():
        raise ValueError("The frequency band contains no WTC scales.")
    if not (inside & band[:, None]).any():
        raise ValueError("The frequency band contains no WTC samples inside the cone of influence.")

    fft_size = 2 ** (samples - 1).bit_length()
    omega = 2 * np.pi * np.fft.fftfreq(fft_size)
    fourier_morlet = scales[:, None] * omega[None, :] / dt
    kernels = np.sqrt(scales[:, None] / dt) * np.exp(-0.5 * (fourier_morlet - 6.0) ** 2)
    gaussians = np.exp(-0.5 * (scales[:, None] * omega[None, :] / dt) ** 2)
    weights = np.ones(round(1.2 * voices_per_octave))
    weights[[0, -1]] = 0.5
    weights /= weights.sum()

    def smooth(values: np.ndarray) -> np.ndarray:
        scaled = values / scales[:, None]
        time = np.fft.ifft(np.fft.fft(scaled, n=fft_size, axis=1) * gaussians, axis=1)[:, :samples]
        return np.asarray(convolve2d(time, weights[:, None], mode="same"))

    used = sorted({index for pair in pairs for index in pair})
    transforms, power = {}, {}
    for index in used:
        centred = data[index] - data[index, 0]
        centred -= centred.mean()
        spectrum = np.fft.fft(centred / centred.std(), n=fft_size)
        transforms[index] = np.fft.ifft(kernels * spectrum, axis=1)[:, :samples]
        power[index] = smooth(np.abs(transforms[index]) ** 2).real

    matrix = np.full((channels, channels), np.nan)
    for index in used:
        matrix[index, index] = 1.0
    spectra = []
    for first, second in pairs:
        cross = transforms[first] * transforms[second].conj()
        smoothed_cross = smooth(cross)
        denominator = power[first] * power[second]
        valid = inside & (denominator > 0)
        coherence = np.divide(
            np.abs(smoothed_cross) ** 2, denominator, out=np.full(denominator.shape, np.nan), where=valid
        )
        coherence = np.clip(coherence, 0, 1)
        selected = coherence[band[:, None] & valid]
        if not selected.size:
            raise ValueError("A WTC pair has no finite in-band coherence inside the cone of influence.")
        matrix[first, second] = matrix[second, first] = selected.mean()
        spectra.append(
            {
                "pair": [first, second],
                "coherence": coherence,
                "phase_rad": np.where(valid & (np.abs(smoothed_cross) > 0), np.angle(smoothed_cross), np.nan),
                "n_in_band": len(selected),
            }
        )
    return {
        "connectivity_matrix": matrix,
        "wtc_spectrum": {
            "frequency_hz": frequencies,
            "coi_period_s": cone,
            "inside_coi": inside,
            "pairs": spectra,
            "band_hz": [lower, upper],
            "phase_estimator": "angle_of_smoothed_cross_wavelet",
            "significance": "not_estimated",
        },
    }
