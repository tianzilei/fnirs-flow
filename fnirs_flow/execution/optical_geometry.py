"""Explicit head geometry and optional montage-conditioned embedding operators."""

from __future__ import annotations

import json
from hashlib import sha256
from itertools import pairwise

import numpy as np
from scipy.optimize import minimize
from scipy.spatial import cKDTree

from fnirs_flow.execution.dot_imaging import _array_field, _model, _positive
from fnirs_flow.execution.scientific_connectivity import sampling_rate
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array


def _points(v):
    points = _array_field(v, "3D positions", 2)
    if points.shape[1] != 3 or np.linalg.matrix_rank(points - points.mean(axis=0)) < 2:
        raise ValueError("Need at least three non-collinear points in a common axis convention.")
    return points


def scalp_registration(call: ScientificInputs):
    """Rigid, proper rotation between corresponding fiducials. No scale fitting."""
    obj = _model(call)
    src, dst = (_points(obj.get(key)) for key in ("measured_fiducials_mm", "atlas_fiducials_mm"))
    if src.shape != dst.shape:
        raise ValueError("Measured and atlas fiducials must correspond in order.")
    a, b = src.mean(axis=0), dst.mean(axis=0)
    u, _, vt = np.linalg.svd((src - a).T @ (dst - b))
    rotation = u @ np.diag([1, 1, np.sign(np.linalg.det(u @ vt))]) @ vt
    delta = b - a @ rotation
    return {
        "scalp_mm": _points(obj.get("scalp_mm")) @ rotation + delta,
        "row_rotation": rotation,
        "translation_mm": delta,
        "fiducial_residual_mm": np.linalg.norm(src @ rotation + delta - dst, axis=1),
    }


def pca_warp(call: ScientificInputs):
    """Harmening et al. IMAG.a.1073, vertex-distance variant of eq. 2.

    Modes are supplied in physical mm per unit coefficient, including any
    standardization factors. No atlas, faces or tissue segmentation are inferred.
    """
    proxy = _points(_model(call).get("scalp_mm"))
    p = call.parameters
    mean = _points(p.get("mean_vertices_mm"))
    modes = _array_field(p.get("modes_mm"), "modes_mm", 3)
    tissues = np.asarray(p.get("tissues"))
    separation = _positive(p.get("min_separation_mm"), "min_separation_mm", zero=True)
    if (
        modes.shape[1:] != mean.shape
        or tissues.shape != (len(mean),)
        or not {"scalp", "cortex"} <= set(tissues)
        or not set(tissues) <= {"scalp", "skull", "csf", "cortex"}
    ):
        raise ValueError("Supply joint scalp and cortex modes with matching tissue labels.")
    scalp = tissues == "scalp"
    if len(modes) > 3 * len(proxy) or np.linalg.matrix_rank(modes[:, scalp].reshape(len(modes), -1)) < len(modes):
        raise ValueError("Use fewer independent modes visible at the scalp.")

    def warp(coefficients):
        return mean + np.tensordot(coefficients, modes, axes=1)

    # The published regularizer compares adjacent supplied surfaces only.
    surfaces = [name for name in ("scalp", "skull", "csf", "cortex") if name in tissues]

    def loss(coefficients):
        current = warp(coefficients)
        trees = [cKDTree(current[tissues == name]) for name in surfaces]
        distance = trees[0].query(proxy)[0].sum()
        if separation:
            for a, b in pairwise(trees):
                pairs = a.sparse_distance_matrix(b, separation, output_type="coo_matrix")
                distance += (separation - pairs.data).sum()
        return float(distance)

    # Nearest-vertex assignments make this objective non-smooth.
    fit = minimize(loss, np.zeros(len(modes)), method="Powell")
    if not fit.success or not np.isfinite(fit.fun):
        raise ValueError("PCA shape optimization failed to converge.")
    result = warp(fit.x)
    return {
        "vertices_mm": result,
        "tissues": tissues.tolist(),
        "coefficients": fit.x,
        "vertex_residual_mm": cKDTree(result[scalp]).query(proxy)[0],
        "metric": "nearest_vertex",
        "surface_order": surfaces,
        "requires_mesh_qc": True,
    }


def _montage(call):
    raw = call.observations
    p = call.parameters
    if hasattr(raw, "get_channel_types"):
        if raw.info.get("bads"):
            raise ValueError("Resolve bad channels before montage mapping.")
        # MNE FIFFV_COORD_HEAD = 4. MtSi1005 expects head coordinates in metres.
        if any(ch.get("coord_frame") != 4 for ch in raw.info["chs"]):
            raise ValueError("Transform all channel positions to head coordinates before montage alignment.")
        names, types = raw.ch_names, raw.get_channel_types()
        positions = np.array([ch["loc"][:3] for ch in raw.info["chs"]])
    else:
        names, types, positions = p.get("channel_names"), p.get("channel_types"), p.get("positions_m")
    if (
        not isinstance(names, list)
        or not isinstance(types, list)
        or not all(isinstance(s, str) and s for s in names)
        or len(set(names)) != len(names)
        or len(names) != len(types)
        or not set(types) <= {"hbo", "hbr"}
    ):
        raise ValueError("Provide unique channel_names and corresponding hbo/hbr channel_types.")
    return names, types, positions


def _geometry_digest(names, types, xyz):
    source = json.dumps([names, types, "head", "m"], ensure_ascii=False).encode()
    return sha256(source + np.ascontiguousarray(xyz, dtype="<f8").tobytes()).hexdigest()


def montage_alignment(call: ScientificInputs):
    names, types, positions = _montage(call)
    xyz = _points(positions)
    if len(names) != len(xyz) or np.any(np.linalg.norm(xyz, axis=1) > 1):
        raise ValueError("Each channel needs a head position in metres.")
    try:
        from mtrenirs.alignment import MtSi1005
    except ImportError as exc:
        raise ImportError("Install fnirs-flow[mtrenirs] for MtSi1005.") from exc

    result = MtSi1005.align(positions=xyz, names=names, unit="m", frame="head")
    if not result.valid.all():
        raise ValueError("Unmapped channels in the MtSi1005 alignment.")
    return {
        "channel_names": names,
        "channel_types": types,
        "input_geometry_sha256": _geometry_digest(names, types, xyz),
        "positions_1005_m": result.ch_pos_1005,
        "slot_labels": list(result.slot_labels),
        "distance_m": result.distances,
        "method": result.method,
        "collisions": {str(i): list(labels) for i, labels in result.collisions.items()},
    }


def embedding(call: ScientificInputs):
    """Frozen public 10 s model. Do not download weights or accept project checkpoint files."""
    p = call.parameters
    montage = call.inputs.get("montage", p.get("montage"))
    names, types, source = _montage(call)
    if not isinstance(montage, dict) or names != montage.get("channel_names") or types != montage.get("channel_types"):
        raise ValueError("Montage and input must have identical channel order and types.")
    if source is not None and montage.get("input_geometry_sha256") != _geometry_digest(names, types, _points(source)):
        raise ValueError("Montage geometry differs from the current head positions. Recompute harmonization.")
    positions = _array_field(montage.get("positions_1005_m"), "positions_1005_m", 2)
    if positions.shape != (len(names), 3):
        raise ValueError("Invalid canonical montage shape.")
    x = _array_field(_array(call.observations), "haemoglobin", 2)
    if (
        x.shape[0] != len(names)
        or x.shape[1] % 100
        or not np.isclose(sampling_rate(call.observations, p.get("sfreq")), 10)
        or np.any(x.std(axis=1) == 0)
    ):
        raise ValueError("Provide varying signals at 10 Hz in whole 10-second windows.")
    from pathlib import Path

    try:
        from mtrenirs.models import MtReNIRS
        from mtrenirs.models.preprocessing import normalize_run
    except ImportError as exc:
        raise ImportError("Install fnirs-flow[mtrenirs] for MtReNIRS.") from exc

    if Path("mtrenirs-10s").is_file():
        raise ValueError("A local file shadows the bundled MtReNIRS checkpoint.")
    checkpoint = MtReNIRS._resolve_checkpoint("mtrenirs-10s")
    digest = sha256(checkpoint.read_bytes()).hexdigest()
    if digest != "0960d02f9437d86f0f1a670eace8905d58b33f3394e58d5c17a6451bbcb9484d":
        raise ValueError("Expected the pinned MtReNIRS 10 s encoder weights.")
    model = MtReNIRS.from_pretrained(
        checkpoint,
        device="cpu",
        ch_types=types,
        ch_pos_1005=positions,
        ch_pos_1005_valid=np.ones(len(names), dtype=bool),
    )
    normalized = normalize_run(x)
    features = model.embed(normalized, pool="none")[0].cpu().numpy()
    if not np.isfinite(features).all():
        raise ValueError("Non-finite MtReNIRS features.")
    return {
        "embeddings": features,
        "channel_names": names,
        "axes": ["window", "channel", "feature"],
        "model": "mtrenirs-10s",
        "checkpoint_sha256": digest,
        "normalization": "per_channel_run_z_clip_6",
        "mtrenirs_revision": "16c3082747b689233f123519d2590b88631afb2d",
        "input_geometry_sha256": montage.get("input_geometry_sha256"),
    }
