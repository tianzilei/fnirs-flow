"""Check model/run agreement independently of the external SPM solver."""

import subprocess
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.execution import dot_imaging as dot
from fnirs_flow.execution import spm_batch as batch
from fnirs_flow.execution import spm_dcm as dcm
from tests.test_fluence_range_integrity import compute, model
from tests.test_scientific_scale_contracts import _call
from tests.test_spm_model_integrity import posterior, prepared


def test_no_solver_on_read_failure_and_no_output_on_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    monkeypatch.setenv("FNIRS_MATLAB", "test-engine")
    rule = tmp_path / "spm_nlsi_GN.m"
    monkeypatch.setenv("FNIRS_SPM_DCM_SOLVER", str(rule))
    rule.touch()
    (tmp_path / "spm.m").touch()
    (tmp_path / "toolbox/dcm_fnirs").mkdir(parents=True)
    with monkeypatch.context() as m:

        def denied(self):
            assert self == rule
            raise PermissionError

        m.setattr(Path, "read_bytes", denied)
        assert not batch.dcm_runtime_configured(prepared=True)

    def timeout(cmd, **options):
        assert options["timeout"] == 3
        raise subprocess.TimeoutExpired(cmd, 3)

    monkeypatch.setattr(batch.subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="3-second"):
        batch.run_spm_script(tmp_path, "% fixture", {}, seconds=3)


def test_missing_precision_and_out_of_range_sensitivity():
    m = prepared()
    del m["Y"]["Q"]
    with pytest.raises(ValueError, match="precision components"):
        dcm._prepared_model(m)
    raw = dict(source_fluence=[[1e240]], detector_fluence=[[1e240]], reciprocal_fluence=[[1.0, 1.0]])
    with pytest.raises(ValueError, match="numeric range"):
        dot.adjoint_sensitivity(_call("dot", raw, voxel_volume_mm3=1.0))


@pytest.mark.parametrize("issue", ["missing", "source", "detector", "number"])
def test_spm_probe_contract(tmp_path, issue):
    p = model(tmp_path)
    probe = dict(s=dict(label=1), d=dict(label=2, xyzH=[0.0, 0.0, 0.0]), ch_sd=[1, 1, 2])
    if issue == "missing":
        del probe["d"]["xyzH"]
    else:
        probe["ch_sd"][["number", "source", "detector"].index(issue)] = 99
    savemat(tmp_path / "p.mat", dict(R=probe))
    with pytest.raises(ValueError, match="compatible|unknown optode|channel"):
        compute(p)


@pytest.mark.parametrize("scale", [1.0, 1e-22, 1e215])
def test_inadmissible_posterior_at_every_scale(tmp_path, scale):
    post = posterior()
    post["posterior_covariance"] = scale * np.diag([1.0, -0.1, 1.0])
    savemat(tmp_path / "p.mat", post)
    with pytest.raises(ValueError, match="covariance"):
        dcm.read_spm_dcm_result(tmp_path / "p.mat", (1, 1))


@pytest.mark.parametrize(
    "issue", ["missing", "no_data", "bad_rate", "fractional", "duplicate", "wavelength", "matrix", "valid"]
)
def test_external_dcm_uses_only_matched_inputs(tmp_path, issue, monkeypatch):
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    for src in dcm._SOURCES:
        file = tmp_path / src
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    axes = dict(ns=5, nch=2, wav=[760.0, 850.0], fs=10.0)
    if issue == "bad_rate":
        axes["fs"] = -1.0
    if issue == "wavelength":
        axes["wav"] = [760.0, 760.0]
    rois = {"fractional": [1.0, 1.5], "duplicate": [1, 1]}.get(issue, [1, 2])
    m = dict(
        a=1.0,
        c=1.0,
        U=dict(u=[1, 0, 0, 0, 0]),
        options=dict(stochastic=0),
        Y=dict(P=dict(**axes, fname=dict(nirs="one"), rois=rois)),
    )
    if issue == "missing":
        del m["c"]
    if issue == "matrix":
        m["a"] = np.nan
    savemat(tmp_path / "model.mat", dict(DCM=m))
    for name in ("probe", "greens"):
        savemat(tmp_path / f"{name}.mat", {"data": name})
    savemat(tmp_path / "run.mat", dict(P=axes, Y=dict(od=np.ones((5, 2, 2))) if issue != "no_data" else dict(x=1)))
    opts = dict(
        method="spm_deterministic",
        _project_dir=tmp_path,
        dcm_model_path="model.mat",
        position_path="probe.mat",
        green_function_path="greens.mat",
        nirs_paths={"one": "run.mat"},
    )

    def engine(directory, *args, **kwargs):
        assert issue == "valid", "invalid DCM reached the solver"
        assert (directory / "run_1.mat").read_bytes() == (tmp_path / "run.mat").read_bytes()
        savemat(directory / "inversion.mat", posterior())

    monkeypatch.setattr(dcm, "run_spm_script", engine)
    if issue != "valid":
        with pytest.raises(ValueError, match="incomplete|incompatible|deterministic"):
            dcm.invert_spm_dcm(opts)
    else:
        result = dcm.invert_spm_dcm(opts)["dcm_results"]
        assert result["source_sha256"]["run_1"] == sha256((tmp_path / "run.mat").read_bytes()).hexdigest()
        np.testing.assert_equal(result["connection_matrix"], [[0.3]])
        assert result["free_energy"] == 4.0
