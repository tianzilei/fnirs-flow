"""Explicit-distance multiwavelength MBLL using the installed MNE spectrum.

Uses the OMLC extinction table and the 0.2303/unit convention distributed with
MNE-Python (BSD-3-Clause). Geometry is supplied independently of coordinates.
"""

from copy import deepcopy
from pathlib import Path

import numpy as np

from .signals import file_hash


def geometry_distances(raw, acquisition, geometry):
    """Bind physical distances to the actual acquisition pair identities."""
    if geometry.get("unit") != "mm" or geometry.get("stage") != "subject":
        raise ValueError("MBLL_GEOMETRY_CONVENTION: subject-space geometry in mm required")
    if geometry.get("distance_source") == "unknown":
        raise ValueError("PHYSICAL_DISTANCE_REQUIRED: localization-only geometry cannot supply MBLL distances")
    rows = geometry["channels"]
    by_id = {row["channel_id"]: row for row in rows}
    if len(by_id) != len(rows):
        raise ValueError("MBLL_GEOMETRY_DUPLICATE_ID")
    mapping = {row["name"]: row for row in acquisition["mapping"]}
    distances = []
    for name in raw.ch_names:
        if name not in mapping:
            raise ValueError("MBLL_CHANNEL_MAPPING_CHANGED")
        channel = mapping[name]
        row = by_id.get(channel["channel_id"])
        if row is None:
            raise ValueError(f"MBLL_GEOMETRY_CHANNEL_MISSING: {channel['channel_id']}")
        if any(row.get(key) != channel.get(key) for key in ("source_id", "detector_id")) or (
            row.get("map_id") and channel.get("map_id") and row["map_id"] != channel["map_id"]
        ):
            raise ValueError(f"MBLL_GEOMETRY_IDENTITY_CONFLICT: {channel['channel_id']}")
        distance = row.get("distance_mm")
        if distance is None:
            raise ValueError("PHYSICAL_DISTANCE_REQUIRED: localization-only geometry cannot supply MBLL distances")
        if not np.isfinite(distance) or distance <= 0:
            raise ValueError("MBLL_PHYSICAL_DISTANCES_INVALID")
        distances.append(distance / 1000)
    return np.asarray(distances)


def explicit_distance_mbll(raw, factors, distances):
    import mne
    from scipy.io import loadmat

    if set(raw.get_channel_types()) != {"fnirs_od"}:
        raise ValueError("MBLL_OD_REQUIRED")
    table_path = Path(mne.__file__).parent / "data/extinction_coef.mat"
    table = loadmat(table_path)["extinct_coef"]
    waves = np.unique([ch["loc"][9] for ch in raw.info["chs"]])
    ppf = np.asarray(factors, float)
    distances = np.asarray(distances, float)
    if ppf.ndim == 0:
        ppf = np.full(len(waves), ppf)
    if (
        len(waves) < 2
        or ppf.shape != waves.shape
        or not np.isfinite(ppf).all()
        or np.any(ppf <= 0)
        or waves.min() < table[0, 0]
        or waves.max() > table[-1, 0]
    ):
        raise ValueError("MBLL_WAVELENGTH_FACTORS_INVALID")
    if distances.shape != (len(raw.ch_names),) or not np.isfinite(distances).all() or np.any(distances <= 0):
        raise ValueError("MBLL_PHYSICAL_DISTANCES_INVALID")
    extinction = np.column_stack([np.interp(waves, table[:, 0], table[:, i]) for i in (1, 2)]) * 0.2303
    names, values, locations, bads = [], [], [], []
    prefixes = list(dict.fromkeys(name.split()[0] for name in raw.ch_names))
    for prefix in prefixes:
        picks = [i for i, name in enumerate(raw.ch_names) if name.split()[0] == prefix]
        picks.sort(key=lambda i: raw.info["chs"][i]["loc"][9])
        if len(picks) != len(waves) or not np.array_equal([raw.info["chs"][i]["loc"][9] for i in picks], waves):
            raise ValueError("MBLL_INCOMPLETE_WAVELENGTH_PAIR")
        if not np.allclose(distances[picks], distances[picks[0]], rtol=0, atol=1e-12):
            raise ValueError("MBLL_PAIR_DISTANCE_MISMATCH")
        design = extinction * (distances[picks[0]] * ppf[:, None])
        if np.linalg.matrix_rank(design) < 2:
            raise ValueError("MBLL_SPECTRUM_RANK")
        values.extend(np.linalg.pinv(design) @ raw.get_data(picks=picks) * 1e-3)
        for kind in ("hbo", "hbr"):
            name = f"{prefix} {kind}"
            names.append(name)
            locations.append(raw.info["chs"][picks[0]]["loc"].copy())
            if any(raw.ch_names[i] in raw.info["bads"] for i in picks):
                bads.append(name)
    info = mne.create_info(names, raw.info["sfreq"], ch_types=[name.split()[1] for name in names])
    for channel, location in zip(info["chs"], locations, strict=True):
        channel["loc"] = location
    info["bads"] = bads
    info.set_meas_date(raw.info["meas_date"])
    result = mne.io.RawArray(np.array(values), info, first_samp=raw.first_samp, verbose=False)
    annotations = raw.annotations.copy()
    if annotations.orig_time is None:
        annotations.onset -= raw.first_time
    result.set_annotations(annotations)
    if hasattr(raw, "_fnirs_flow_acquisition"):
        result._fnirs_flow_acquisition = deepcopy(raw._fnirs_flow_acquisition)
        result._fnirs_flow_acquisition["stage"] = "concentration"
        metadata = result._fnirs_flow_acquisition["metadata"]
        metadata["history"] = [*metadata.get("history", []), "beer_lambert_law"]
        result._fnirs_flow_acquisition["metadata"]["mbll"] = {
            "method": "multiwavelength_pseudoinverse",
            "log_base": "e",
            "spectrum": "OMLC_via_installed_MNE",
            "spectrum_sha256": file_hash(table_path),
            "wavelengths_nm": waves.tolist(),
            "output_unit": "mol/L",
        }
    return result
