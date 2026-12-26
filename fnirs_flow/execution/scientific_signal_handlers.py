"""Recording, signal transformation, and quality handlers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.execution.scientific_connectivity import (
    peak_spectral_power,
    sampling_rate,
)
from fnirs_flow.execution.scientific_inference import (
    finite_vector,
    positive_count,
    random_seed,
)
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array, _read_table, _replace_raw


def bids_import(call: ScientificInputs) -> Any:
    context = call.context
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    base_dir = context.parameters.get("_project_dir") or Path.cwd()
    root = (base_dir / Path(inputs.get("bids_path") or p.get("bids_dir") or ".")).resolve()
    description = (root / "dataset_description.json").resolve()
    if not description.is_relative_to(root) or not description.is_file():
        raise ValueError("Select a BIDS dataset root containing dataset_description.json.")
    source = p.get("filepath") or context.parameters.get("_data_path")
    if source is None and hasattr(raw, "filenames"):
        source = next((file for file in raw.filenames if file), None)
    if source is None:
        raise ValueError("Select one BIDS fNIRS run from the dataset manifest.")
    file = Path(source)
    file = (file if file.is_absolute() else root / file).resolve()
    if not file.is_relative_to(root) or not file.name.endswith("_nirs.snirf") or not file.is_file():
        raise ValueError("The selected run must be a BIDS NIRS SNIRF file inside the dataset root.")
    dataset = json.loads(description.read_text(encoding="utf-8"))
    if not isinstance(dataset, dict) or not dataset.get("Name") or not dataset.get("BIDSVersion"):
        raise ValueError("BIDS dataset_description.json requires Name and BIDSVersion.")
    recording = context.adapter.read_run(file)
    return {"raw_data": recording, "metadata": {
        "dataset_name": dataset["Name"], "bids_version": dataset["BIDSVersion"],
        "relative_path": file.relative_to(root).as_posix(),
    }}


def import_recording(call: ScientificInputs) -> Any:
    context = call.context
    raw = call.observations
    p = call.parameters
    path = p.get("filepath") or p.get("path") or raw
    if path is None:
        raise ValueError("data import requires filepath/path")
    if hasattr(context.adapter, "read_run"):
        return context.adapter.read_run(path)
    return Path(path)


def read_native_recording(call: ScientificInputs) -> Any:
    op = call.operation_id
    context = call.context
    p = call.parameters
    inputs = call.inputs
    source = inputs.get("file_path") or p.get("filepath") or p.get("path") or context.parameters.get("_data_path")
    if source is None:
        raise ValueError(f"{op} requires a recording path.")
    path = (context.parameters.get("_project_dir") or Path.cwd()) / Path(source)
    if op == "iss_reader" and p.get("data_type", "frequency_domain") != "frequency_domain":
        raise ValueError("ISS Imagent requires a frequency_domain BOXY recording")
    if op == "kernel_reader":
        from fnirs_flow.adapters.kernel_flow import read_kernel_flow

        if p.get("data_type", "time_domain") != "time_domain":
            raise ValueError("Kernel Flow requires time_domain data")
        return read_kernel_flow(path, p.get("moment_order", 0))
    if op == "techen_reader":
        from fnirs_flow.adapters.techen_cw6 import read_techen_cw6

        return read_techen_cw6(path, position_unit=p.get("position_unit"))
    import mne

    from fnirs_flow.adapters.mne_nirs_io import read_raw_nirx

    reader = {"nirx_reader": read_raw_nirx, "hitachi_reader": mne.io.read_raw_hitachi,
              "iss_reader": mne.io.read_raw_boxy}[op]
    return reader(path, preload=p.get("preload", True))


def extract_events(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    value = p.get("events")
    if value is None:
        value = p.get("path")
    if value is None and hasattr(raw, "annotations"):
        value = [
            {"onset": float(onset - raw.first_time), "duration": float(duration), "trial_type": str(label)}
            for onset, duration, label in zip(
                raw.annotations.onset, raw.annotations.duration, raw.annotations.description, strict=True
            )
            if not str(label).lower().startswith(("bad", "edge"))
        ]
        if not value:
            raise ValueError("The recording contains no event annotations.")
    if value is None:
        value = raw
    if value is None:
        raise ValueError("Supply a table or path containing event timings.")
    table = _read_table(value).copy()
    if not {"onset", "duration"}.issubset(table.columns):
        raise ValueError("Event tables require onset and duration columns in seconds.")
    times = table[["onset", "duration"]].to_numpy(dtype=float)
    if not np.isfinite(times).all() or (times[:, 1] < 0).any():
        raise ValueError("Events require finite onset and nonnegative finite duration.")
    table["onset"], table["duration"] = times.T
    if mapping := p.get("event_id_mapping"):
        if "trial_type" not in table or not set(table["trial_type"]).issubset(mapping):
            raise ValueError("Event ID mapping must cover every trial_type.")
        table["event_id"] = table["trial_type"].map(mapping)
    return table.to_dict(orient="records")


def bandpass(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from scipy.signal import butter, sosfiltfilt

    from fnirs_flow.execution.scientific_connectivity import frequency_band

    sfreq = sampling_rate(raw, p.get("sfreq"))
    low, high = frequency_band(
        p.get("l_freq", p.get("low_hz", 0.01)), p.get("h_freq", p.get("high_hz", 0.2)), sfreq
    )
    order = positive_count(p.get("order", 4), name="order")
    data = _array(raw)
    if data.ndim != 2 or not data.size or not np.isfinite(data).all():
        raise ValueError("Bandpass filtering requires finite channel-by-time samples.")
    sos = butter(order, [low, high], fs=sfreq, btype="band", output="sos")
    # Scaling by powers of two protects both padding and the filter states.
    powers = np.frexp(np.max(np.abs(data), axis=1, keepdims=True))[1]
    filtered = sosfiltfilt(sos, np.ldexp(data, -powers), axis=-1)
    with np.errstate(over="ignore"):
        restored = np.ldexp(filtered, powers)
    if not np.isfinite(restored).all():
        raise ValueError("Filtered samples exceed the numeric range.")
    result = _replace_raw(raw, restored)
    if hasattr(result, "info"):
        lower = max(low, result.info.get("highpass") or 0.0)
        upper = min(high, result.info.get("lowpass") or sfreq / 2)
        if lower >= upper:
            raise ValueError("Requested band does not overlap the recording pass band.")
        with result.info._unlock():
            result.info["highpass"], result.info["lowpass"] = lower, upper
    return result


def detrend_or_spectrum(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    from scipy.signal import detrend, periodogram

    from fnirs_flow.execution.scientific_connectivity import frequency_band

    data = _array(raw)
    if data.ndim not in {1, 2} or data.shape[-1] < 3 or not np.isfinite(data).all():
        raise ValueError("Detrending and amplitude spectra require at least three finite samples per channel.")
    if op == "detrending":
        return _replace_raw(raw, detrend(data, axis=-1, type=p.get("type", "linear")))
    fs = sampling_rate(raw, p.get("sfreq"))
    low, high = frequency_band(p.get("fmin", 0.01), p.get("fmax", 0.1), fs)
    powers = np.frexp(np.max(np.abs(data), axis=-1, keepdims=True))[1]
    normalized = np.ldexp(data, -powers)
    normalized -= normalized[..., :1].copy()
    frequency, power = periodogram(normalized, fs=fs, scaling="spectrum", axis=-1)
    band = (low <= frequency) & (frequency <= high)
    spectrum = np.sqrt(power)
    denominator = spectrum[..., frequency > 0].sum(axis=-1)
    if not band.any() or np.any(denominator == 0):
        raise ValueError("ALFF and fALFF require resolved band bins and nonzero spectral amplitude.")
    return {
        "alff": np.ldexp(spectrum[..., band].mean(axis=-1), powers[..., 0]).tolist(),
        "falff": (spectrum[..., band].sum(axis=-1) / denominator).tolist(),
        "band_hz": [low, high], "sfreq_hz": fs, "method": "periodogram_amplitude",
    }


def separate_signal(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.haemoglobin_separation import separate_haemoglobin

    if p.get("method", "yamada_2012") != "yamada_2012" or "n_components" in p:
        raise ValueError("Functional–systemic separation supports the paired Yamada HbO/HbR method.")
    return separate_haemoglobin(raw, kf=p.get("kf", -.6), ks=p.get("ks"), step=p.get("step", .05))


def denoise_components(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    from sklearn.decomposition import PCA, FastICA

    data = _array(raw)
    if data.ndim != 2 or min(data.shape) < 2 or not np.isfinite(data).all():
        raise ValueError("Component methods require finite channels and observations.")
    rank = np.linalg.matrix_rank(data - data.mean(axis=1, keepdims=True))
    n = positive_count(p.get("n_components"), name="n_components")
    if n > rank:
        raise ValueError("n_components exceeds the rank of the centred signals.")
    if op == "pca_denoising":
        model = PCA(n_components=n, svd_solver="full").fit(data.T)
        return _replace_raw(raw, model.inverse_transform(model.transform(data.T)).T)
    if p.get("algorithm", "fastica") != "fastica":
        raise ValueError("ICA denoising supports FastICA with explicitly selected components.")
    model = FastICA(n_components=n, random_state=random_seed(p.get("random_state", 0)), whiten="unit-variance")
    components = model.fit_transform(data.T)
    exclude = p.get("exclude_components")
    if (
        not isinstance(exclude, (list, tuple)) or not exclude
        or any(type(index) is not int or not 0 <= index < n for index in exclude)
    ):
        raise ValueError("ICA denoising requires explicit valid component indices to remove.")
    components[:, list(exclude)] = 0
    return _replace_raw(raw, model.inverse_transform(components).T)


def correct_mara(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    from fnirs_flow.execution.mara_correction import mara_correct

    if hasattr(raw, "get_channel_types") and set(raw.get_channel_types()) != {"fnirs_od"}:
        raise ValueError("MARA requires optical density channels.")
    samples = mara_correct(_array(raw), inputs.get("artifact_mask", p.get("artifact_mask")),
                           sampling_rate(raw, p.get("sfreq")), smoothing=p.get("smoothing", .99))
    return _replace_raw(raw, samples)


def optical_sensitivity(call: ScientificInputs) -> Any:
    p = call.parameters
    from fnirs_flow.execution.spm_optical_sensitivity import spm_optical_sensitivity

    params = {**p, "_project_dir": call.context.parameters.get("_project_dir")}
    if "spatial_priors" in call.inputs:
        params["spatial_priors"] = call.inputs["spatial_priors"]
    return spm_optical_sensitivity(params)


def kalman_filter(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.motion_state_space import filter_random_walk

    return _replace_raw(raw, filter_random_walk(
        _array(raw), process_noise=p["process_noise"], measurement_noise=p["measurement_noise"],
        initial_variance=p.get("initial_variance", 1.0), initial_mean=p.get("initial_mean", 0.0),
    ))


def _channel_deviations(data: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    powers = np.frexp(np.max(np.abs(data), axis=1, keepdims=True))[1]
    shifted = np.ldexp(data, -powers)
    shifted -= shifted[:, :1].copy()
    spread = shifted.std(axis=1, keepdims=True)
    centered = shifted - shifted.mean(axis=1, keepdims=True)
    z = np.divide(np.abs(centered), spread, where=spread > 0, out=np.zeros_like(data))
    return z, spread == 0


def correct_signal(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    data = _array(raw)
    if op in {"cbsi", "cbsi_correction"}:
        if data.ndim != 2 or not data.size or data.shape[0] % 2 or not np.isfinite(data).all():
            raise ValueError("CBSI requires finite paired HbO/HbR channels.")
        types = raw.get_channel_types() if hasattr(raw, "get_channel_types") else p.get("chromophores")
        if types is None or list(types) != ["hbo", "hbr"] * (len(data) // 2):
            raise ValueError("CBSI requires HbO followed by HbR for every channel pair.")
        if np.any(np.all(data == data[:, :1], axis=1)):
            raise ValueError("CBSI is undefined for a resting chromophore with zero variance.")
        if hasattr(raw, "ch_names"):
            pairs = [name.rsplit(" ", 1)[0] for name in raw.ch_names]
            if pairs[::2] != pairs[1::2]:
                raise ValueError("CBSI requires matching optode identities within each HbO/HbR pair.")
        from fnirs_flow.adapters.mne_nirs_preprocessing import cbsi_motion_correction

        out = np.empty_like(data)
        out[::2], out[1::2] = cbsi_motion_correction(data[::2], data[1::2])
        return _replace_raw(raw, out)
    if op == "block_rejection":
        threshold = float(p.get("threshold", 5.0))
        blocks = np.asarray(inputs.get("blocks", p.get("blocks")))
        if (
            data.ndim != 2 or min(data.shape) < 1 or not np.isfinite(data).all() or not 0 < threshold < np.inf
            or blocks.ndim != 2 or blocks.shape[1] != 2 or not len(blocks) or blocks.dtype.kind not in "iu"
            or (blocks[:, 0] < 0).any() or (blocks[:, 0] >= blocks[:, 1]).any()
            or (blocks[:, 1] > data.shape[1]).any() or (blocks[1:, 0] < blocks[:-1, 1]).any()
        ):
            raise ValueError("Block rejection requires finite signals and ordered nonoverlapping sample ranges.")
        z, _ = _channel_deviations(data)
        bad_samples = np.any(z >= threshold, axis=0)
        return {"blocks": blocks.tolist(), "keep_mask": [
            not bad_samples[start:stop].any() for start, stop in blocks
        ], "threshold": threshold}
    if op == "spline_motion_correction":
        from fnirs_flow.adapters.mne_nirs_preprocessing import spline_motion_correction

        if p.get("method", "masked_cubic_interpolation") != "masked_cubic_interpolation":
            raise ValueError("This Atom supports cubic interpolation across explicitly masked samples.")
        if data.ndim != 2 or data.shape[1] < 4 or not np.isfinite(data).all():
            raise ValueError("Spline artifact repair requires finite channel-by-time signals.")
        mask = inputs.get("artifact_mask", p.get("artifact_mask"))
        if mask is None:
            raise ValueError("Supply a measured artifact mask for spline repair.")
        return _replace_raw(raw, spline_motion_correction(data, artifact_mask=mask))
    reference = inputs.get("reference", p.get("reference"))
    if reference is None:
        raise ValueError(f"{op} requires a reference signal")
    ref = finite_vector(reference, name="adaptive reference")
    if data.ndim != 2 or len(ref) != data.shape[1] or not np.isfinite(data).all():
        raise ValueError("The adaptive reference must align to all finite recording samples.")
    out = data.copy()
    lam = float(p.get("forgetting_factor", 0.99))
    if not 0 < lam <= 1:
        raise ValueError("forgetting_factor must be in (0, 1].")
    for ci, row in enumerate(data):
        w = 0.0
        cov = 1.0
        corrected = np.empty_like(row)
        for j, (sample, nuisance) in enumerate(zip(row, ref)):
            gain = cov * nuisance / (lam + nuisance * cov * nuisance)
            err = sample - w * nuisance
            w += gain * err
            cov = (cov - gain * nuisance * cov) / lam
            corrected[j] = err
        out[ci] = corrected
    return _replace_raw(raw, out)


def regress_nuisance(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    data = _array(raw)
    nuisance = _array(p.get("nuisance")) if p.get("nuisance") is not None else None
    if nuisance is None:
        raise ValueError(f"{op} requires a nuisance/reference signal")
    nuisance = np.atleast_2d(nuisance)
    if (data.ndim != 2 or nuisance.ndim != 2 or nuisance.shape[1] != data.shape[1]
            or not np.isfinite(data).all() or not np.isfinite(nuisance).all()):
        raise ValueError("Nuisance channels must align to every finite signal sample.")
    if not nuisance.size or not data.size:
        raise ValueError("Nuisance regression requires nonempty signals and regressors.")
    powers = np.frexp(np.max(np.abs(nuisance), axis=1, keepdims=True))[1]
    shifted = np.ldexp(nuisance, -powers)
    shifted -= shifted[:, :1].copy()
    shifted -= shifted.mean(axis=1, keepdims=True)
    powers = np.frexp(np.max(np.abs(shifted), axis=1, keepdims=True))[1]
    z = np.column_stack([np.ldexp(shifted, -powers).T, np.ones(data.shape[1])])
    if len(z) <= z.shape[1] or np.linalg.matrix_rank(z) != z.shape[1]:
        raise ValueError("Nuisance regression requires an identifiable design with residual degrees of freedom.")
    powers = np.frexp(np.max(np.abs(data), axis=1, keepdims=True))[1]
    signals = np.ldexp(data, -powers)
    signals -= signals[:, :1].copy()
    beta = np.linalg.lstsq(z, signals.T, rcond=None)[0]
    return _replace_raw(raw, np.ldexp(signals - (z @ beta).T, powers))


def dpf(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.acquisition.geometry import pathlength_factors

    age = float(p.get("age", raw))
    wavelength = float(p.get("wavelength_nm", 800.0))
    resolved = pathlength_factors(
        [wavelength], mode="scholkmann_wolf_frontal", age_years=age,
        region=p.get("region", "frontal"), source="Scholkmann and Wolf (2013)",
    )
    return {"dpf": resolved["values"][0], "age": age, "wavelength_nm": wavelength, "model": resolved["model"]}


def convert_mbll(call: ScientificInputs) -> Any:
    from fnirs_flow.acquisition.mbll import scale_wavelength_rows

    p = call.parameters
    return scale_wavelength_rows(
        _array(call.observations), p.get("pathlength_cm", p.get("distance_cm", 3.0)),
        p.get("extinction_coefficients", [1.486, 2.526]),
    )


def register_mni(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    points = _array(raw)
    affine = np.asarray(p.get("affine"), dtype=float)
    if (
        points.ndim != 2 or points.shape[1] != 3 or affine.shape != (4, 4)
        or not np.isfinite(points).all() or not np.isfinite(affine).all()
        or not np.allclose(affine[3], [0, 0, 0, 1]) or np.linalg.matrix_rank(affine) != 4
    ):
        raise ValueError(f"{op} requires finite Nx3 coordinates and an explicit invertible 4x4 affine.")
    projected = (affine @ np.column_stack([points, np.ones(len(points))]).T).T[:, :3]
    return {"coordinates": projected, "affine": affine}


def spectral_peak(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    data = _array(raw)
    if not data.size or data.ndim not in {1, 2} or data.shape[-1] < 3:
        raise ValueError("Peak spectral power requires at least three samples per channel.")
    return peak_spectral_power(
        data, fs=sampling_rate(raw, p.get("sfreq")), fmin=p.get("fmin", 0.5), fmax=p.get("fmax", 2.5),
        nperseg=p.get("nperseg"),
    )


def precolor(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from scipy.ndimage import gaussian_filter1d

    sigma = float(p.get("sigma", p.get("kernel_width", 1.0)))
    data = _array(raw)
    if data.ndim not in {1, 2} or not data.size or not np.isfinite(data).all() or not 0 < sigma < np.inf:
        raise ValueError("Gaussian precoloring requires finite signal samples and a positive kernel width.")
    return _replace_raw(raw, gaussian_filter1d(data, sigma=sigma, axis=-1))


def detect_artifacts(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    data = _array(raw)
    threshold = float(p.get("threshold", 5))
    if data.ndim != 2 or data.shape[1] < 3 or not 0 < threshold < np.inf:
        raise ValueError("Artifact detection requires channels by time and a positive z-score threshold.")
    if not np.isfinite(data).all():
        raise ValueError("Use explicit missing-data handling before z-score artifact detection.")
    z, flat = _channel_deviations(data)
    mask = (z > threshold) | flat
    return {"artifact_mask": mask, "threshold": threshold, "method": "channel_zscore"}


def stratified_channel_qc(call: ScientificInputs) -> dict:
    """Match SCI by physical pair. Every measured wavelength must pass."""
    import re

    p = call.parameters
    qc = call.inputs.get("channel_qc", p.get("channel_qc"))
    geometry = call.inputs.get("geometry", p.get("geometry"))
    if not isinstance(qc, dict) or not isinstance(geometry, dict):
        raise ValueError("Connect both channel_qc and geometry")
    threshold, cutoff = p.get("sci_threshold"), p.get("short_channel_max_mm")
    if threshold is None or type(threshold) not in (float, int) or not 0 <= threshold <= 1:
        raise ValueError("Specify sci_threshold in [0, 1]")
    if cutoff is None or type(cutoff) not in (float, int) or not np.isfinite(cutoff) or cutoff <= 0:
        raise ValueError("Specify positive short_channel_max_mm")
    names, scores = qc.get("channel_names", []), qc.get("sci_values", [])
    if not len(names) or len(names) != len(scores) or len(set(names)) != len(names):
        raise ValueError("Expected unique channel names paired with SCI values")
    measured: dict[str, dict[str, float | None]] = {}
    for name, score in zip(names, scores, strict=True):
        match = re.fullmatch(r"(S[0-9]+_D[0-9]+) ([0-9.]+)", str(name))
        key, wavelength = match.groups() if match else (str(name), "")
        if score is not None and np.isfinite(float(score)) and abs(float(score)) > 1:
            raise ValueError("SCI must lie in [-1, 1]")
        measured.setdefault(key, {})[wavelength] = None if score is None else float(score)
    distances = {}
    for item in geometry.get("channels", []):
        if "source_id" in item and "detector_id" in item:
            key = f"{item['source_id']}_{item['detector_id']}"
        else:
            key = str(item.get("channel_name", item.get("channel_id", "")))
        mm = item.get("distance_mm")
        if not key or key in distances or mm is None or not np.isfinite(float(mm)) or float(mm) <= 0:
            raise ValueError("Expected unique probe channels with positive distance_mm")
        distances[key] = float(mm)
    if distances.keys() != measured.keys() or len({tuple(sorted(v)) for v in measured.values()}) != 1:
        raise ValueError("Channel identifiers and wavelengths must match across QC and geometry")
    strata = {name: {"total": 0, "passed": 0, "invalid": 0} for name in ("short", "long")}
    for key, mm in distances.items():
        counts = strata["short" if mm <= cutoff else "long"]
        values = list(measured[key].values())
        valid = all(value is not None and np.isfinite(value) for value in values)
        counts["total"] += 1
        counts["invalid"] += int(not valid)
        counts["passed"] += int(valid and all(value is not None and value >= threshold for value in values))
    report = {}
    for name, counts in strata.items():
        total, passed = counts["total"], counts["passed"]
        report[name] = {**counts, "failed": total - passed, "pass_rate": passed / total if total else None}
    return {"qc_report": {**report, "sci_threshold": threshold, "short_channel_max_mm": cutoff,
                          "denominator": "all matched physical pairs, including invalid SCI",
                          "criterion": "all wavelengths >= sci_threshold"}}
