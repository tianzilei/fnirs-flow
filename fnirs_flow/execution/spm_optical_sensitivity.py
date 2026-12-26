"""Derive SPM fNIRS sensitivity from previously simulated optical Green functions."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np

from fnirs_flow.infrastructure.matlab import loadmat


def spm_optical_sensitivity(parameters):
    if parameters.get("method") != "spm_precomputed_mmc":
        raise ValueError("Select method='spm_precomputed_mmc' and provide the three SPM MAT files.")
    if any(key in parameters for key in ("mc_iterations", "mu_a_range", "mu_s_range", "head_model")):
        raise ValueError("Configure photon transport in the upstream Monte Carlo simulation.")
    inputs = (("dcm_model_path", "DCM"), ("position_path", "R"), ("green_function_path", "G"))
    material, fingerprints = [], {}
    root = Path(parameters.get("_project_dir") or Path.cwd())
    for key, variable in inputs:
        path = parameters.get(key)
        if not isinstance(path, (str, Path)) or Path(path).suffix.lower() != ".mat":
            raise ValueError(f"Provide {key} as an SPM MAT file containing {variable}.")
        content = (root / Path(path).expanduser()).read_bytes()
        document = loadmat(BytesIO(content), variable_names=[variable], simplify_cells=True)
        if not isinstance(document.get(variable), dict):
            raise ValueError(f"{key} is missing the SPM {variable} structure.")
        material.append(document[variable])
        fingerprints[key] = sha256(content).hexdigest()
    dcm, probe, green = material
    try:
        fields = dcm["Y"]["P"]
        radius = 3 * float(dcm["options"]["rs"])
        wavelengths = np.atleast_1d(np.asarray(fields["wav"], dtype=float))
        channel_indices = np.atleast_1d(fields["rois"])
        regions = dcm["xY"]
        region_list = [regions] if isinstance(regions, dict) else regions
        xyz = np.atleast_2d(np.asarray(green["xyz"], dtype=float).T)
        source_green, detector_green = (np.asarray(green[key], dtype=float) for key in ("s", "d"))
        source_ids, detector_ids = (np.atleast_1d(probe[key]["label"]) for key in ("s", "d"))
        detector_xyz = np.asarray(probe["d"]["xyzH"], dtype=float)
        if detector_xyz.shape == (3,) and len(detector_ids) == 1:
            detector_xyz = detector_xyz[:, None]
        detector_xyz = detector_xyz.T
        channel_map = np.asarray(probe["ch_sd"])
        if channel_map.shape == (3,):
            channel_map = channel_map[None, :]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("The SPM files need compatible DCM regions, probe mapping and Green function arrays.") from exc
    if channel_map.ndim != 2 or channel_map.shape[1] != 3 or detector_xyz.shape != (len(detector_ids), 3):
        raise ValueError("SPM requires xyzH shaped 3 by detectors and ch_sd shaped channels by 3.")
    if not np.isfinite(radius) or radius <= 0:
        raise ValueError("SPM sensitivity requires a positive distributed source radius (DCM.options.rs).")
    if "spatial_priors" in parameters:
        from fnirs_flow.execution.spm_dcm import ordered_dot_priors

        centers = ordered_dot_priors(region_list, parameters["spatial_priors"])
        region_list = [dict(row, xyz=center) for row, center in zip(region_list, centers, strict=True)]
        fingerprints["ordered_dot_xyz_mm"] = sha256(centers.astype("<f8").tobytes()).hexdigest()
    source_shape = (len(source_ids), len(xyz), len(wavelengths))
    detector_shape = (len(detector_ids), len(xyz), len(wavelengths))
    if (
        wavelengths.ndim != 1 or not len(wavelengths)
        or not np.isfinite(wavelengths).all() or np.any(wavelengths <= 0)
        or len(np.unique(wavelengths)) != len(wavelengths)
        or xyz.ndim != 2 or xyz.shape[1] != 3 or not len(xyz)
        or source_green.squeeze().shape != tuple(size for size in source_shape if size != 1)
        or detector_green.squeeze().shape != tuple(size for size in detector_shape if size != 1)
        or len(np.unique(source_ids)) != len(source_ids) or len(np.unique(detector_ids)) != len(detector_ids)
        or channel_indices.ndim != 1 or not len(channel_indices) or channel_indices.dtype.kind not in "iuf"
        or not np.isfinite(channel_indices).all() or np.any(channel_indices != np.floor(channel_indices))
        or np.any(channel_indices < 1) or np.any(channel_indices > len(channel_map))
        or len(np.unique(channel_indices)) != len(channel_indices)
        or not np.array_equal(channel_map[:, 0], np.arange(1, len(channel_map) + 1))
        or not all(np.isfinite(data).all() for data in (xyz, detector_xyz, source_green, detector_green))
        or np.any(source_green < 0) or np.any(detector_green < 0)
        or not isinstance(region_list, (tuple, list)) or not region_list
    ):
        raise ValueError("The dimensions of the SPM wavelengths, channels, probe, regions or Green functions disagree.")
    source_green = source_green.reshape(source_shape)
    detector_green = detector_green.reshape(detector_shape)

    nodes = np.arange(len(xyz))
    if "elem" in green:
        mesh = np.asarray(green["elem"])
        mesh = mesh.reshape(5, 1) if mesh.shape == (5,) else mesh
        if mesh.ndim != 2 or mesh.shape[0] != 5 or mesh.dtype.kind not in "iuf":
            raise ValueError("SPM Green function mesh requires a 5-by-elements integer array.")
        grey_nodes = mesh[:4, mesh[4] == 3].ravel()
        if (
            not len(grey_nodes) or not np.isfinite(grey_nodes).all() or np.any(grey_nodes != np.floor(grey_nodes))
            or np.any(grey_nodes < 1) or np.any(grey_nodes > len(xyz))
        ):
            raise ValueError("SPM Green function mesh needs valid gray-matter node indices.")
        nodes = np.unique(grey_nodes).astype(int) - 1

    channel_ids = channel_indices.astype(int)
    source_index = {label: i for i, label in enumerate(source_ids)}
    detector_index = {label: i for i, label in enumerate(detector_ids)}
    try:
        mapped = channel_map[channel_ids - 1]
        sources = [source_index[row[1]] for row in mapped]
        detectors = [detector_index[row[2]] for row in mapped]
    except KeyError as exc:
        raise ValueError("An SPM channel refers to an unknown optode label.") from exc
    nearest_by_detector = {}
    for index in set(detectors):
        squared_distance = np.sum((xyz - detector_xyz[index]) ** 2, axis=1)
        nearest = np.flatnonzero(squared_distance == squared_distance.min())
        if len(nearest) != 1:
            raise ValueError("Each SPM detector needs a unique nearest mesh node.")
        nearest_by_detector[index] = nearest.item()
    detector_nodes = [nearest_by_detector[index] for index in detectors]
    normalization = source_green[sources, detector_nodes, :]
    if np.any(normalization <= 0):
        raise ValueError("SPM source-to-detector fluence must be strictly positive.")
    result = []
    names = set()
    for region in region_list:
        if not isinstance(region, dict) or not isinstance(region.get("name"), str):
            raise ValueError("Each SPM region needs a name and a finite MNI coordinate.")
        name = region["name"].strip()
        if not name or name in names:
            raise ValueError("Each SPM region needs a unique, nonempty name.")
        names.add(name)
        center = np.asarray(region.get("xyz"), dtype=float)
        if center.shape != (3,) or not np.isfinite(center).all():
            raise ValueError("Each SPM region needs a name and a finite MNI coordinate.")
        distance = np.linalg.norm(xyz[nodes] - center, axis=1)
        selected = np.argsort(distance, kind="stable")
        selected = selected[distance[selected] < radius]
        if not len(selected):
            raise ValueError("The declared source radius contains no gray-matter nodes.")
        chosen = nodes[selected]
        # Split the exponents before multiplying. Intermediate Green products
        # can overflow or underflow while the normalized sensitivity is finite.
        s, se = np.frexp(source_green[np.asarray(sources)[:, None], chosen, :])
        d, de = np.frexp(detector_green[np.asarray(detectors)[:, None], chosen, :])
        norm, ne = np.frexp(normalization[:, None, :])
        with np.errstate(over="ignore", under="ignore"):
            sensitivity = np.ldexp(s * d / norm, se + de - ne)
        if not np.isfinite(sensitivity).all() or np.any((s > 0) & (d > 0) & (sensitivity == 0)):
            raise ValueError("SPM sensitivity exceeds the numeric range.")
        result.append({
            "region": name,
            "node_indices": chosen + 1,
            "mni_mm": xyz[chosen],
            "distance_mm": distance[selected],
            "sensitivity_values": sensitivity,
        })
    return {"sensitivity_map": {
        "method": "spm_precomputed_mmc",
        "channel_indices": channel_ids,
        "wavelengths_nm": wavelengths,
        "regions": result,
        "source_sha256": fingerprints,
    }}
