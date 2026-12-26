"""Run the original SPM fNIRS DCM inversion for a prepared deterministic model."""

from __future__ import annotations

import os
import re
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.io import savemat
from scipy.sparse import issparse

from fnirs_flow.execution.spm_batch import HISTORICAL_SOLVERS, run_spm_script, trusted_spm_root
from fnirs_flow.infrastructure.matlab import loadmat

_SCRIPT = """root = getenv('FNIRS_SPM_SOURCE');
addpath(root);
addpath(fullfile(root, 'toolbox', 'dcm_fnirs'));
spm('defaults', 'fmri');
spm_get_defaults('cmdline', true);
if exist('OCTAVE_VERSION', 'builtin')
    compatibility = getenv('FNIRS_SPM_OCTAVE_COMPAT');
    if ~isempty(compatibility), addpath(compatibility); end
    bundled_signal = fullfile(root, 'external', 'fieldtrip', 'external', 'signal');
    if exist(fullfile(bundled_signal, 'butter.m'), 'file') && exist(fullfile(bundled_signal, 'filtfilt.m'), 'file')
        addpath(bundled_signal);
    else
        pkg('load', 'signal');
    end
    bundled_stats = fullfile(root, 'external', 'fieldtrip', 'external', 'stats');
    if exist(fullfile(bundled_stats, 'nanmean.m'), 'file'), addpath(bundled_stats); end
end
loaded = load('model.mat', 'DCM');
paths = load('paths.mat', 'recording_files');
DCM = loaded.DCM;
if exist('dot_priors.mat', 'file')
    prior = load('dot_priors.mat', 'xyz');
    for k = 1:numel(DCM.xY)
        DCM.xY(k).xyz = prior.xyz(k, :)';
    end
end
DCM.Y.P.fname.nirs = paths.recording_files(:);
DCM.Y.P.fname.pos = fullfile(pwd(), 'probe.mat');
DCM.Y.P.fname.g = fullfile(pwd(), 'greens.mat');
DCM.options.nograph = true;
estimated = spm_dcm_fnirs_estimate(DCM);
posterior = estimated.Ep;
posterior_covariance = full(estimated.Cp);
free_energy = estimated.F;
[spm_version, spm_revision] = spm('Ver');
engine_version = version();
save('inversion.mat', 'posterior', 'posterior_covariance', 'free_energy', ...
    'spm_version', 'spm_revision', 'engine_version', '-v7');
"""

_SOURCES = (
    "spm_nlsi_GN.m", "toolbox/dcm_fnirs/spm_dcm_fnirs_estimate.m",
    "toolbox/dcm_fnirs/spm_fx_fnirs.m", "toolbox/dcm_fnirs/spm_fnirs_sensitivity.m",
    "toolbox/dcm_fnirs/spm_gx_state_fnirs.m", "toolbox/dcm_fnirs/spm_dcm_fnirs_priors.m", "spm_Ce.m",
    "external/fieldtrip/preproc/ft_preproc_highpassfilter.m",
    "external/fieldtrip/preproc/ft_preproc_bandstopfilter.m",
)

_PREPARED_SCRIPT = """root = getenv('FNIRS_SPM_SOURCE');
addpath(root);
addpath(fullfile(root, 'toolbox', 'dcm_fnirs'));
if exist('OCTAVE_VERSION', 'builtin')
    compatibility = getenv('FNIRS_SPM_OCTAVE_COMPAT');
    if ~isempty(compatibility), addpath(compatibility); end
end
spm('defaults', 'fmri');
spm_get_defaults('cmdline', true);
addpath(pwd(), '-begin');
solver_path = which('spm_nlsi_GN');
assert(strcmp(solver_path, fullfile(pwd(), 'spm_nlsi_GN.m')));
archive = load('model.mat', 'DCM');
M = archive.DCM.M;
U = archive.DCM.U;
Y = archive.DCM.Y;
clear archive;
delete('model.mat');
save('prepared.mat', 'M', 'U', 'Y', '-v7');
clear M U Y;
loaded = load('prepared.mat', 'M', 'U', 'Y');
M = loaded.M;
M.nograph = true;
[posterior, covariance, noise_precision, free_energy] = spm_nlsi_GN(M, loaded.U, loaded.Y);
posterior_covariance = full(covariance);
[spm_version, spm_revision] = spm('Ver');
engine_version = version();
save('inversion.mat', 'posterior', 'posterior_covariance', 'noise_precision', ...
    'free_energy', 'spm_version', 'spm_revision', 'engine_version', 'solver_path', '-v7');
"""


def _dense(value):
    return value.toarray() if issparse(value) else np.asarray(value, dtype=float)


def _connections(value):
    # simplify_cells squeezes a dense single-region matrix to a scalar.
    matrix = _dense(value)
    return matrix.reshape(1, 1) if matrix.ndim == 0 else matrix


def _valid_covariance(matrix):
    # Covariances may be singular when a parameter is fixed by the prior.
    scale = float(np.max(np.abs(matrix), initial=0)) or 1.0
    normalized = matrix / scale
    return (
        np.all(np.diag(matrix) >= 0)
        and np.allclose(normalized, normalized.T, rtol=1e-10, atol=1e-12)
        and np.linalg.eigvalsh(normalized).min(initial=0) >= -1e-10
    )


def _prepared_model(model):
    if not isinstance(model, dict) or not isinstance(model.get("M"), dict):
        raise ValueError("Supply an SPM DCM with a prepared observation series, model and priors.")
    settings = model["M"]
    if any(k in settings for k in ("P", "G", "FS", "h")) or (
        settings.get("IS"), settings.get("f"), settings.get("g")
    ) != ("spm_int", "spm_fx_fnirs", "spm_gx_state_fnirs"):
        raise ValueError("Prepared DCM requires the SPM bilinear fNIRS model with initialization at the prior.")
    try:
        stimuli, observations = model["U"], model["Y"]
        series, regressors, inputs = map(_dense, (observations["y"], observations["X0"], stimuli["u"]))
        log_precision_prior, precision_covariance = map(_dense, (settings["hE"], settings["hC"]))
        parameter_covariance = _dense(settings["pC"])
        priors = [_dense(value) for value in settings["pE"].values()]
        parameter_count = sum(value.size for value in priors)
        connections = _connections(settings["pE"]["A"])
        if connections.shape == (1, 1):
            # A single observation or input column is squeezed by simplify_cells.
            if series.ndim == 1:
                series = series[:, None]
            if inputs.ndim == 1:
                inputs = inputs[:, None]
            if precision_covariance.ndim == 0:
                precision_covariance = precision_covariance.reshape(1, 1)
            if parameter_covariance.ndim == 0:
                parameter_covariance = parameter_covariance.reshape(1, 1)
        components = observations["Q"]
        # A single cell may be unwrapped to a dense or sparse matrix.
        q = [components] if log_precision_prior.size == 1 else np.atleast_1d(components)
        precision_values = [component.data if issparse(component) else _dense(component) for component in q]
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Prepared SPM DCM is missing its observations, precision components or priors.") from exc
    if (
        series.ndim != 2 or not series.size or series.shape[0] != settings.get("ns")
        or regressors.ndim not in (1, 2) or regressors.shape[0] != len(series)
        or inputs.ndim != 2 or len(inputs) < len(series)
        or not len(q) or len(q) != log_precision_prior.size or precision_covariance.shape != (len(q), len(q))
        or parameter_covariance.shape != (parameter_count, parameter_count)
        or connections.ndim != 2 or connections.shape[0] != connections.shape[1]
        or not all(np.isfinite(x).all() for x in (
            series, regressors, inputs, log_precision_prior, precision_covariance, parameter_covariance,
            *priors, *precision_values,
        ))
        or not _valid_covariance(parameter_covariance) or not _valid_covariance(precision_covariance)
    ):
        raise ValueError("Prepared SPM observations, inputs and prior dimensions must agree.")
    return connections.shape


def invert_prepared_spm_dcm(parameters):
    """Re-estimate a prepared DCM with SPM's published historical Fisher solver."""
    if parameters.get("method") != "spm_prepared_fisher":
        raise ValueError("Select method='spm_prepared_fisher' for a prepared SPM fNIRS DCM.")
    base = Path(parameters.get("_project_dir") or Path.cwd())
    root = trusted_spm_root(parameters.get("spm_path"), base)
    solver = Path(os.environ.get("FNIRS_SPM_DCM_SOLVER") or (root / "spm_nlsi_GN.m")).expanduser()
    if not solver.is_file():
        raise ValueError("Configure FNIRS_SPM_DCM_SOLVER to the official SPM spm_nlsi_GN.m revision 6481 or 6569.")
    solver_source = solver.read_bytes()
    solver_digest = sha256(solver_source).hexdigest()
    solver_revision = HISTORICAL_SOLVERS.get(solver_digest)
    if solver_revision is None:
        raise ValueError("Prepared DCM requires the published SPM spm_nlsi_GN.m revision 6481 or 6569.")
    fingerprints = {}
    with TemporaryDirectory(prefix="fnirs-prepared-dcm-") as tmp:
        directory = Path(tmp)
        model_path = directory / "model.mat"
        _stage_mat(base, parameters.get("dcm_model_path"), "dcm_model_path", model_path, fingerprints)
        model = loadmat(model_path, variable_names=["DCM"], simplify_cells=True).get("DCM")
        shape = _prepared_model(model)
        staged_solver = directory / "spm_nlsi_GN.m"
        staged_solver.write_bytes(solver_source)
        transcript = run_spm_script(directory, _PREPARED_SCRIPT, {"FNIRS_SPM_SOURCE": str(root)}, seconds=3600)
        result = read_spm_dcm_result(directory / "inversion.mat", shape)
        executed = result.pop("executed_solver_path", "")
        if not executed or Path(executed).resolve() != staged_solver.resolve():
            raise ValueError("SPM did not attest the staged historical DCM solver.")
        if sha256(staged_solver.read_bytes()).hexdigest() != solver_digest:
            raise ValueError("The staged SPM solver changed during DCM execution.")
        steps = re.findall(r"^EM:\([+-]\):\s*(\d+).*?\bconvergence\b", transcript, re.MULTILINE)
        if not steps:
            raise ValueError("The historical SPM DCM solver did not report convergence.")
    support = ("spm_int.m", "spm_bireduce.m", "spm_diff.m", "spm_dx.m", "toolbox/dcm_fnirs/spm_fx_fnirs.m",
               "toolbox/dcm_fnirs/spm_gx_state_fnirs.m", "toolbox/dcm_fnirs/spm_gx_fnirs.m")
    return {"dcm_results": {
        **result, "method": "spm_prepared_fisher", "initialization": "prior", "solver_revision": solver_revision,
        "solver_sha256": solver_digest, "source_sha256": fingerprints,
        "solver_source_file": solver.name, "convergence_iteration": int(steps[-1]),
        "solver_path_attested": True, "solver_log_sha256": sha256(transcript.encode()).hexdigest(),
        "spm_sources_sha256": {name: sha256((root / name).read_bytes()).hexdigest() for name in support},
        "reference_script_sha256": sha256(_PREPARED_SCRIPT.encode()).hexdigest(),
    }}


def _stage_mat(base, value, label, path, fingerprints):
    if not isinstance(value, str) or not value or Path(value).suffix.lower() != ".mat":
        raise ValueError(f"Provide {label} as an explicit SPM MAT file.")
    contents = (base / Path(value).expanduser()).read_bytes()
    path.write_bytes(contents)
    fingerprints[label] = sha256(contents).hexdigest()


def read_spm_dcm_result(path, connection_shape):
    estimate = loadmat(path, simplify_cells=True)
    posterior = estimate.get("posterior")
    if not isinstance(posterior, dict) or not {"A", "B", "C"}.issubset(posterior):
        raise ValueError("SPM returned an incomplete DCM posterior.")
    posterior = {
        name: value.toarray().squeeze() if issparse(value) else np.asarray(value, dtype=float)
        for name, value in posterior.items()
    }
    if connection_shape == (1, 1):
        posterior["A"] = _connections(posterior["A"])
    covariance = np.asarray(estimate.get("posterior_covariance"), dtype=float)
    energy = float(estimate.get("free_energy", np.nan))
    parameter_count = sum(value.size for value in posterior.values())
    if (
        posterior["A"].shape != connection_shape
        or not all(np.isfinite(value).all() for value in posterior.values())
        or covariance.shape != (parameter_count, parameter_count)
        or not np.isfinite(covariance).all() or not np.isfinite(energy)
        or not _valid_covariance(covariance)
    ):
        raise ValueError("SPM returned an invalid DCM posterior, covariance or free energy.")
    result = {
        "posterior": posterior, "connection_matrix": posterior["A"], "posterior_covariance": covariance,
        "free_energy": energy, "spm_version": estimate["spm_version"], "spm_revision": estimate["spm_revision"],
        "engine_version": estimate["engine_version"],
    }
    if "noise_precision" in estimate:
        precision = _dense(estimate["noise_precision"]).ravel()
        if not precision.size or not np.isfinite(precision).all():
            raise ValueError("SPM returned an invalid posterior log-noise precision.")
        result["log_noise_precision"] = precision
    if "solver_path" in estimate:
        result["executed_solver_path"] = estimate["solver_path"]
    return result


def ordered_dot_priors(regions, priors):
    """Join by SPM region name, preserving the model's A/B/C order."""
    entries = [regions] if isinstance(regions, dict) else regions
    if not isinstance(entries, (list, tuple)) or not entries or not isinstance(priors, dict):
        raise ValueError("Supply named DOT priors for all DCM regions.")
    names = [region.get("name") for region in entries if isinstance(region, dict)]
    if not all(isinstance(label, str) and label.strip() for label in [*names, *priors]):
        raise ValueError("DOT prior labels must be nonempty region names.")
    names = [label.strip() for label in names]
    normalized = {label.strip(): point for label, point in priors.items()}
    if len(normalized) != len(priors):
        raise ValueError("DOT prior labels must be distinct.")
    priors = normalized
    if (len(names) != len(entries) or len(set(names)) != len(names)
            or set(names) != set(priors)):
        raise ValueError("DOT prior labels must exactly match distinct DCM region names.")
    points = np.asarray([priors[name] for name in names], dtype=float)
    if (points.shape != (len(names), 3) or not np.isfinite(points).all()
            or len(np.unique(points, axis=0)) != len(names)):
        raise ValueError("Expected distinct finite MNI xyz coordinates in mm.")
    return points


def invert_spm_dcm(parameters):
    if parameters.get("method") != "spm_deterministic":
        raise ValueError("Select method='spm_deterministic' for a prepared deterministic SPM fNIRS model.")
    base = Path(parameters.get("_project_dir") or Path.cwd())
    root = trusted_spm_root(parameters.get("spm_path"), base)
    if not all((root / name).is_file() for name in _SOURCES):
        raise ValueError("The SPM installation is missing the fNIRS DCM estimator or its core equations.")
    source_hashes = {name: sha256((root / name).read_bytes()).hexdigest() for name in _SOURCES}
    compatibility = os.environ.get("FNIRS_SPM_OCTAVE_COMPAT")
    if compatibility:
        helper = Path(compatibility) / "fcnchk.m"
        if helper.is_file():
            source_hashes["octave/fcnchk.m"] = sha256(helper.read_bytes()).hexdigest()
    runs = parameters.get("nirs_paths")
    if not isinstance(runs, dict) or not runs:
        raise ValueError("Provide nirs_paths as a mapping from original model run names to local SPM MAT files.")
    fingerprints = {}
    with TemporaryDirectory(prefix="fnirs-spm-dcm-") as tmp:
        directory = Path(tmp)
        for label, value, filename in (
            ("dcm_model_path", parameters.get("dcm_model_path"), "model.mat"),
            ("position_path", parameters.get("position_path"), "probe.mat"),
            ("green_function_path", parameters.get("green_function_path"), "greens.mat"),
        ):
            _stage_mat(base, value, label, directory / filename, fingerprints)
        model = loadmat(directory / "model.mat", variable_names=["DCM"], simplify_cells=True).get("DCM")
        if not isinstance(model, dict):
            raise ValueError("dcm_model_path must contain a single DCM structure.")
        try:
            options, design = model["options"], model["U"]
            endogenous = _connections(model["a"])
            recorded = model["Y"]["P"]
            ordered_names = np.atleast_1d(recorded["fname"]["nirs"]).tolist()
            driving_inputs, driving_connections = (
                value.toarray() if issparse(value) else np.asarray(value, dtype=float)
                for value in (design["u"], model["c"])
            )
        except (KeyError, TypeError) as exc:
            raise ValueError("The supplied SPM DCM has an incomplete model specification.") from exc
        if (
            len(set(ordered_names)) != len(ordered_names) or set(ordered_names) != runs.keys()
            or not isinstance(options, dict) or bool(options.get("stochastic")) or bool(options.get("nonlinear"))
            or endogenous.ndim != 2 or not endogenous.size or endogenous.shape[0] != endogenous.shape[1]
            or not np.isfinite(endogenous).all()
            or not np.any(driving_inputs) or not np.any(driving_connections)
            or not np.isfinite(driving_inputs).all() or not np.isfinite(driving_connections).all()
        ):
            raise ValueError("DCM requires the named model runs and a finite deterministic bilinear driven design.")
        if "spatial_priors" in parameters:
            xyz = ordered_dot_priors(model.get("xY"), parameters["spatial_priors"])
            if np.shape(endogenous) != (len(xyz), len(xyz)):
                raise ValueError("DOT priors must match the endogenous network size.")
            savemat(directory / "dot_priors.mat", {"xyz": xyz})
            fingerprints["ordered_dot_xyz_mm"] = sha256(xyz.astype("<f8").tobytes()).hexdigest()
        run_files, run_hashes = [], []
        for i, name in enumerate(ordered_names, 1):
            path = directory / f"run_{i}.mat"
            _stage_mat(base, runs[name], f"run_{i}", path, fingerprints)
            run = loadmat(path, variable_names=["Y", "P"], simplify_cells=True)
            try:
                observed, metadata = np.asarray(run["Y"]["od"]), run["P"]
                indices, wavelengths = np.atleast_1d(recorded["rois"]), np.atleast_1d(recorded["wav"])
                aligned = observed.ndim == 3 and observed.shape == (
                    metadata["ns"], metadata["nch"], len(wavelengths)
                )
                aligned = (
                    aligned and wavelengths.ndim == 1 and wavelengths.size > 0
                    and np.isfinite(wavelengths).all() and np.all(wavelengths > 0)
                    and len(np.unique(wavelengths)) == len(wavelengths)
                    and np.array_equal(metadata["wav"], wavelengths)
                    and np.isfinite(metadata["fs"]) and metadata["fs"] > 0
                    and np.isclose(metadata["fs"], recorded["fs"], rtol=1e-9, atol=0)
                    and indices.ndim == 1 and indices.size > 0 and indices.dtype.kind in "iuf"
                    and np.isfinite(indices).all() and np.all(indices == np.floor(indices))
                    and len(np.unique(indices)) == len(indices)
                    and np.all((indices >= 1) & (indices <= metadata["nch"]))
                    and np.isfinite(observed).all()
                )
            except (KeyError, TypeError, ValueError):
                aligned = False
            if not aligned:
                raise ValueError("An SPM run has incompatible optical data, channels, wavelengths or sampling rate.")
            run_files.append(path.name)
            run_hashes.append(fingerprints[f"run_{i}"])
        if len(set(run_hashes)) != len(run_files):
            raise ValueError("The same SPM recording cannot be used for multiple model runs.")
        savemat(directory / "paths.mat", {
            "recording_files": np.asarray(run_files, dtype=object)[:, None],
        })
        run_spm_script(directory, _SCRIPT, {"FNIRS_SPM_SOURCE": str(root)}, seconds=3600)
        result = read_spm_dcm_result(directory / "inversion.mat", np.shape(endogenous))

    return {"dcm_results": {
        **result, "method": "spm_deterministic", "source_sha256": fingerprints,
        "spm_sources_sha256": source_hashes, "reference_script_sha256": sha256(_SCRIPT.encode()).hexdigest(),
    }}
