"""Prepare named MNE Hb pairs for independent stimulus inference."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.analysis.hb_stimulus import infer_hb_stimuli


def _geometry(signal, channels, used):
    """Require matching source and detector coordinates for each chromophore."""
    from fnirs_flow.flow.operation_parameters import SHORT_CHANNEL_THRESHOLD_M

    positions = []
    for name in used:
        pair = [signal.info["chs"][channels[name][kind]] for kind in ("hbo", "hbr")]
        coords = np.asarray([ch["loc"][3:9] for ch in pair])
        if not np.isfinite(coords).all() or not np.allclose(coords[0], coords[1], atol=1e-6, rtol=0):
            return None
        positions.append(coords[0].reshape(2, 3))
    xyz = np.asarray(positions)
    lengths = np.linalg.norm(xyz[:, 0] - xyz[:, 1], axis=1)
    if (lengths <= 0).any() or (lengths > 1).any():
        return None
    return xyz.mean(axis=1), lengths >= SHORT_CHANNEL_THRESHOLD_M


def _neighborhoods(layout, size):
    """Define neighborhoods from long-channel midpoints before scoring Hb."""
    from scipy.spatial.distance import cdist

    if layout is None:
        return None
    positions, long = layout
    midpoints = positions[long]
    if len(midpoints) < size or len(np.unique(midpoints, axis=0)) != len(midpoints):
        return None
    nearest = np.argsort(cdist(midpoints, midpoints), kind="stable")[:, :size]
    return np.unique(np.sort(nearest, axis=1), axis=0).tolist()


def _regress_nearest(arrays, names, layout, max_distance_mm):
    """Remove a matched short trace per chromophore without fitting over censored samples."""
    from scipy.spatial.distance import cdist

    if layout is None:
        raise ValueError("HB_GEOMETRY: nearest regression requires measured optode coordinates.")
    positions, long = layout
    targets, refs = np.flatnonzero(long), np.flatnonzero(~long)
    if not len(refs) or not len(targets):
        raise ValueError("HB_SHORT: select both long and short pairs for nearest regression.")
    distances = cdist(positions[long], positions[~long]) * 1000
    links = []
    for row, target in enumerate(targets):
        col = distances[row].argmin()
        reference = refs[col]
        distance = float(distances[row, col])
        if distance > max_distance_mm:
            raise ValueError(f"HB_SHORT: no short pair within max_short_distance_mm for {names[target]}.")
        for data in arrays:
            trace, short = data[target], data[reference]
            valid = np.isfinite(trace) & np.isfinite(short)
            if valid.sum() < 3 or np.all(short[valid] == short[valid][0]):
                raise ValueError(f"HB_SHORT: insufficient usable variation in {names[reference]}.")
            # Scale the two traces independently. The projection is unchanged
            # when the reference and the target have different units.
            x, y = short[valid], trace[valid]
            power = np.frexp(np.max(np.abs(y)))[1]
            x = np.ldexp(x, -np.frexp(np.max(np.abs(x)))[1])
            y = np.ldexp(y, -power)
            x, y = x - x[0], y - y[0]
            x, y = x - x.mean(), y - y.mean()
            residual = y - x * (np.sum(x * y) / np.sum(x * x))
            with np.errstate(over="ignore"):
                trace[valid] = np.ldexp(residual, power) if residual.std() > y.std() * 1e-12 else 0.0
            if not np.isfinite(trace[valid]).all():
                raise ValueError("HB_SHORT: corrected values exceed numeric range.")
            trace[~valid] = np.nan
        links.append({"target": names[target], "reference": names[reference], "distance_mm": distance})
    return links


def infer_recording(raw: Any, *, pairs: list[str] | None = None, sci_threshold: float | None = None,
                    support_mode: str = "global", neighborhood_size: int = 5,
                    short_regression: str = "off", max_short_distance_mm: float = 25.0,
                    ppf: float = 6.0, tddr: bool = True, bandpass: list[float] | None = None,
                    **search: Any) -> dict[str, Any]:
    """Accept CW, OD or Hb from any MNE-compatible reader; never mutate the recording."""
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.adapters.mne_nirs_analysis import qc_exclusion_indices

    adapter = MneNirsAdapter()
    signal = raw.copy().load_data()
    kinds = set(signal.get_channel_types())
    if bandpass is not None and (
        len(bandpass) != 2 or not 0 < bandpass[0] < bandpass[1] < signal.info["sfreq"] / 2
    ):
        raise ValueError("HB_BANDPASS: require 0 < low < high < Nyquist.")
    qc = None
    if kinds == {"fnirs_cw_amplitude"}:
        signal = adapter.to_optical_density(signal)
    if set(signal.get_channel_types()) == {"fnirs_od"}:
        if sci_threshold is not None:
            qc = adapter.compute_qc(signal, sci_threshold=sci_threshold)
        if tddr:
            signal = adapter.apply_motion_correction(signal, method="tddr")
        if bandpass is not None:
            signal = adapter.apply_filter(signal, l_freq=bandpass[0], h_freq=bandpass[1])
        if isinstance(ppf, (bool, np.bool_)) or not np.isscalar(ppf) or not np.isfinite(ppf) or ppf <= 0:
            raise ValueError("HB_PPF: pathlength factor must be positive")
        from mne.preprocessing.nirs import source_detector_distances

        distances = source_detector_distances(signal.info)
        if not np.isfinite(distances).all() or np.any(distances <= 0) or np.any(distances > 1):
            raise ValueError("HB_GEOMETRY: positive source-detector distances in metres required for conversion")
        # Beer-Lambert conversion uses the first wavelength's path length
        # for the entire pair. Reject conflicting geometry before conversion.
        geometry = np.asarray([ch["loc"][3:9] for ch in signal.info["chs"]])
        if len(geometry) % 2 or not np.allclose(geometry[::2], geometry[1::2], atol=1e-6, rtol=0):
            raise ValueError("HB_GEOMETRY: wavelength pair has inconsistent optode positions")
        signal = adapter.to_haemoglobin(signal, ppf=ppf)
    elif sci_threshold is not None:
        raise ValueError("HB_SCI: SCI requires intensity or optical density before Hb conversion")
    if set(signal.get_channel_types()) != {"hbo", "hbr"}:
        raise ValueError("HB_INPUT: paired HbO and HbR required")
    if kinds == {"hbo", "hbr"} and bandpass is not None:
        signal = adapter.apply_filter(signal, l_freq=bandpass[0], h_freq=bandpass[1])
    excluded = set(qc_exclusion_indices(signal, qc)) if qc is not None else set()
    excluded.update(i for i, name in enumerate(signal.ch_names) if name in signal.info["bads"])
    channels: dict[str, dict[str, int]] = {}
    for idx, (name, kind) in enumerate(zip(signal.ch_names, signal.get_channel_types(), strict=True)):
        pair = name.rsplit(" ", 1)[0]
        if kind in channels.setdefault(pair, {}):
            raise ValueError("HB_PAIRS: duplicate chromophore for one pair")
        channels[pair][kind] = idx
    selected = list(channels) if pairs is None else pairs
    if len(set(selected)) != len(selected) or any(set(channels.get(p, {})) != {"hbo", "hbr"} for p in selected):
        raise ValueError("HB_PAIRS: missing or duplicate requested pair")
    used = [p for p in selected if not excluded.intersection(channels[p].values())]
    if not used:
        raise ValueError("HB_PAIRS: no usable pairs")
    if support_mode not in ("auto", "global", "local") or type(neighborhood_size) is not int or neighborhood_size < 3:
        raise ValueError("HB_PARAMETERS: choose global, local or auto and a neighborhood_size of at least 3")
    if (short_regression not in ("off", "nearest") or type(max_short_distance_mm) not in (int, float)
            or not np.isfinite(max_short_distance_mm) or max_short_distance_mm <= 0):
        raise ValueError("HB_PARAMETERS: choose off or nearest and a positive max_short_distance_mm.")
    nearest = short_regression == "nearest"
    if nearest and getattr(raw, "_fnirs_flow_short_channel_regression", False):
        raise ValueError("HB_SHORT: short-channel regression already applied upstream.")
    layout = _geometry(signal, channels, used) if nearest or support_mode != "global" else None
    groups = _neighborhoods(layout, neighborhood_size) if support_mode != "global" else None
    warnings = []
    if support_mode != "global" and groups is None:
        reason = "Local support needs matching optode positions and enough distinct long channels."
        if support_mode == "local":
            raise ValueError("HB_GEOMETRY: " + reason)
        warnings.append(reason + " Using global support.")
    arrays = [signal.get_data(picks=[channels[p][kind] for p in used], reject_by_annotation="NaN")
              for kind in ("hbo", "hbr")]
    links = _regress_nearest(arrays, used, layout, max_short_distance_mm) if nearest else []
    if (groups or nearest) and layout is not None:
        long = layout[1]
        arrays = [a[long] for a in arrays]
        used = [used[i] for i in np.flatnonzero(long)]
    sfreq = float(signal.info["sfreq"])
    rows = infer_hb_stimuli(arrays[0], arrays[1], sfreq, pair_names=used, support_groups=groups, **search)
    if not rows:
        warnings.append("No candidate met the support criteria. This does not establish an absence of stimuli.")
    score_mode = search.get("score_mode", "paired")
    method = "paired_hrf_local_v1" if groups else "paired_hrf_correlation_v1"
    interpretation = "Exploratory timing candidates only. Preserve measured triggers for inference."
    if score_mode == "cbsi":
        method = "cbsi_hrf_v1"
        interpretation += " Contrast matches also occur at rest. Check the candidate rate on control recordings."
    return {"method": method, "score_mode": score_mode,
            "short_regression": short_regression, "short_references": links,
            "min_projection_sd": search.get("min_projection_sd", 1.5) if score_mode == "cbsi" else None,
            "max_short_distance_mm": max_short_distance_mm if nearest else None,
            "time_origin": "first_stored_sample", "warnings": warnings,
            "interpretation": interpretation,
            "support_mode_used": "local" if groups else "global",
            "support_groups": [[used[i] for i in g] for g in groups] if groups else [used],
            "sampling_hz": sfreq, "pairs_used": used, "pairs_excluded": [p for p in selected if p not in used],
            "input_types": sorted(kinds), "candidates": rows}
