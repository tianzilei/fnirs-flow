"""Use NIRS-SPM v4 r1 to calculate a group statistic on rendered maps."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.io import savemat
from scipy.stats import f, t

from fnirs_flow.execution.spm_batch import run_spm_script, trusted_spm_root
from fnirs_flow.infrastructure.matlab import loadmat

_ORIGINAL = {
    "nirs_spm_group.m": "fb2bb35805894c366d11fc704555fdb1391fbb0ff0f62d7fb793f142b434cf47",
    "NIRS_Results_Viewer.m": "8ed9647e3b888b510f1561050a34a6f74ad2a3c26642f21ffc94a21d21192d96",
    "calc_LKC.m": "5011228fd6b4d6a98a1562fb887f4ec5b5d4f017742a2c2c657ec2900ec5c04a",
}
_VIEWS = {"ventral", "dorsal", "right", "left", "frontal", "occipital"}

_GROUP_SCRIPT = """addpath(getenv('FNIRS_SPM_SOURCE'));
addpath(pwd(), '-begin');
loaded = load('inputs.mat');
fname_ginterp_betas = cellstr(loaded.beta_files);
[gavg_beta, group_beta, ~, index_group, mask, brain_view, fname_interp_cov] = ...
    nirs_spm_group(fname_ginterp_betas, numel(fname_ginterp_betas));
save('group_avg.mat', 'gavg_beta', '-v7');
save('group_betas.mat', 'group_beta', '-v7');
SPM_nirs.nirs = struct('index_group', index_group, 'nsubj', numel(fname_ginterp_betas), ...
    'nsubj_mask', mask, 'brain_view', brain_view, 'level', 'group', 'Hb', loaded.chromophore, ...
    'fname_ginterp_avg_beta', 'group_avg.mat', 'fname_ginterp_beta', 'group_betas.mat', ...
    'fname_ginterp_cov', {fname_interp_cov});
xCon = struct('c', loaded.contrast(:), 'STAT', loaded.statistic);
Ic = 1;
dir_spm = [pwd() filesep];
"""


def _original_viewer_block(source: bytes) -> str:
    lines = source.decode("ascii").split("    case 'group'\r\n")
    sections = [line for line in lines if "stat = []; % T- or F-statistic matrix" in line[:380]]
    if len(sections) != 1:
        raise ValueError("The original NIRS-SPM group-statistic block could not be found.")
    return sections[0].split("        side_hemi = SPM_nirs.nirs.brain_view.index;", 1)[0]


def _workspace_file(root: Path, value) -> Path:
    if not isinstance(value, str) or not value or Path(value).suffix.lower() != ".mat":
        raise ValueError("Supply explicit NIRS-SPM beta and covariance MAT files for each subject.")
    return root / Path(value).expanduser()


def _load_map(root: Path, entry: dict, contrast: np.ndarray, maximum: int, view: str, chromophore: str):
    matrices, fingerprints = [], {}
    variables = {
        "beta_path": ("index_mask", "interp_beta"), "covariance_path": ("index_mask", "interp_var", "xCor", "df"),
    }
    for key, names in variables.items():
        path = _workspace_file(root, entry.get(key))
        kind = "beta" if key == "beta_path" else "cov"
        if not path.name.endswith(f"interp_{kind}_{view}{chromophore}.mat"):
            raise ValueError("Use original NIRS-SPM file names matching the declared view and chromophore.")
        source = path.read_bytes()
        fingerprints[key] = sha256(source).hexdigest()
        document = loadmat(BytesIO(source), variable_names=names, squeeze_me=False)
        if any(name not in document for name in names):
            raise ValueError(f"{key} is missing required NIRS-SPM fields.")
        if any(np.iscomplexobj(document[name]) for name in names):
            raise ValueError("NIRS-SPM maps must be real-valued.")
        matrices.append({name: np.asarray(document[name], dtype=float) for name in names})
    beta, cov = matrices
    mask = beta["index_mask"].ravel()
    df = cov["df"].ravel()
    xcor = cov["xCor"]
    if (
        not len(mask) or not np.isfinite(mask).all() or np.any(mask != np.floor(mask))
        or np.any(mask < 1) or np.any(mask > maximum) or len(np.unique(mask)) != len(mask)
        or beta["interp_beta"].shape != (len(contrast), len(mask))
        or not np.array_equal(mask, cov["index_mask"].ravel())
        or cov["interp_var"].size != len(mask) or np.any(cov["interp_var"] < 0)
        or len(df) != 2 or df[1] <= 0
        or xcor.shape != (len(contrast), len(contrast))
        or not all(np.isfinite(data).all() for row in matrices for data in row.values())
    ):
        raise ValueError("NIRS-SPM subject masks, coefficients, variances or degrees of freedom disagree.")
    # Fixed absolute tolerances would accept indefinite or asymmetric
    # covariance matrices when concentrations are expressed in small units.
    scale = float(np.max(np.abs(xcor))) or 1.0
    relative = xcor / scale
    if not np.allclose(relative, relative.T, atol=1e-12, rtol=1e-10):
        raise ValueError("The NIRS-SPM subject coefficient covariance must be symmetric.")
    if np.linalg.eigvalsh(relative)[0] < -1e-10 * np.linalg.norm(relative):
        raise ValueError("The NIRS-SPM subject coefficient covariance must be positive semidefinite.")
    with np.errstate(over="ignore", invalid="ignore"):
        variance = float(np.einsum("i,ij,j->", contrast, xcor, contrast))
    if not np.isfinite(variance) or variance <= 0:
        raise ValueError("NIRS-SPM contrast variance must be finite and positive.")
    for row in (beta, cov):
        row["index_mask"] = mask.astype(int)[None, :]
    cov["interp_var"], cov["df"] = cov["interp_var"].reshape(1, -1), df[None, :]
    return beta, cov, fingerprints


def nirs_spm_group(parameters):
    if parameters.get("method") != "nirs_spm_v4r1" or parameters.get("coverage", "complete") != "complete":
        raise ValueError("Select method='nirs_spm_v4r1' and complete subject coverage.")
    view, chromophore = parameters.get("view"), parameters.get("chromophore")
    contrast = np.asarray(parameters.get("contrast"), dtype=float)
    statistic = parameters.get("statistic", "T")
    if (
        view not in _VIEWS or chromophore not in {"HbO", "HbR", "HbT"} or statistic not in {"T", "F"}
        or contrast.ndim != 1 or not len(contrast) or not np.isfinite(contrast).all() or not np.any(contrast)
    ):
        raise ValueError("Specify one contrast vector, T or F statistic, a rendered view and a chromophore.")
    subjects = parameters.get("subjects")
    if not isinstance(subjects, list) or len(subjects) < 2 or any(not isinstance(row, dict) for row in subjects):
        raise ValueError("Provide NIRS-SPM maps from at least two independent subjects.")
    identities = [row.get("subject_id") for row in subjects]
    if any(not isinstance(item, str) or not item.strip() for item in identities):
        raise ValueError("Each NIRS-SPM subject needs an explicit identifier.")
    identities = [item.strip() for item in identities]
    if len(set(identities)) != len(identities):
        raise ValueError("NIRS-SPM group maps require distinct subject identifiers.")

    base = Path(parameters.get("_project_dir") or Path.cwd())
    source = base / Path(parameters.get("nirs_spm_path") or "").expanduser()
    spm = trusted_spm_root(parameters.get("spm_path"), base)
    if not (spm / "spm_SpUtil.m").is_file() or not (spm / "Contents.m").is_file():
        raise ValueError("Provide spm_path to a Statistical Parametric Mapping installation.")
    spm_source = {
        name: sha256((spm / name).read_bytes()).hexdigest()
        for name in ("spm_SpUtil.m", "spm_sp.m", "spm_svd.m")
    }
    original = {name: (source / name).read_bytes() for name in _ORIGINAL}
    if {name: sha256(content).hexdigest() for name, content in original.items()} != _ORIGINAL:
        raise ValueError("The three computational sources must match the original NIRS-SPM v4 r1 release.")

    rows, cols = 362, 362 if view in {"frontal", "occipital"} else 434
    maps = [_load_map(base, row, contrast, rows * cols, view, chromophore) for row in subjects]
    fingerprints = [item[2] for item in maps]
    if len({_workspace_file(base, row["covariance_path"]).resolve() for row in subjects}) != len(maps):
        raise ValueError("NIRS-SPM group inference requires a separate covariance file per subject.")
    beta_signatures = set()
    for beta, _, _ in maps:
        # Pixel order and the sign bit of zero do not identify participants.
        indices = beta["index_mask"].ravel()
        order = np.argsort(indices)
        values = beta["interp_beta"][:, order] + 0.0
        beta_signatures.add(sha256(indices[order].tobytes() + values.tobytes()).hexdigest())
    if len(beta_signatures) != len(maps):
        raise ValueError("NIRS-SPM group inference cannot reuse an identical subject beta map.")
    pixels = set(maps[0][0]["index_mask"].ravel())
    for beta, _, _ in maps[1:]:
        pixels.intersection_update(beta["index_mask"].ravel())
    if not pixels:
        raise ValueError("NIRS-SPM group maps have no pixels covered by every subject.")
    if any(i % rows == 0 or (i - 1) // rows == cols - 1 for i in pixels):
        raise ValueError("NIRS-SPM group statistics require interior pixels for the original curvature calculation.")

    with TemporaryDirectory(prefix="fnirs-nirs-spm-") as tmp:
        directory = Path(tmp)
        for name in ("nirs_spm_group.m", "calc_LKC.m"):
            (directory / name).write_bytes(original[name])
        betas = []
        suffix = f"_{view}{chromophore}.mat"
        for number, (beta, cov, _) in enumerate(maps, 1):
            prefix = f"participant{number:03d}_interp_"
            betas.append("./" + prefix + "beta" + suffix)
            savemat(directory / betas[-1], {**beta, "xX": {"num_regressors": len(contrast)}})
            savemat(directory / (prefix + "cov" + suffix), cov)
        savemat(directory / "inputs.mat", {
            "beta_files": np.asarray(betas, dtype=object)[:, None], "chromophore": chromophore,
            "statistic": statistic, "contrast": contrast,
        })
        # The original viewer's save has no format flag. Make Octave write a MATLAB-readable MAT file.
        script = "if exist('OCTAVE_VERSION', 'builtin'), save_default_options('-mat7-binary'); end\n" + _GROUP_SCRIPT
        script += _original_viewer_block(original["NIRS_Results_Viewer.m"])
        script += """
LKC = SPM_nirs.nirs.LKC{SPM_nirs.nirs.brain_view.index};
engine_version = version();
save('derived.mat', 'LKC', 'engine_version', '-v7');
"""
        run_spm_script(directory, script, {"FNIRS_SPM_SOURCE": str(spm.resolve())}, seconds=180)
        native = loadmat(directory / f"ginterp_{statistic}_1{suffix}", squeeze_me=True)
        derived = loadmat(directory / "derived.mat", squeeze_me=True)
    indices = np.atleast_1d(native["index_mask"])
    values = np.atleast_1d(native["stat"])
    degrees = np.atleast_1d(native["df"])
    lkc = np.asarray(derived["LKC"], dtype=float)
    if (
        values.shape != indices.shape or not np.array_equal(indices, sorted(pixels))
        or degrees.shape != (2,) or degrees[1] <= 0 or lkc.shape != (3,)
        or not all(np.isfinite(a).all() for a in (values, degrees, lkc))
        or (statistic == "F" and (degrees[0] <= 0 or np.any(values < 0)))
    ):
        raise ValueError("The original NIRS-SPM result has invalid statistics, coverage or residual curvatures.")
    return {"group_results": {
        "statistic": statistic, "values": values, "pixel_indices_one_based": indices,
        "degrees_of_freedom": degrees, "brain_view": view, "image_shape": [rows, cols],
        "chromophore": chromophore, "contrast": contrast, "subject_ids": identities,
        "p_value": 2 * t.sf(np.abs(values), degrees[1]) if statistic == "T" else f.sf(values, *degrees),
        "p_value_tail": "two-sided" if statistic == "T" else "upper",
        "p_value_correction": "none", "lkc": lkc, "subject_file_sha256": fingerprints,
        "nirs_spm_source_sha256": _ORIGINAL, "spm_helper_sha256": spm_source,
        "reference_script_sha256": sha256(script.encode()).hexdigest(),
        "engine_version": derived["engine_version"],
    }}
