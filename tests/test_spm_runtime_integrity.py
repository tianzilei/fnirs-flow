from types import SimpleNamespace

import numpy as np
import pytest
from scipy import sparse

from fnirs_flow.execution import spm_batch as batch
from fnirs_flow.execution import spm_dcm as dcm
from tests.test_spm_model_integrity import prepared


@pytest.mark.parametrize("mode", ["scalar", "nonsqueezed", "sparse", "dense"])
def test_single_region_precision_component_does_not_change_with_mat_squeezing(mode):
    model = prepared()
    if mode != "scalar":
        model["M"].update(hC=np.eye(1), pC=np.eye(1))
        model["U"]["u"] = np.arange(4.0)[:, None]
        model["Y"]["y"] = np.arange(4.0)[:, None]
    if mode == "sparse":
        model["Y"]["Q"] = sparse.eye(4, format="csc")
    if mode == "dense":
        model["Y"]["Q"] = np.eye(4)
    assert dcm._prepared_model(model) == (1, 1)


@pytest.mark.parametrize("bad", ["prior", "component", "sparse", "negative", "asymmetric", "design", "precision"])
def test_prepared_dimensions_alone_cannot_validate_a_prior(bad):
    model = prepared()
    if bad == "prior":
        model["M"]["pE"]["B"] = np.nan
        model["M"]["pC"] = np.eye(2)
    if bad == "component":
        model["Y"]["Q"] = float("nan")
    if bad == "sparse":
        model["Y"]["Q"] = sparse.diags([1.0, 1.0, np.inf, 1.0], format="csc")
    if bad == "negative":
        model["M"]["pC"] = -1e-25
    if bad == "asymmetric":
        model["M"]["pE"]["B"] = 1.0
        model["M"]["pC"] = [[1.0, 0.1], [0.0, 1.0]]
    if bad == "design":
        model["Y"]["X0"] = 1.0
    if bad == "precision":
        model["M"]["hC"] = -1.0
    with pytest.raises(ValueError):
        dcm._prepared_model(model)


def test_spm_host_selection(tmp_path, monkeypatch):
    monkeypatch.delenv("FNIRS_SPM_ROOT", raising=False)
    with pytest.raises(ValueError, match="trusted"):
        batch.trusted_spm_root(None, tmp_path)
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    with pytest.raises(ValueError, match="match"):
        batch.trusted_spm_root("other", tmp_path)
    assert not batch.dcm_runtime_configured(prepared=False)
    (tmp_path / "spm.m").touch()
    (tmp_path / "toolbox/dcm_fnirs").mkdir(parents=True)
    monkeypatch.setenv("FNIRS_MATLAB", "matlab")
    monkeypatch.setattr(batch.shutil, "which", lambda command: command)
    assert batch.dcm_runtime_configured(prepared=False)


def test_runner_without_runtime_and_failure_status(tmp_path, monkeypatch):
    for key in ("FNIRS_MATLAB", "FNIRS_OCTAVE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(batch.shutil, "which", lambda name: None)

    def run():
        return batch.run_spm_script(tmp_path, "% audit", {}, seconds=2)

    with pytest.raises(RuntimeError, match="Install"):
        run()
    calls = []

    def failed(command, **kw):
        calls.append((command, kw))
        return SimpleNamespace(returncode=5, stderr="invalid model", stdout="unused")

    monkeypatch.setattr(batch, "subprocess", SimpleNamespace(run=failed, DEVNULL=-3))
    for key in ("MATLABPATH", "OCTAVE_PATH"):
        monkeypatch.setenv(key, "extra")
    for engine in ["matlab", "octave"]:
        monkeypatch.setattr(batch.shutil, "which", lambda name, engine=engine: engine if name == engine else None)
        with pytest.raises(RuntimeError, match="invalid model"):
            run()
        command, kw = calls[-1]
        assert command[0] == engine and kw["cwd"] == tmp_path and kw["timeout"] == 2
        assert not {"MATLABPATH", "OCTAVE_PATH"} & kw["env"].keys()
        assert (tmp_path / "run_reference.m").read_text() == "% audit"
