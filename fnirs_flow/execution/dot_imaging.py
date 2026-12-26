"""Numerical DOT operators on labelled, wavelength-specific sensitivity matrices.

Equations 2 through 5 in Harmening et al., 10.1162/IMAG.a.1445.
Photon transport, segmentation and coordinate transforms remain upstream.
"""

from __future__ import annotations

import json
from hashlib import sha256
from typing import Any

import numpy as np
from scipy.linalg import solve

from fnirs_flow.analysis.numerics import finite_matmul
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array


def _array_field(value, key, ndim):
    array = np.asarray(value)
    if array.ndim != ndim or array.dtype.kind not in "iuf" or not array.size or not np.isfinite(array).all():
        raise ValueError(f"{key} requires a finite real {ndim}-dimensional array.")
    return array.astype(float, copy=False)


def _positive(value, key, *, zero=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not np.isfinite(value)
        or value < 0
        or not zero
        and value == 0
    ):
        raise ValueError(f"Supply a valid nonnegative {key}." if zero else f"Supply a positive {key}.")
    return float(value)


def _metadata(model, rows, columns):
    labels = model.get("channel_names")
    if (
        not isinstance(labels, (list, tuple))
        or len(labels) != rows
        or not all(isinstance(x, str) and x.strip() for x in labels)
        or len(set(labels)) != rows
    ):
        raise ValueError("Provide distinct channel_names in measurement order.")
    brain = np.asarray(model.get("brain_mask"))
    if brain.dtype.kind != "b" or brain.shape != (columns,) or not brain.any():
        raise ValueError("brain_mask must identify brain columns, with false reserved for scalp.")
    xyz = _array_field(model.get("mni_mm"), "mni_mm", 2)
    if xyz.shape != (columns, 3):
        raise ValueError("A three-dimensional MNI point in mm is required for each column.")
    return dict(
        channel_names=list(labels),
        brain_mask=brain,
        mni_mm=xyz,
        wavelength_nm=_positive(model.get("wavelength_nm"), "wavelength_nm"),
    )


def _model(call):
    obj = call.observations
    if not isinstance(obj, dict):
        raise ValueError("Provide the labelled optical model through input_data or observations.")
    return obj


def adjoint_sensitivity(call: ScientificInputs):
    """Each row is a matched source-detector pair at one wavelength."""
    obj = _model(call)
    src, det, reciprocal = [
        _array_field(obj.get(k), k, 2) for k in ("source_fluence", "detector_fluence", "reciprocal_fluence")
    ]
    if (
        src.shape != det.shape
        or reciprocal.shape != (len(src), 2)
        or np.any(src < 0)
        or np.any(det < 0)
        or np.any(reciprocal <= 0)
    ):
        raise ValueError("Need matched nonnegative fluences and two positive reciprocal measurements per row.")
    volume = _positive(call.parameters.get("voxel_volume_mm3"), "voxel_volume_mm3")
    # Only the final quotient needs to fit float64. Neither the unscaled
    # product nor the sum of reciprocal measurements necessarily does.
    s, se = np.frexp(src)
    d, de = np.frexp(det)
    v, ve = np.frexp(volume)
    re = np.frexp(reciprocal.max(axis=1, keepdims=True))[1]
    mean = np.ldexp(reciprocal, -re).mean(axis=1, keepdims=True)
    try:
        with np.errstate(over="raise"):
            matrix = np.ldexp(s * d * v / mean, se + de + ve - re)
    except FloatingPointError as exc:
        raise ValueError("Sensitivity exceeds the numeric range.") from exc
    if not np.isfinite(matrix).all() or np.any(np.max(matrix, axis=1) == 0):
        raise ValueError("Every measurement requires positive finite sensitivity.")
    return {**_metadata(obj, *src.shape), "sensitivity_mm": matrix}


def _sensitivity(call):
    obj = _model(call)
    a = _array_field(obj.get("sensitivity_mm"), "sensitivity_mm", 2)
    if (a < 0).any() or not np.all(a.max(axis=1) > 0):
        raise ValueError("Each measurement must have positive sensitivity in this absorption model.")
    return a, _metadata(obj, *a.shape)


def reachability(call: ScientificInputs):
    matrix, geometry = _sensitivity(call)
    cutoff = _positive(call.parameters.get("minimum_sensitivity_mm"), "minimum_sensitivity_mm", zero=True)
    sensitivity = matrix.sum(axis=0)
    covered = geometry["brain_mask"] & (sensitivity > cutoff)
    if not covered.any():
        raise ValueError("No brain location exceeds the declared sensitivity threshold.")
    return {**geometry, "sensitivity_mm": matrix, "summed_mm": sensitivity, "covered": covered}


def spatial_inverse(call: ScientificInputs):
    a, meta = _sensitivity(call)
    brain = meta["brain_mask"]
    covered = np.asarray(call.observations.get("covered"))
    if (
        covered.dtype.kind != "b"
        or covered.shape != brain.shape
        or not covered.any()
        or np.any(covered & (~brain | ~a.any(axis=0)))
    ):
        raise ValueError("Run cortical reachability first. Only sensitive brain columns can be covered.")
    penalty = _positive(call.parameters.get("lambda1"), "lambda1")
    s = np.hypot.reduce(a, axis=0)
    scale = np.zeros_like(s)
    for mask, key in ((brain, "lambda2_brain"), (~brain, "lambda2_scalp")):
        if mask.any():
            reg = _positive(call.parameters.get(key), key, zero=True)
            denom = np.hypot(s[mask], np.sqrt(reg) * s[mask].max())
            scale[mask] = np.divide(1.0, denom, where=denom > 0, out=np.zeros_like(denom))
    # Solve in measurement space. Never construct a voxel-by-voxel Gram matrix.
    weighted = a * scale
    gram = finite_matmul(weighted, weighted.T)
    ridge = penalty * penalty * float(np.linalg.eigvalsh(gram)[-1])
    if not np.isfinite(ridge) or ridge <= 0:
        raise ValueError("Regularization exceeds the supported numeric range.")
    gram.flat[:: len(gram) + 1] += ridge
    inverse = solve(gram, weighted, assume_a="pos").T * scale[:, None]
    return {**meta, "inverse_per_mm": inverse, "covered": covered, "summed_mm": a.sum(axis=0), "ridge": float(ridge)}


def reconstruct(call: ScientificInputs):
    """Apply one precomputed operator to the corresponding natural-log OD rows."""
    op = call.inputs.get("inverse", call.parameters.get("inverse"))
    if not isinstance(op, dict):
        raise ValueError("Connect a wavelength-specific inverse operator.")
    w = _array_field(op.get("inverse_per_mm"), "inverse_per_mm", 2)
    meta = _metadata(op, *w.T.shape)
    raw = call.observations
    data = _array_field(_array(raw), "od_data", 2)
    names = getattr(raw, "ch_names", call.parameters.get("channel_names"))
    if (
        not isinstance(names, (list, tuple))
        or len(names) != len(data)
        or len(set(names)) != len(data)
        or not set(meta["channel_names"]).issubset(names)
    ):
        raise ValueError("OD channels and inverse operator must align by unique channel names.")
    picks = [names.index(x) for x in meta["channel_names"]]
    token = call.parameters.get("alignment_id")
    if token is not None and (not isinstance(token, str) or not token.strip()):
        raise ValueError("alignment_id must identify a recording and its retained sample sequence.")
    binding = {"run": call.context.parameters.get("_run_identity"), "alignment": token}
    grid = [data.shape[1]]
    if hasattr(raw, "get_channel_types"):
        grid.extend([float(raw.info["sfreq"]), int(raw.first_samp), str(raw.info.get("meas_date"))])
        binding["subject"] = raw.info.get("subject_info")
        if token is None:
            # Bind both branches to the full OD recording, including any sample edits.
            binding["files"] = getattr(raw, "filenames", ())
            binding["channels"] = names
            binding["data"] = sha256(np.ascontiguousarray(data, dtype="<f8").tobytes()).hexdigest()
        for i in picks:
            if (
                raw.get_channel_types()[i] != "fnirs_od"
                or names[i] in raw.info.get("bads", [])
                or not np.isclose(raw.info["chs"][i]["loc"][9], meta["wavelength_nm"])
            ):
                raise ValueError("Each selected channel must be good OD at the operator wavelength.")
    elif token is None:
        raise ValueError("Array OD requires an alignment_id shared only by the same recording and sample grid.")
    provenance = sha256(json.dumps(binding, sort_keys=True, default=str).encode()).hexdigest()
    use = np.asarray(op.get("covered"))
    if use.dtype.kind != "b" or use.shape != (len(w),) or not use.any() or np.any(use & ~meta["brain_mask"]):
        raise ValueError("A valid cortical coverage mask is required.")
    summed = _array_field(op.get("summed_mm"), "summed_mm", 1)
    if summed.shape != use.shape or np.any(summed[use] <= 0):
        raise ValueError("Require positive sensitivity for each covered source.")
    return {
        "alignment_sha256": provenance,
        "sample_grid": grid,
        "absorption_per_mm": finite_matmul(w[use], data[picks]),
        "source_indices": np.flatnonzero(use),
        "mni_mm": meta["mni_mm"][use],
        "wavelength_nm": meta["wavelength_nm"],
        "summed_mm": summed[use],
    }


def unmix(call: ScientificInputs):
    """Unmix matched absorption images using Napierian coefficients per mm per molar."""
    a = _model(call)
    b = call.inputs.get("second_image", call.parameters.get("second_image"))
    if not isinstance(b, dict):
        raise ValueError("Connect the second_image at a different wavelength.")
    p = call.parameters
    wavelengths = [_positive(image.get("wavelength_nm"), "wavelength_nm") for image in (a, b)]
    if wavelengths[0] == wavelengths[1] or not np.array_equal(wavelengths, np.asarray(p.get("wavelengths_nm"))):
        raise ValueError("Specify two distinct wavelengths_nm in extinction row and image order.")
    ext = _array_field(p.get("extinction_per_mm_molar"), "extinction_per_mm_molar", 2)
    if ext.shape != (2, 2) or np.linalg.matrix_rank(ext) != 2 or (ext < 0).any():
        raise ValueError("Require identifiable two-wavelength extinction rows with columns HbO, HbR.")
    images = [_array_field(x.get("absorption_per_mm"), "absorption_per_mm", 2) for x in (a, b)]
    ids = [np.asarray(x["source_indices"]) for x in (a, b)]
    if a.get("sample_grid") != b.get("sample_grid"):
        raise ValueError("Images require matching recording time, sampling rate and first sample.")
    if not a.get("sample_grid") or not a.get("alignment_sha256") or a["alignment_sha256"] != b.get("alignment_sha256"):
        raise ValueError("Images require the same subject, recording and sample alignment.")
    if any(
        idx.dtype.kind not in "iu" or np.any(idx < 0) or idx.shape != (len(img),)
        or len(np.unique(idx)) != len(idx) or img.shape[1] != a["sample_grid"][0]
        for idx, img in zip(ids, images, strict=True)
    ):
        raise ValueError("Images require aligned sample axes and unique source indices.")
    coordinates = [_array_field(x.get("mni_mm"), "mni_mm", 2) for x in (a, b)]
    sensitivities = [_array_field(x.get("summed_mm"), "summed_mm", 1) for x in (a, b)]
    for idx, points, weights in zip(ids, coordinates, sensitivities, strict=True):
        if points.shape != (len(idx), 3) or weights.shape != idx.shape or np.any(weights <= 0):
            raise ValueError("Source coordinates and positive sensitivities must match the image rows.")
    shared, i, j = np.intersect1d(ids[0], ids[1], return_indices=True)
    xyz = coordinates[0][i]
    if not shared.size or not np.allclose(xyz, coordinates[1][j], rtol=0, atol=1e-6):
        raise ValueError("Images must have common covered locations with matching coordinates.")
    stack = np.stack((images[0][i], images[1][j]))
    hbo, hbr = np.linalg.solve(ext, stack.reshape(2, -1)).reshape(stack.shape)
    if not np.isfinite([hbo, hbr]).all():
        raise ValueError("Unmixed concentration exceeds the numeric range.")
    return {
        "source_indices": shared,
        "alignment_sha256": a["alignment_sha256"],
        "sample_grid": a["sample_grid"],
        "mni_mm": xyz,
        "hbo": hbo,
        "hbr": hbr,
        "unit": "M",
        "summed_mm": np.minimum(sensitivities[0][i], sensitivities[1][j]),
    }


def parcels(call: ScientificInputs):
    obj = _model(call)
    p = call.parameters
    labels = np.asarray(p.get("parcel_labels"))
    idx = np.asarray(obj["source_indices"])
    if (
        labels.ndim != 1
        or labels.dtype.kind != "U"
        or idx.ndim != 1
        or idx.dtype.kind not in "ui"
        or not idx.size
        or np.any(idx < 0)
        or np.max(idx) >= len(labels)
        or len(np.unique(idx)) != len(idx)
    ):
        raise ValueError("Supply parcel_labels in original source order, with empty labels outside the atlas.")
    kind = p.get("chromophore")
    if kind not in ("hbo", "hbr") or obj.get("unit") != "M":
        raise ValueError("Select hbo or hbr from a molar concentration image.")
    data = _array_field(obj[kind], kind, 2)
    weight = _array_field(obj["summed_mm"], "summed_mm", 1)
    if len(data) != len(idx) or len(weight) != len(idx) or (weight <= 0).any():
        raise ValueError("Image and positive sensitivity weights must match the covered sources.")
    if p.get("weighting") == "uniform":
        weight = np.ones_like(weight)
    elif p.get("weighting") != "sensitivity":
        raise ValueError("Choose uniform or sensitivity weighting.")
    names, signals, missing = [], [], []
    for label in dict.fromkeys(labels.tolist()):
        if not label:
            continue
        chosen = labels[idx] == label
        if chosen.any():
            local = weight[chosen]
            signals.append(np.average(data[chosen], axis=0, weights=local / local.max()))
            names.append(label)
        else:
            missing.append(label)
    if not signals:
        raise ValueError("No labelled parcel is covered.")
    return {
        "sample_grid": obj.get("sample_grid"),
        "alignment_sha256": obj.get("alignment_sha256"),
        "source_indices": idx,
        "haemoglobin": np.array(signals),
        "parcels": names,
        "uncovered": missing,
        "chromophore": kind,
        "unit": "M",
    }


def localization_error(call: ScientificInputs):
    obj = _model(call)
    xyz = _array_field(obj.get("mni_mm"), "mni_mm", 2)
    truth = _array_field(call.parameters.get("true_peak_mm"), "true_peak_mm", 1)
    field = _array_field(obj.get("activation"), "activation", 1)
    if xyz.shape != (len(field), 3) or truth.shape != (3,) or field.max() <= 0:
        raise ValueError("Provide matched MNI coordinates, a positive activation peak and ground truth.")
    distances = np.hypot.reduce(xyz - truth, axis=1)
    return {
        "peak_error_mm": float(distances[field.argmax()]),
        "containment_diameter_50_mm": float(2 * distances[field >= field.max() / 2].max()),
    }


def activation_map(call: ScientificInputs) -> dict[str, Any]:
    """Explicit linear contrast over samples, not a significance test."""
    obj = _model(call)
    kind = call.parameters.get("chromophore")
    if kind not in ("hbo", "hbr"):
        raise ValueError("Choose hbo or hbr.")
    signal = _array_field(obj.get(kind), kind, 2)
    contrast = _array_field(call.parameters.get("sample_contrast"), "sample_contrast", 1)
    if len(contrast) != signal.shape[1] or not np.any(contrast):
        raise ValueError("Specify a nonzero contrast with one coefficient per sample.")
    return {key: obj[key] for key in ("source_indices", "mni_mm", "sample_grid", "alignment_sha256") if key in obj} | {
        "activation": finite_matmul(signal, contrast),
        "chromophore": kind,
    }


def spatial_priors(call: ScientificInputs):
    obj = _model(call)
    xyz = _array_field(obj.get("mni_mm"), "mni_mm", 2)
    values = _array_field(obj.get("activation"), "activation", 1)
    ids = np.asarray(obj.get("source_indices"))
    rois = call.parameters.get("region_sources")
    if (
        not isinstance(rois, dict)
        or not rois
        or xyz.shape != (len(values), 3)
        or ids.shape != values.shape
        or ids.dtype.kind not in "iu"
        or len(np.unique(ids)) != len(ids)
    ):
        raise ValueError("Provide region_sources mapping named ROIs to prespecified source indices.")
    selected = {}
    for name, indices in rois.items():
        candidates = np.asarray(indices)
        if not name or candidates.ndim != 1 or candidates.dtype.kind not in "iu":
            raise ValueError("Each named region requires integer source indices.")
        inside = np.flatnonzero(np.isin(ids, candidates))
        if not len(inside) or values[inside].max() <= 0:
            raise ValueError(f"No covered positive peak for {name}.")
        peak = int(inside[values[inside].argmax()])
        selected[name] = xyz[peak].tolist()
    if len({tuple(x) for x in selected.values()}) != len(selected):
        raise ValueError("Regions must resolve to distinct locations.")
    return {"spatial_priors": selected}
