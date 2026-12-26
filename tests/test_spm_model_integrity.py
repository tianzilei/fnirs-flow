"""Small MAT fixtures for validation paths that must stop before reporting SPM estimates."""

from hashlib import sha256

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.execution import spm_dcm as spm


def prepared():
    return dict(
        M=dict(IS="spm_int", f="spm_fx_fnirs", g="spm_gx_state_fnirs", hE=0., hC=1.,
               pC=1., pE=dict(A=.5), ns=4),
        U=dict(u=np.arange(4.)), Y=dict(y=np.arange(4.), X0=np.ones(4), Q=1.),
    )


def posterior():
    return dict(posterior=dict(A=.3, B=.2, C=.1), posterior_covariance=np.eye(3), free_energy=4.,
                spm_version="fixture", spm_revision="test", engine_version="test")


def test_single_region_shapes_and_posterior_validation(tmp_path):
    assert spm._prepared_model(prepared()) == (1, 1)
    with pytest.raises(ValueError, match="prepared observation"):
        spm._prepared_model({})
    path = tmp_path / "estimated.mat"
    savemat(path, {"posterior": {"A": 1.}})
    with pytest.raises(ValueError, match="incomplete"):
        spm.read_spm_dcm_result(path, (1, 1))
    savemat(path, dict(posterior(), noise_precision=np.nan))
    with pytest.raises(ValueError, match="precision"):
        spm.read_spm_dcm_result(path, (1, 1))


@pytest.mark.parametrize("mode,reason", [
    ("wrong_path", "attest"), ("changed", "changed"), ("no_convergence", "convergence"),
])
def test_failed_solver_attestation_never_returns_estimates(tmp_path, monkeypatch, mode, reason):
    # Simulate only the external process boundary. No MATLAB code is executed.
    solver = tmp_path / "fixture.m"
    solver.write_text("% test fixture")
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    monkeypatch.setenv("FNIRS_SPM_DCM_SOLVER", str(solver))
    monkeypatch.setattr(spm, "HISTORICAL_SOLVERS", {sha256(solver.read_bytes()).hexdigest(): "fixture"})
    savemat(tmp_path / "model.mat", dict(DCM=prepared()))

    def run(directory, *args, **kwargs):
        staged = directory / "spm_nlsi_GN.m"
        if mode == "changed":
            staged.write_text("% modified")
        output = dict(posterior(), solver_path=str(solver if mode == "wrong_path" else staged))
        savemat(directory / "inversion.mat", output)
        return "EM:(+): 1 convergence" if mode != "no_convergence" else "EM:(+): 1 iteration limit"

    monkeypatch.setattr(spm, "run_spm_script", run)
    with pytest.raises(ValueError, match=reason):
        spm.invert_prepared_spm_dcm(
            dict(method="spm_prepared_fisher", _project_dir=tmp_path, dcm_model_path="model.mat"))


@pytest.mark.parametrize("regions,priors", [
    ([], {}), ([{"name": " "}], {"A": [1, 2, 3]}), ({"name": "A"}, {"A": [0, 0, 1], " A ": [0, 0, 2]}),
    ({"name": "A"}, {"A": [1, 2, np.inf]}), ({"name": "A"}, {"A": [1, 2]}),
    ([{"name": "A"}, {"name": "B"}], {"A": [1, 2, 3], "B": [1, 2, 3]}),
])
def test_region_identity_requires_distinct_finite_positions(regions, priors):
    with pytest.raises(ValueError):
        spm.ordered_dot_priors(regions, priors)


def test_dcm_model_run_alignment_before_external_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    monkeypatch.setenv("FNIRS_SPM_DCM_SOLVER", str(tmp_path / "absent.m"))
    monkeypatch.setattr(spm, "run_spm_script", lambda *a, **kw: pytest.fail("invalid data reached the solver"))
    for invert in (spm.invert_spm_dcm, spm.invert_prepared_spm_dcm):
        with pytest.raises(ValueError, match="method"):
            invert({})
    with pytest.raises(ValueError, match="SOLVER"):
        spm.invert_prepared_spm_dcm(dict(method="spm_prepared_fisher"))
    options = dict(method="spm_deterministic", _project_dir=tmp_path)
    with pytest.raises(ValueError, match="missing"):
        spm.invert_spm_dcm(options)
    for name in spm._SOURCES:
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    monkeypatch.delenv("FNIRS_SPM_OCTAVE_COMPAT", raising=False)
    with pytest.raises(ValueError, match="nirs_paths"):
        spm.invert_spm_dcm(options)
    monkeypatch.setenv("FNIRS_SPM_OCTAVE_COMPAT", str(tmp_path))
    options["nirs_paths"] = {"one": "data.mat", "two": "data.mat"}
    with pytest.raises(ValueError, match="explicit"):
        spm.invert_spm_dcm(options)
    options.update(dcm_model_path="model.mat", position_path="probe.mat", green_function_path="greens.mat")
    for name in ("model", "probe", "greens"):
        savemat(tmp_path / f"{name}.mat", dict(header="test"))
    with pytest.raises(ValueError, match="structure"):
        spm.invert_spm_dcm(options)
    axes = dict(wav=[760., 850.], ns=5, nch=2, fs=10.)
    model = dict(a=np.eye(2), c=[1., 0.], U=dict(u=[1, 0, 0, 0, 0]), options=dict(stochastic=1),
                 Y=dict(P=dict(**axes, fname=dict(nirs=np.array(["one", "two"], dtype=object)), rois=[1, 2])),
                 xY=dict(name="A"))
    savemat(tmp_path / "model.mat", dict(DCM=model))
    with pytest.raises(ValueError, match="deterministic bilinear"):
        spm.invert_spm_dcm(options)
    model["options"]["stochastic"] = 0
    savemat(tmp_path / "model.mat", dict(DCM=model))
    with pytest.raises(ValueError, match="network size"):
        spm.invert_spm_dcm(dict(options, spatial_priors={"A": [1., 2., 3.]}))
    for rate, error in [(5., "incompatible"), (10., "same SPM recording")]:
        savemat(tmp_path / "data.mat", dict(Y=dict(od=np.ones((5, 2, 2))), P=dict(axes, fs=rate)))
        with pytest.raises(ValueError, match=error):
            spm.invert_spm_dcm(options)
