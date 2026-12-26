"""Numerical and template evidence for native SPM inference."""

from __future__ import annotations

import json
import os
import shutil
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from scipy.io import savemat, whosmat
from scipy.sparse import csc_matrix, issparse

from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.infrastructure.matlab import loadmat
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.data_paths import DATA_ROOT
from tests.reference_probe import CompiledProbe
from tests.test_atom_agi_learning import Backend

_TEMPLATE = "atom_group_glm_nirs_spm"
_DCM_ARCHIVE_SHA256 = "01234b2f977776f31f39ccb4a677b32bc768dd39630b6d9abad7d1bb1d208bff"


def _require_engine():
    if not os.environ.get("FNIRS_SPM_ROOT") or not (
        os.environ.get("FNIRS_MATLAB") or os.environ.get("FNIRS_OCTAVE") or shutil.which("octave-cli")
    ):
        pytest.skip("Run the original SPM code using a configured MATLAB or GNU Octave executable.")


def _native_group_case(directory):
    directory.mkdir(exist_ok=True)
    view = "dorsal"
    source = DATA_ROOT / "References/NIRS_SPM_v4_r1/NIRS_SPM_v4_r1"
    if not (source / "nirs_spm_group.m").is_file():
        pytest.skip("The NIRS-SPM v4 r1 toolbox is distributed separately.")
    group, subjects = [[1, 4, 2, 5], [2, 1, 6, 4], [3, 2, 3, 8], [5, 7, 1, 4]], []
    for index, values in enumerate(group):
        beta = directory / f"sub_{index}_interp_beta_{view}HbO.mat"
        covariance = directory / f"sub_{index}_interp_cov_{view}HbO.mat"
        pixel_mask = [15, 16, 377, 378]
        uncertainty = np.array([1.0, 1.1, 1.2, 1.3]) * [0.7, 0.9, 1.1, 1.4][index]
        if index == 0:
            pixel_mask += [780]
            values = [*values, 9]
            uncertainty = np.r_[uncertainty, 1.3]
        nuisance = np.full(len(pixel_mask), index + 2.0)
        savemat(beta, {"interp_beta": [values - nuisance / 2, nuisance], "index_mask": pixel_mask})
        savemat(covariance, {
            "interp_var": uncertainty, "xCor": np.eye(2), "df": [1, [15, 18, 24, 30][index]],
            "index_mask": pixel_mask,
        })
        subjects.append({"subject_id": f"sub-{index}", "beta_path": str(beta), "covariance_path": str(covariance)})
    return {
        "method": "nirs_spm_v4r1", "view": view, "chromophore": "HbO", "contrast": [1, 0.5],
        "subjects": subjects, "nirs_spm_path": str(source),
        "spm_path": os.environ.get("FNIRS_SPM_ROOT", str(DATA_ROOT / "References/spm")),
    }


def _assert_group(result, statistic):
    assert result["statistic"] == statistic and result["image_shape"] == [362, 434]
    np.testing.assert_array_equal(result["pixel_indices_one_based"], [15, 16, 377, 378])
    # Independent R calculation using the complete-case group contrast and subject variances.
    if statistic == "T":
        values = [2.684391054780878, 2.413882800522068, 2.408848697688296, 4.583030383223561]
        assertions = [0.039286398146700124, 0.055692647176118049, 0.056060076085218492, 0.004590967323076536]
        assert result["degrees_of_freedom"][1] == pytest.approx(5.542306947365841)
    else:
        values = [10.371428571428572, 7, 7.714285714285714, 30.767441860465116]
        assertions = [0.04856685655980104, 0.07727428998754556, 0.06913686926442875, 0.01155357501140356]
        np.testing.assert_allclose(result["degrees_of_freedom"], [1, 3], atol=1e-12)
    np.testing.assert_allclose(result["values"], values, rtol=1e-12)
    np.testing.assert_allclose(result["p_value"], assertions, rtol=1e-12)
    assert result["lkc"][0] == 1 and result["lkc"][2] > 0
    assert len(result["nirs_spm_source_sha256"]) == 3
    assert all(len(pair["beta_path"]) == 64 for pair in result["subject_file_sha256"])


@pytest.mark.parametrize("operation", ["group_glm_nirs_spm"])
def test_spm_inference_runtime_reference(operation, tmp_path, monkeypatch):
    _require_engine()
    options = _native_group_case(tmp_path)
    registry = create_default_registry()
    target = os.environ.get("FNIRS_NIRS_SPM_GROUP_EVIDENCE")
    native_material = {}
    if target:
        from fnirs_flow.execution import nirs_spm_group

        run_script = nirs_spm_group.run_spm_script

        def capture_reference(directory, script, variables, *, seconds):
            log = run_script(directory, script, variables, seconds=seconds)
            for artifact in directory.glob("ginterp_[TF]_*.mat"):
                native_material[artifact.name] = artifact.read_bytes()
            return log

        monkeypatch.setattr(nirs_spm_group, "run_spm_script", capture_reference)
    evidence = {}
    for statistic in ("T", "F"):
        output = registry.execute(operation, OperationContext(Backend(), None, {**options, "statistic": statistic}))
        _assert_group(output["group_results"], statistic)
        evidence[statistic] = output["group_results"]
    if target:
        from fnirs_flow.execution.artifact_writer import _scientific_json_value

        for name, content in native_material.items():
            (Path(target).parent / name).write_bytes(content)
        Path(target).write_text(json.dumps(_scientific_json_value(evidence), indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("operation", ["group_glm_nirs_spm"])
def test_spm_inference_runtime_rejects(operation, tmp_path):
    options = _native_group_case(tmp_path)
    options["subjects"][1]["subject_id"] = options["subjects"][0]["subject_id"]
    with pytest.raises(ValueError, match="distinct subject identifiers"):
        create_default_registry().execute(operation, OperationContext(Backend(), None, options))


@pytest.mark.parametrize("template_id", [_TEMPLATE])
def test_spm_inference_template_execution(template_id, tmp_path, monkeypatch):
    _require_engine()
    catalogue = create_method_atom_library(), create_default_registry()
    runner = CompiledProbe(template_id, catalogue, tmp_path, monkeypatch)
    output = runner.execute(
        "group_glm_nirs_spm", OperationContext(Backend(), None, _native_group_case(tmp_path / "group"))
    )
    _assert_group(output["group_results"], "T")


@pytest.mark.parametrize("covariance_size", [16, 15])
def test_spm_dcm_decodes_sparse_octave_posterior(tmp_path, covariance_size):
    from fnirs_flow.execution.spm_dcm import read_spm_dcm_result

    output = tmp_path / "native_dcm.mat"
    savemat(output, {
        "posterior": {
            "A": np.eye(2), "B": np.ones((2, 2, 2)), "C": [0.4, -0.2],
            "transit": csc_matrix([[0.1], [0.3]]),
        },
        "posterior_covariance": np.eye(covariance_size), "free_energy": 42.,
        "spm_version": "SPM26", "spm_revision": "00.00", "engine_version": "10.3.0",
    })
    if covariance_size == 16:
        replay = read_spm_dcm_result(output, (2, 2))
        np.testing.assert_array_equal(replay["posterior"]["transit"], [0.1, 0.3])
        assert replay["free_energy"] == 42
    else:
        with pytest.raises(ValueError, match="posterior, covariance or free energy"):
            read_spm_dcm_result(output, (2, 2))


@pytest.fixture(scope="module")
def archived_prepared_dcm(tmp_path_factory):
    _require_engine()
    if os.environ.get("FNIRS_SPM_DCM_REPLAY") != "1":
        pytest.skip("Enable the cold-start SPM benchmark with FNIRS_SPM_DCM_REPLAY=1.")
    reference = DATA_ROOT / "References/validation/spm_fnirs_2016/DCM_fully_connected.mat"
    if not reference.is_file():
        pytest.skip("Download the original SPM fNIRS example archive.")
    assert sha256(reference.read_bytes()).hexdigest() == _DCM_ARCHIVE_SHA256
    archive = loadmat(reference, variable_names=["DCM"], simplify_cells=True)["DCM"]
    artifact = os.environ.get("FNIRS_SPM_DCM_EVIDENCE")
    directory = tmp_path_factory.mktemp("prepared-dcm")
    with pytest.MonkeyPatch.context() as patch:
        from fnirs_flow.execution import spm_dcm

        execute = spm_dcm.run_spm_script

        def capture_native(directory, script, variables, *, seconds):
            log = execute(directory, script, variables, seconds=seconds)
            assert not (directory / "model.mat").exists()
            assert {name for name, _, _ in whosmat(directory / "prepared.mat")} == {"M", "U", "Y"}
            native = loadmat(directory / "inversion.mat", variable_names=["solver_path"], simplify_cells=True)
            assert Path(native["solver_path"]).resolve() == (directory / "spm_nlsi_GN.m").resolve()
            assert "convergence" in log
            if artifact:
                path = Path(artifact)
                path.with_suffix(".mat").write_bytes((directory / "inversion.mat").read_bytes())
                path.with_suffix(".log").write_text(log)
            return log

        patch.setattr(spm_dcm, "run_spm_script", capture_native)
        catalogue = create_method_atom_library(), create_default_registry()
        probe = CompiledProbe("atom_dcm_fnirs", catalogue, directory, patch)
        result = probe.execute("dcm_fnirs", OperationContext(Backend(), None, {
            "method": "spm_prepared_fisher", "dcm_model_path": str(reference),
        }))["dcm_results"]
    if artifact:
        from fnirs_flow.execution.artifact_writer import _scientific_json_value

        Path(artifact).write_text(json.dumps(_scientific_json_value({
            **result, "archived_free_energy": archive["F"], "archived_connection_matrix": archive["Ep"]["A"],
        }), indent=2) + "\n")
    return result, archive


@pytest.mark.parametrize("operation", ["dcm_fnirs"])
def test_prepared_dcm_runtime_reference(operation, archived_prepared_dcm):
    result, archive = archived_prepared_dcm
    # The upstream optimizer stops after four predicted improvements below 0.1 nat.
    assert result["free_energy"] == pytest.approx(archive["F"], abs=1e-6, rel=0)
    assert result["posterior"].keys() == archive["Ep"].keys()
    for field, expected in archive["Ep"].items():
        expected = expected.toarray().squeeze() if issparse(expected) else expected
        np.testing.assert_allclose(result["posterior"][field], expected, atol=1e-6, rtol=0, err_msg=field)
    covariance = archive["Cp"].toarray() if issparse(archive["Cp"]) else archive["Cp"]
    np.testing.assert_allclose(result["posterior_covariance"], covariance, atol=1e-6, rtol=0)
    np.testing.assert_allclose(result["log_noise_precision"], -np.log(archive["Ce"]), atol=1e-6, rtol=0)
    assert result["initialization"] == "prior" and result["solver_revision"] in {6481, 6569}
    assert result["convergence_iteration"] > 1


@pytest.mark.parametrize("operation", ["dcm_fnirs"])
def test_prepared_dcm_runtime_rejects(operation):
    registry = create_default_registry()
    with pytest.raises(ValueError, match="spm_prepared_fisher"):
        registry.execute(operation, OperationContext(Backend(), None, {"method": "spm_deterministic"}))


def test_prepared_dcm_rejects_a_posterior_warm_start():
    from fnirs_flow.execution.spm_dcm import _prepared_model

    with pytest.raises(ValueError, match="initialization at the prior"):
        _prepared_model({"M": {"P": {"A": np.eye(2)}}})


def test_prepared_dcm_requires_the_pinned_historical_solver(tmp_path, monkeypatch):
    from fnirs_flow.execution.spm_dcm import invert_prepared_spm_dcm

    replacement = tmp_path / "spm_nlsi_GN.m"
    replacement.write_text("% Different solver revision")
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    monkeypatch.setenv("FNIRS_SPM_DCM_SOLVER", str(replacement))
    with pytest.raises(ValueError, match=r"published SPM spm_nlsi_GN\.m revision"):
        invert_prepared_spm_dcm({"method": "spm_prepared_fisher"})


@pytest.mark.parametrize("template_id", ["atom_dcm_fnirs"])
def test_prepared_dcm_template_execution(template_id, archived_prepared_dcm):
    result, _ = archived_prepared_dcm
    assert result["source_sha256"]["dcm_model_path"] == _DCM_ARCHIVE_SHA256
    assert result["solver_path_attested"]
    assert len(result["solver_log_sha256"]) == 64
    assert Path(result["solver_source_file"]).name == result["solver_source_file"]
    template = create_method_atom_library().get(template_id)
    assert [port.name for port in template.ports] == ["spatial_priors", "dcm_results"]
    assert not template.input_ports[0].required
