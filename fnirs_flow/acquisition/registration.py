"""NFRI real-space registration using the selected reference-brain dataset."""

from __future__ import annotations

import numpy as np

from .geometry import REFERENCES
from .reference_data import resolve_nirsspm_reference_dir
from .signals import file_hash
from .spatial import _channel_rows, _xyz


def register_nfri(geometry, reference_dir):
    from scipy.io import loadmat

    from fnirs_flow.adapters.nirsspm_projection import NirsspmSurfaceProjector, back_projection, projection_bs

    if geometry["stage"] != "subject" or geometry["source_frame"] in {"unknown", "mni"}:
        raise ValueError("NFRI_SUBJECT_FRAME_REQUIRED")
    if geometry.get("unit", "mm") != "mm":
        raise ValueError("NFRI_UNIT_REQUIRED: physical coordinates must be in mm")
    selected = [i for i, label in enumerate(REFERENCES) if label in geometry["references"]]
    if len(selected) < 4:
        raise ValueError("NFRI_REFERENCE_COUNT: at least four anatomical references required")
    real = _xyz([geometry["references"][REFERENCES[i]]["xyz_mm"] for i in selected], "anatomical references")
    design = np.column_stack([real, np.ones(len(real))])
    if np.linalg.matrix_rank(design) < 4:
        raise ValueError("NFRI_REFERENCE_RANK: affine references must span three dimensions")
    if not reference_dir:
        raise ValueError("NFRI_REFERENCE_DATA_REQUIRED")
    channels = _channel_rows(geometry["channels"])
    if any(row.get("xyz_mm") is None for row in channels):
        raise ValueError("NFRI_CHANNEL_POSITION_MISSING")
    points = _xyz([row["xyz_mm"] for row in channels], "subject channel locations")
    root = resolve_nirsspm_reference_dir(reference_dir)
    matdir = root / "nfri_functions/mat/nfri_mni_estimation"
    refs_path = matdir / "DMNI.mat"
    reference = loadmat(refs_path)
    head = loadmat(matdir / "HeadSurfEdgeMNI.mat")
    head_edge = np.column_stack([head[f"{axis}allHEM"].ravel() for axis in "xyz"])
    projector = NirsspmSurfaceProjector.from_reference_dir(root)
    optodes = geometry.get("optodes", {})
    if optodes:
        points = np.vstack([points, _xyz(list(optodes.values()), "subject optodes")])
    homogeneous = np.column_stack([points, np.ones(len(points))])
    head_by_reference, cortex_by_reference, residuals, transforms = [], [], [], []
    for index, surface in enumerate(projector.cortical_surfaces, start=1):
        target = reference[f"DMNI{index:04d}"][selected, :]
        transform = np.linalg.lstsq(design, np.column_stack([target, np.ones(len(target))]), rcond=None)[0]
        transforms.append(transform.T.tolist())
        registered = (homogeneous @ transform)[:, :3]
        head_by_reference.append(registered)
        cortex_by_reference.append(np.array([projection_bs(surface, point) for point in registered]))
        residuals.append(float(np.sqrt(np.mean(np.sum(((design @ transform)[:, :3] - target) ** 2, axis=1)))))
    heads = np.stack(head_by_reference)
    cortex = np.stack(cortex_by_reference)
    mean_head = np.array([back_projection(head_edge, point) for point in heads.mean(axis=0)])
    mean_cortex = np.array([back_projection(projector.brain_surface_edge, point) for point in cortex.mean(axis=0)])

    def sd(samples, representative):
        variances = np.sum((samples - representative[None, :, :]) ** 2, axis=0) / (len(samples) - 1)
        return np.column_stack([np.sqrt(variances), np.sqrt(variances.sum(axis=1))])

    hsd, csd = sd(heads, mean_head), sd(cortex, mean_cortex)
    files = [
        refs_path,
        matdir / "HeadSurfEdgeMNI.mat",
        matdir / "BrainSurfEdgeMNI.mat",
        *[matdir / f"CrtSrfMNISm{i:04d}.mat" for i in range(1, len(heads) + 1)],
    ]
    return {
        "stage": "mni_cortex",
        "unit": "mm",
        "method": "nfri_17_reference_affine_python",
        "source_frame": geometry["source_frame"],
        "template_id": "NIRS-SPM_v4_r1_NFRI_17",
        "reference_count": len(heads),
        "selected_references": [REFERENCES[i] for i in selected],
        "reference_sha256": {p.name: file_hash(p) for p in files},
        "reference_fit_rms_mm": residuals,
        "subject_to_reference_matrices": transforms,
        "affine_condition_number": float(np.linalg.cond(design)),
        "uncertainty_definition": "dispersion across reference brains relative to surface representative",
        "channels": [
            {
                **row,
                "head_mni_mm": mean_head[i].tolist(),
                "cortex_mni_mm": mean_cortex[i].tolist(),
                "head_sd_mm": hsd[i].tolist(),
                "cortex_sd_mm": csd[i].tolist(),
            }
            for i, row in enumerate(channels)
        ],
        "optodes": {
            label: {
                "subject_mm": xyz,
                "head_mni_mm": mean_head[len(channels) + i].tolist(),
                "cortex_mni_mm": mean_cortex[len(channels) + i].tolist(),
                "head_sd_mm": hsd[len(channels) + i].tolist(),
                "cortex_sd_mm": csd[len(channels) + i].tolist(),
            }
            for i, (label, xyz) in enumerate(optodes.items())
        },
    }
