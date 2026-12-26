"""Validate acquisition and composite projection against NIRS-SPM release samples."""

import csv
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowGraph
from fnirs_flow.infrastructure.matlab import loadmat
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.data_paths import DATA_ROOT
from tests.reference_probe import CompiledProbe
from tests.test_atom_agi_learning import Backend

_REFERENCES = DATA_ROOT / "References/NIRS_SPM_v4_r1/NIRS_SPM_v4_r1"


def _techen_reference(executor):
    path = _REFERENCES / "Sample_data/NIRS_data_file/Techen_CW6_SampleData.nirs"
    if not path.is_file():
        pytest.skip("Official TechEn sample is distributed with NIRS-SPM.")
    raw = executor.execute("techen_reader", OperationContext(Backend(), None, {"filepath": str(path)}))
    assert hashlib.sha256(path.read_bytes()).hexdigest() == (
        "a4c00ef9d69e1bd4a03af57b9a03acc12da8cad60661a1267ad0bc68d25fae2e"
    )
    source = loadmat(path, simplify_cells=True)
    reference = {
        f"S{a}_D{b} {source['SD']['Lambda'][w - 1]}": source["d"][:, column]
        for column, (a, b, _, w) in enumerate(source["ml"])
    }
    assert raw.info["sfreq"] == pytest.approx(25.0) and len(raw.annotations) == 0
    assert len(raw.ch_names) == 24 and raw.get_channel_types(unique=True) == ["fnirs_cw_amplitude"]
    np.testing.assert_array_equal(raw.get_data(), np.vstack([reference[name] for name in raw.ch_names]))
    assert raw.get_data(picks=["S1_D17 690"])[0, 0] == 998478.0717880713
    assert "Instrument gain vector" in raw.info["description"]
    assert np.isnan(raw.info["chs"][0]["loc"][:9]).all()


@pytest.mark.parametrize("operation", ["techen_reader"])
def test_vendor_backend_reference_extended(operation):
    _techen_reference(create_default_registry())


@pytest.mark.parametrize("operation", ["techen_reader"])
def test_vendor_backend_rejects_extended(operation, tmp_path):
    with pytest.raises(ValueError, match="requires a MATLAB .nirs"):
        create_default_registry().execute(
            operation, OperationContext(Backend(), None, {"filepath": str(tmp_path / "not_cw6.snirf")})
        )


def test_techen_rejects_invalid_native_acquisition(tmp_path):
    source = _REFERENCES / "Sample_data/NIRS_data_file/Techen_CW6_SampleData.nirs"
    if not source.is_file():
        pytest.skip("Official TechEn sample is distributed with NIRS-SPM.")
    original = loadmat(source, simplify_cells=True, variable_names=["d", "t", "SD", "s", "ml", "systemInfo"])
    original = {key: value for key, value in original.items() if not key.startswith("__")}
    registry = create_default_registry()
    target = tmp_path / "invalid.nirs"
    original["SD"]["MeasListAct"][0] = 0
    savemat(target, original)
    with pytest.raises(ValueError, match="active for every decoded"):
        registry.execute("techen_reader", OperationContext(Backend(), None, {"filepath": str(target)}))
    original["systemInfo"] = {"gain": 1}
    savemat(target, original)
    with pytest.raises(ValueError, match="acquisition metadata"):
        registry.execute("techen_reader", OperationContext(Backend(), None, {"filepath": str(target)}))


@pytest.mark.parametrize("template_id", ["techen_reader"])
def test_extended_vendor_template_execution(template_id, tmp_path, monkeypatch):
    _techen_reference(
        CompiledProbe(template_id, (create_method_atom_library(), create_default_registry()), tmp_path, monkeypatch)
    )


def _original_nfri():
    from fnirs_flow.acquisition.geometry import REFERENCES

    directory = _REFERENCES / "Sample_data/Registration"
    if not (directory / "channel_nfri_mni_estimation_sample.mat").is_file():
        pytest.skip("NIRS-SPM original MATLAB registration output is distributed separately.")
    with (directory / "nfri_mni_estimation_origin.csv").open() as stream:
        rows = list(csv.reader(stream))[1:]
    refs = {
        REFERENCES[i]: {"xyz_mm": list(map(float, row[1:4]))}
        for i, row in enumerate(rows)
        if len(row) == 4 and all(row[1:])
    }
    with (directory / "nfri_mni_estimation_others.csv").open() as stream:
        others = list(csv.reader(stream))
    channels = [
        {"channel_id": int(row[0][2:]), "xyz_mm": list(map(float, row[1:]))}
        for row in others
        if row[0].startswith("CH")
    ]
    compiled = loadmat(directory / "channel_nfri_mni_estimation_sample.mat", simplify_cells=True)
    return {"stage": "subject", "source_frame": "device", "unit": "mm", "references": refs, "channels": channels}, (
        compiled["preproc_info"]["ch_MNI_mm"][:3].T
    )


@pytest.mark.parametrize("template_id", ["atom_nirs_spm_spatial_registration_projection"])
def test_composite_template_execution(template_id, tmp_path):
    geometry, expected = _original_nfri()
    source = tmp_path / "geometry.json"
    source.write_text(json.dumps(geometry), encoding="utf-8")
    library = create_method_atom_library()
    atom = library.create_atom(
        template_id,
        atom_id="project",
        config_override={
            "readiness_status": "ready",
            "geometry_path": str(source),
            "reference_dir": str(_REFERENCES),
            "atlases": ["aal"],
            "radius_mm": 10.0,
            "max_registration_rms_mm": 10.0,
        },
    )
    graph = FlowGraph(flow_id="nfri-reference", flow_atoms=[atom])
    compiled = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)
    output = tmp_path / "out"
    run = RunExecutionResult(run_id="fixture", status="running")
    ExecutionService()._execute_dag(
        RunContext(run_id="fixture", data_path=str(source)), compiled.execution_dag.model_dump(), output, run
    )
    (receipt,) = run.atom_results
    assert receipt.status == "completed", receipt.error
    assert receipt.provenance["backend_id"] == "core"
    for artifact in receipt.artifacts:
        payload = (output / artifact["relative_path"]).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == artifact["checksum"]
        if artifact["relative_path"].endswith("nirs_spm_spatial_registration_projection.json"):
            summary = json.loads(payload)
    assert summary["projected_mni_channels"]["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    points = summary["projected_mni_channels"]["channels"]
    np.testing.assert_array_equal([row["cortex_mni_mm"] for row in points], expected)
    assert len(summary["labels"]["channels"]) == len(points)
    first_labels = summary["labels"]["channels"][0]["atlases"]["aal"]
    assert {row["label"]: row["point_count"] for row in first_labels} == {"Precentral_R": 15, "Frontal_Mid_R": 230}
    assert sum(row["fraction"] for row in first_labels) == pytest.approx(1)


def test_composite_rejects_head_only_request():
    registry = create_default_registry()
    with pytest.raises(ValueError, match="CORTICAL_PROJECTION_REQUIRED"):
        registry.execute(
            "nirs_spm_spatial_registration_projection", OperationContext(None, None, {"project_to_cortex": False})
        )


def _spm_optical_reference(executor):
    directory = os.environ.get("FNIRS_SPM_DCM_REFERENCE_DIR")
    if not directory:
        pytest.skip("Set FNIRS_SPM_DCM_REFERENCE_DIR to the unpacked official SPM fnirs_data folder.")
    root = Path(directory)
    inputs = {
        "dcm_model_path": root / "DCM_fully_connected.mat",
        "position_path": root / "ME/POS.mat",
        "green_function_path": root / "greens/est_G.mat",
    }
    expected = loadmat(inputs["dcm_model_path"], simplify_cells=True)["DCM"]["M"]["A"]
    result = executor.execute(
        "sensitivity_analysis",
        OperationContext(Backend(), None, {"method": "spm_precomputed_mmc", **{k: str(v) for k, v in inputs.items()}}),
    )["sensitivity_map"]
    expected_hashes = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in inputs.items()}
    assert result["source_sha256"] == expected_hashes
    np.testing.assert_array_equal(result["channel_indices"], [1, 2, 3, 4, 9, 10, 11, 12])
    np.testing.assert_array_equal(result["wavelengths_nm"], [760, 850])
    for actual, reference in zip(result["regions"], expected, strict=True):
        np.testing.assert_array_equal(actual["node_indices"], reference["node_h"])
        np.testing.assert_array_equal(actual["distance_mm"], reference["dist_h"])
        expected_values = np.stack([reference["S1"], reference["S2"]], axis=-1)
        np.testing.assert_array_equal(actual["sensitivity_values"], expected_values)


@pytest.mark.parametrize("operation", ["sensitivity_analysis"])
def test_resolved_runtime_reference(operation):
    assert create_default_registry().get(operation).handler_factory_for("mne_nirs")
    _spm_optical_reference(create_default_registry())


@pytest.mark.parametrize("operation", ["sensitivity_analysis"])
def test_resolved_runtime_rejects(operation):
    with pytest.raises(ValueError, match="upstream Monte Carlo simulation"):
        create_default_registry().execute(
            operation, OperationContext(Backend(), None, {"method": "spm_precomputed_mmc", "mc_iterations": 10000})
        )


@pytest.mark.parametrize("template_id", ["atom_sensitivity_analysis"])
def test_resolved_template_execution(template_id, tmp_path, monkeypatch):
    library = create_method_atom_library()
    template = library.get(template_id)
    assert [(port.name, port.direction, port.port_schema) for port in template.ports] == [
        ("spatial_priors", "in", "SpatialPriors"),
        ("sensitivity_map", "out", "SensitivityMap"),
    ]
    _spm_optical_reference(
        CompiledProbe(template_id, (library, create_default_registry()), tmp_path, monkeypatch)
    )


@pytest.mark.parametrize(("radius", "detector_x", "error"), [
    (0.0, 0.0, "positive distributed source radius"),
    (1.0, 1.0, "unique nearest mesh node"),
    (1.0, 0.0, None),
])
def test_spm_sensitivity_rejects_unverified_geometry(tmp_path, radius, detector_x, error):
    files = {
        "dcm_model_path": {"DCM": {
            "Y": {"P": {"wav": 760., "rois": 1.}}, "options": {"rs": radius}, "xY": {"name": "M1", "xyz": [0, 0, 0]},
        }},
        "position_path": {"R": {"s": {"label": 1}, "d": {"label": 1, "xyzH": [detector_x, 0, 0]}, "ch_sd": [1, 1, 1]}},
        "green_function_path": {"G": {"s": [2., 4.], "d": [3., 5.], "xyz": [[0, 2], [0, 0], [0, 0]]}},
    }
    p = {"method": "spm_precomputed_mmc"}
    for key, data in files.items():
        path = tmp_path / f"{key}.mat"
        savemat(path, data)
        p[key] = str(path)
    registry = create_default_registry()
    context = OperationContext(Backend(), None, p)
    if error:
        with pytest.raises(ValueError, match=error):
            registry.execute("sensitivity_analysis", context)
    else:
        (region,) = registry.execute("sensitivity_analysis", context)["sensitivity_map"]["regions"]
        np.testing.assert_array_equal(region["sensitivity_values"], [[[3.0], [10.0]]])
