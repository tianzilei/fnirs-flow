"""Decode TechEn CW6 acquisition files using the NIRS-SPM sample's MATLAB layout."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy.io import loadmat


def read_techen_cw6(path: str | Path, *, position_unit: str | None = None):
    import mne

    source = Path(path)
    if source.suffix.lower() != ".nirs":
        raise ValueError("The verified TechEn CW6 reader requires a MATLAB .nirs acquisition file.")
    file = loadmat(source, simplify_cells=True, variable_names=["d", "t", "SD", "s", "ml", "systemInfo"])
    probe = file.get("SD")
    system = file.get("systemInfo")
    if (
        not isinstance(probe, dict) or not isinstance(system, dict)
        or not isinstance(system.get("SDfilenm"), str) or not system["SDfilenm"].strip()
    ):
        raise ValueError("TechEn CW6 requires probe and acquisition metadata (SD and systemInfo).")
    gain = np.atleast_1d(np.asarray(system.get("gain"), dtype=float))
    if gain.ndim != 1 or not len(gain) or not np.isfinite(gain).all() or np.any(gain <= 0):
        raise ValueError("TechEn CW6 requires a positive finite instrument gain vector.")
    samples = np.asarray(file.get("d"), dtype=float)
    times = np.asarray(file.get("t"), dtype=float)
    wavelengths = np.atleast_1d(np.asarray(probe.get("Lambda"), dtype=float))
    mapping = np.asarray(probe.get("MeasList"), dtype=float)
    if (
        samples.ndim != 2
        or not samples.shape[1]
        or times.shape != (len(samples),)
        or len(times) < 2
        or mapping.shape != (samples.shape[1], 4)
        or wavelengths.ndim != 1
        or len(wavelengths) != 2
        or not all(np.isfinite(values).all() for values in (samples, times, mapping, wavelengths))
        or np.any(samples < 0)
        or np.any(wavelengths != np.trunc(wavelengths))
        or len(set(wavelengths)) != 2
        or np.any(wavelengths <= 0)
        or np.any(wavelengths >= 2**53) or np.any(mapping >= 2**53)
        or np.any(mapping != np.trunc(mapping))
        or np.any(mapping[:, 2] != 1)
        or np.any(mapping[:, :2] < 1)
        or np.any((mapping[:, 3] < 1) | (mapping[:, 3] > 2))
        or ("ml" in file and not np.array_equal(mapping, file["ml"]))
    ):
        raise ValueError("Invalid TechEn CW6 intensity, timestamp, wavelength, or measurement-list contract.")
    if "MeasListAct" in probe:
        active = np.asarray(probe["MeasListAct"])
        if active.shape != (len(mapping),) or not np.all(active == 1):
            raise ValueError("TechEn CW6 requires both wavelengths to be active for every decoded channel pair.")
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        intervals = np.diff(times)
        interval = np.median(intervals)
        sfreq = 1 / interval
        duration = times[-1] - times[0]
    if (not np.isfinite(sfreq) or sfreq <= 0 or not np.isfinite(duration)
            or not np.allclose(intervals, interval, rtol=1e-6, atol=0)):
        raise ValueError("TechEn CW6 requires increasing, uniformly spaced samples.")
    channels = [(a, b, int(wavelengths[w - 1])) for a, b, _, w in mapping.astype(int)]
    if len(channels) != len(set(channels)) or len(channels) != 2 * len({pair[:2] for pair in channels}):
        raise ValueError("Every TechEn channel pair must contain both distinct wavelength measurements.")
    index_order = sorted(range(len(channels)), key=channels.__getitem__)
    names = [f"S{a}_D{b} {w}" for a, b, w in (channels[i] for i in index_order)]
    info = mne.create_info(names, sfreq, "fnirs_cw_amplitude")
    info["description"] = (
        f"TechEn CW6 intensity as stored. Instrument gain vector: {gain.tolist()}. "
        "No channel-level gain correction was applied."
    )
    geometry = _positions(probe, position_unit, mapping)
    for channel, index in zip(info["chs"], index_order, strict=True):
        a, b, wavelength = channels[index]
        channel["loc"][9] = wavelength
        if geometry is not None:
            source_xyz, detector_xyz = geometry[0][a - 1], geometry[1][b - 1]
            channel["loc"][:9] = np.concatenate((source_xyz / 2 + detector_xyz / 2, source_xyz, detector_xyz))
    raw = mne.io.RawArray(samples[:, index_order].T.copy(), info, verbose="ERROR")
    if "s" in file:
        events = np.asarray(file["s"], dtype=float)
        if events.ndim == 1:
            events = events[:, None]
        if events.ndim != 2 or len(events) != len(times) or not np.isin(events, [0, 1]).all():
            raise ValueError("TechEn CW6 stimulus columns must be binary and have one row per sample.")
        pulses = events.astype(bool)
        onsets, conditions = np.where(pulses & ~np.vstack((np.zeros((1, pulses.shape[1]), dtype=bool), pulses[:-1])))
        raw.set_annotations(
            mne.Annotations(
                times[onsets] - times[0], np.zeros(len(onsets)), [f"stim_{index + 1}" for index in conditions]
            )
        )
    return raw


def _positions(probe, unit, mapping):
    if unit is None:
        return None
    conversions = {"m": 1.0, "cm": 0.01, "mm": 0.001}
    if unit not in conversions:
        raise ValueError("Declare TechEn position_unit as m, cm or mm when using probe geometry.")
    values = [np.atleast_2d(np.asarray(probe.get(name), dtype=float)) for name in ("SrcPos", "DetPos")]
    for position, column in zip(values, mapping[:, :2].max(axis=0), strict=True):
        if position.ndim != 2 or position.shape[1] != 3 or len(position) < column or not np.isfinite(position).all():
            raise ValueError("TechEn geometry must contain each measured source/detector in three dimensions.")
    return [position * conversions[unit] for position in values]
