"""Cardiac-band coupling diagnostics for paired wavelength measurements."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import numpy as np
from scipy.signal import butter, correlate, correlation_lags, periodogram, sosfiltfilt

from .mne_nirs_preprocessing import _rescale


def cardiac_coupling_report(
    raw: Any,
    *,
    band_low_hz: float,
    band_high_hz: float,
    window_seconds: float,
    step_seconds: float,
) -> dict[str, Any]:
    """Report SCI and cross-correlation spectral peaks for each complete OD window."""
    sfreq = float(raw.info["sfreq"])
    if not 0 < band_low_hz < band_high_hz < sfreq / 2:
        raise ValueError("The cardiac band must be ordered and below the recording's Nyquist limit.")
    if raw.info.get("lowpass", sfreq / 2) < band_high_hz or raw.info.get("highpass", 0) > band_low_hz:
        raise ValueError("Earlier filtering removed part of the requested cardiac band.")
    pairs: dict[str, list[int]] = defaultdict(list)
    for index, (name, kind) in enumerate(zip(raw.ch_names, raw.get_channel_types(), strict=True)):
        if kind == "fnirs_od":
            pairs[name.rsplit(" ", 1)[0]].append(index)
    wavelengths = {index: float(raw.info["chs"][index]["loc"][9]) for indices in pairs.values() for index in indices}
    if (not pairs or not all(np.isfinite(value) and value > 0 for value in wavelengths.values())
            or any(len(indices) != 2 or len({wavelengths[index] for index in indices}) != 2
                   for indices in pairs.values())):
        raise ValueError("Cardiac coupling requires two different optical-density wavelengths per channel.")

    if not np.isfinite([window_seconds * sfreq, step_seconds * sfreq]).all():
        raise ValueError("Window and step sizes must be finite.")
    window = round(window_seconds * sfreq)
    step = round(step_seconds * sfreq)
    data = raw.get_data()
    if window * band_low_hz < sfreq or step < 1 or data.shape[1] < window:
        raise ValueError("Use a complete window that spans at least one cycle of the low band edge.")
    sos = butter(2, (band_low_hz, band_high_hz), fs=sfreq, btype="bandpass", output="sos")
    rows = {}
    for channel, indices in sorted(pairs.items()):
        signal = data[indices]
        if not np.isfinite(signal).all():
            raise ValueError(f"Channel {channel} contains non-finite optical density.")
        # SCI is scale invariant. Remove the DC offset before filtering to
        # keep constant traces exactly flat, even after round-off in the SOS.
        scaled, _ = _rescale(signal)
        filtered = sosfiltfilt(sos, scaled - scaled[:, :1])
        if not np.isfinite(filtered).all():
            raise ValueError(f"Non-finite cardiac filter output for {channel}.")
        windows = []
        for start in range(0, data.shape[1] - window + 1, step):
            values, _ = _rescale(filtered[:, start:start + window])
            centered = values - values.mean(axis=1, keepdims=True)
            energy = float(np.linalg.norm(centered[0]) * np.linalg.norm(centered[1]))
            row: dict[str, float | str | None] = {
                "start_seconds": start / sfreq, "sci": None, "peak_spectrum_power": None,
                "status": "flat_signal",
            }
            if energy > np.finfo(float).tiny:
                correlation = correlate(centered[0], centered[1], method="direct") / energy
                lags = correlation_lags(window, window)
                frequency, power = periodogram(correlation, fs=sfreq, scaling="spectrum")
                band = (frequency >= band_low_hz) & (frequency <= band_high_hz)
                if not band.any():
                    raise ValueError("The requested band contains no resolvable spectral bin for this window.")
                row.update(sci=float(np.clip(correlation[lags == 0][0], -1, 1)),
                           peak_spectrum_power=float(power[band].max()), status="measured")
            windows.append(row)
        rows[channel] = windows
    return {
        "sample_rate_hz": sfreq,
        "window_samples": window,
        "step_samples": step,
        "band_hz": [band_low_hz, band_high_hz],
        "spectrum_scaling": "spectrum",
        "channels": rows,
    }
