"""Reference-database ROI queries and one-ROI term association statistics."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .meta_reference import SPACE, XYZ, Features, StudysetRef, file_hash, fingerprint, positive

NFRI = "NIRS-SPM_v4_r1_NFRI_17"
MAX_INFERENCE_CELLS = 64_000_000


def _mask_hits(path, xyz):
    import nibabel as nib

    if not path.name.lower().endswith((".nii", ".nii.gz")):
        raise ValueError("Expected a NIfTI mask.")
    img = nib.load(str(path))
    if len(img.shape) != 3 or img.header.get_xyzt_units()[0] != "mm" or not np.isfinite(img.affine).all():
        raise ValueError("ROI mask requires a 3-D mm grid with a finite affine.")
    if not (img.header["sform_code"] or img.header["qform_code"]):
        raise ValueError("ROI mask requires an explicit affine.")
    if not np.isfinite(np.linalg.cond(img.affine)):
        raise ValueError("Singular mask affine.")
    data = np.asarray(img.dataobj)
    if not np.isin(data, [0, 1]).all() or not data.any():
        raise ValueError("A nonempty binary mask is required.")
    # Apply the inverse affine without BLAS matmul, which can report spurious
    # floating-point errors on macOS for finite N x 3 arrays under NumPy 2.
    inverse = np.linalg.inv(img.affine)
    indices = np.einsum("ij,nj->ni", inverse[:3, :3], xyz) + inverse[:3, 3]
    # Check bounds in floating point before casting distant points to integer.
    ijk = np.rint(indices)
    valid = ((ijk >= 0) & (ijk < np.array(img.shape))).all(axis=1)
    hits = np.zeros(len(xyz), bool)
    hits[valid] = data[tuple(ijk[valid].astype(np.intp).T)].astype(bool)
    return hits, dict(
        mask_sha256=file_hash(path),
        affine=img.affine.tolist(),
        voxels=int(data.sum()),
        sampling="nearest voxel centre",
        outside_grid=int((~valid).sum()),
    )


def select(ref: StudysetRef, params, registration=None, mask=None):
    mode, template = params.get("roi_mode", "channel"), params.get("template_id")
    name = params.get("roi_name", "").strip()
    if not name or mode not in {"sphere", "channel", "mask"}:
        raise ValueError("Specify the ROI name/source and one ROI mode.")
    if template != SPACE and not (mode == "channel" and template == NFRI):
        raise ValueError("Declare a compatible MNI template for this ROI.")
    explicit = [params.get(a + "_mm") for a in XYZ]
    if (
        (registration is not None) != (mode == "channel")
        or (mask is not None) != (mode == "mask")
        or (mode != "sphere" and any(v is not None for v in explicit))
        or (mode != "channel" and params.get("channel_id") is not None)
    ):
        raise ValueError("Ambiguous or missing ROI source. Supply exactly one of channel, sphere or mask.")
    roi = dict(name=name, mode=mode, template_id=template, unit="mm")
    xyz = ref.points[XYZ].to_numpy(dtype=float)
    if mode == "mask":
        if params.get("radius_mm") is not None:
            raise ValueError("Radius does not apply to a mask.")
        hit, info = _mask_hits(mask, xyz)
        roi.update(info)
    else:
        radius = positive(params.get("radius_mm"), "radius_mm")
        centre = explicit
        if mode == "channel":
            if (
                registration.get("stage") != "mni_cortex"
                or registration.get("unit") != "mm"
                or registration.get("template_id") != template
            ):
                raise ValueError("Cortical MNI registration, matching template and mm units required.")
            number = positive(params.get("channel_id"), "channel_id", integer=True)
            rows = [r for r in registration.get("channels", []) if r["channel_id"] == number]
            if len(rows) != 1:
                raise ValueError("Selected channel must occur exactly once.")
            centre = rows[0].get("cortex_mni_mm")
            roi.update(
                channel_id=number,
                registration_method=registration.get("method"),
                registration_sha256=fingerprint(registration),
                cortex_sd_mm=rows[0].get("cortex_sd_mm"),
                approximate_mni=template == NFRI,
            )
        if np.shape(centre) != (3,) or np.asarray(centre).dtype.kind not in "iuf" or not np.isfinite(centre).all():
            raise ValueError("Specify three finite cortical coordinates in MNI mm.")
        roi.update(centre_mm=np.asarray(centre).tolist(), radius_mm=radius)
        hit = np.linalg.norm(xyz - centre, axis=1) <= radius

    evidence = ref.points.loc[hit]
    selected = sorted(evidence.id.unique().tolist())
    background = sorted(set(ref.analyses.id).difference(selected))
    if not selected or not background:
        raise ValueError("ROI must yield both hits and background. Check the space, coverage and reference.")
    return dict(
        reference_sha256=ref.digest,
        roi=roi,
        selected=selected,
        background=background,
        hit_points=evidence.to_dict("records"),
    )


def decode(ref: StudysetRef, selection, features: Features, params):
    if ref.digest != selection.get("reference_sha256") or ref.digest != features.digest:
        raise ValueError("Reference mismatch between selection, studyset and annotations.")
    hit, other = selection["selected"], selection["background"]
    ids = set(ref.analyses.id)
    if (
        not hit
        or not other
        or set(hit) & set(other)
        or len(hit) + len(other) != len(ids)
        or set(hit) | set(other) != ids
        or not ref.analyses.study_id.is_unique
    ):
        raise ValueError("Selection must partition independent reference studies exactly once.")
    if (
        not set(features.ids) <= ids
        or len(set(features.ids)) != len(features.ids)
        or features.values.shape != (len(features.ids), len(features.terms))
        or len(set(features.terms)) != len(features.terms)
    ):
        raise ValueError("Term matrix keys or axes are invalid.")
    minimum = positive(params.get("min_studies"), "min_studies", integer=True)
    threshold = positive(params.get("frequency_threshold"), "frequency_threshold")
    strategy = params.get("inference", "descriptive")
    if strategy not in {"neurosynth", "descriptive"}:
        raise ValueError("Unknown inference mode.")
    # Missing documents and empty vectors are not evidence of term absence.
    pos = {key: i for i, key in enumerate(features.ids) if features.values.indptr[i + 1] > features.values.indptr[i]}
    selected = sorted(set(hit) & pos.keys())
    background = sorted(set(other) & pos.keys())
    n1, n0 = len(selected), len(background)
    if not n1 or not n0:
        raise ValueError("Both groups require informative text or native annotations.")
    order = selected + background
    matrix = features.values[[pos[k] for k in order]] >= threshold
    a = np.asarray(matrix[:n1].sum(axis=0)).ravel()
    b = np.asarray(matrix[n1:].sum(axis=0)).ravel()
    total = a + b
    keep = total >= minimum
    if not keep.any():
        raise ValueError("No term meets min_studies after thresholding.")
    expected = np.minimum(total, n1 + n0 - total) * min(n1, n0) / (n1 + n0)
    eligible = keep & (expected >= 5)
    table = (
        pd.DataFrame(
            dict(
                term=features.terms,
                selected_count=a,
                background_count=b,
                selected_n=n1,
                background_n=n0,
                selected_fraction=a / n1,
                background_fraction=b / n0,
                difference=a / n1 - b / n0,
                min_expected=expected,
                status=np.where(eligible, "descriptive", "sparse_or_constant"),
            )
        )
        .loc[keep]
        .set_index("term")
    )
    audit = dict(
        reference_sha256=ref.digest,
        selection_sha256=fingerprint(selection),
        roi=selection["roi"],
        weighting=features.audit["weighting"],
        annotation_sha256=fingerprint(features.audit),
        frequency_threshold=threshold,
        min_studies=minimum,
        inference=strategy,
        selected_n=n1,
        background_n=n0,
        excluded_uninformative=sorted(ids - pos.keys()),
        retained_terms=len(table),
        below_min_studies=int((~keep).sum()),
        sparse_or_constant=int((keep & ~eligible).sum()),
        tested_terms=0,
        interpretation="Reference literature associations only. No individual cognitive inference.",
    )
    if strategy == "neurosynth":
        prior = positive(params.get("prior"), "prior")
        correction = params.get("correction")
        if prior >= 1 or correction not in {"bh", "by", "bonferroni"}:
            raise ValueError("Specify a prior in (0,1) and a correction for each directional family.")
        audit.update(prior=prior, correction=correction, family="one ROI, separate forward and reverse families")
        if eligible.any():
            # Only the retained binary columns enter the dense NiMARE interface.
            if len(order) * int(eligible.sum()) > MAX_INFERENCE_CELLS:
                raise ValueError("Inference matrix exceeds 64 million cells. Restrict the vocabulary.")
            terms = np.asarray(features.terms)[eligible].tolist()
            binary = pd.DataFrame(matrix[:, eligible].toarray(), columns=terms)
            # Give terms private column names so a literal 'id' never collides with analysis keys.
            tokens = [f"t{i}" for i in range(len(terms))]
            binary.columns = tokens
            binary.insert(0, "id", order)
            from nimare.decode.discrete import neurosynth_decode

            result = neurosynth_decode(
                ref.points,
                binary,
                selected,
                ids2=background,
                features=tokens,
                frequency_threshold=1,
                min_studies=minimum,
                prior=prior,
                correction=correction,
            )
            result = result.loc[tokens]
            result.index = terms
            if not np.isfinite(result.values).all():
                raise ValueError("Nonfinite NiMARE statistics. Check term counts and reference independence.")
            # NiMARE's one-way reference is the mean hit count across tested terms.
            mean = a[eligible].mean()
            if len(terms) < 2 or min(mean, n1 - mean) < 5:
                result = result.drop(columns=["pForward", "zForward"])
                audit["forward_test_suppressed"] = "insufficient uniformity reference"
            table = table.join(result)
            table.loc[terms, "status"] = "tested"
            audit["tested_terms"] = len(terms)
    table = table.reset_index().sort_values(["difference", "term"], ascending=[False, True])
    rows = table.astype(object).where(table.notna(), None).to_dict("records")
    return {"results": rows, "audit": audit}
