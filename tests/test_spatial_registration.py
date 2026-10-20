"""Coordinate conventions and source-output comparisons for NIRS-SPM ports."""

import json
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from scipy.io import loadmat

from fnirs_flow.acquisition import spatial
from fnirs_flow.acquisition.reference_data import resolve_nirsspm_reference_dir
from fnirs_flow.acquisition.spatial import (
    fit_horn,
    load_mni_coordinates,
    load_mri_normalization,
    register_mni,
    register_mri,
    transform_points,
    write_registration,
)


def test_horn_recovers_scale_rotation_translation_and_explicit_correspondence():
    points = np.array([[0, 0, 0], [30, 0, 0], [0, 40, 0], [2, 3, 50.0]])
    rotation = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1.0]])
    target = 1.2 * points @ rotation.T + [10, -20, 30]
    fit = fit_horn(points, target)
    np.testing.assert_allclose(fit["rotation"], rotation, atol=1e-14)
    np.testing.assert_allclose(transform_points(points, fit["matrix"]), target, atol=1e-12)
    assert fit["scale"] == pytest.approx(1.2)
    assert fit["rms_mm"] < 1e-12
    reordered = points[[2, 0, 3, 1]]
    preserved = fit_horn(reordered, target)
    searched = fit_horn(reordered, target, correspondence="nirsspm_permute")
    assert preserved["rms_mm"] > 1
    assert searched["rms_mm"] < 1e-12
    assert searched["source_row_for_target_1based"] == [2, 4, 1, 3]
    assert np.linalg.det(fit["rotation"]) == pytest.approx(1)


@pytest.mark.parametrize("points", [np.zeros((3, 3)), [[0, 0, 0], [1, 0, 0], [2, 0, 0]]])
def test_horn_rejects_degenerate_references(points):
    with pytest.raises(ValueError, match="HORN_REFERENCE_GEOMETRY"):
        fit_horn(points, points)


def test_affine_requires_declared_world_conventions_and_invertibility(tmp_path):
    path = tmp_path / "normalization.json"
    document = {"source_frame": "mri_world", "target_frame": "mni", "unit": "mm", "matrix": np.eye(4).tolist()}
    path.write_text(json.dumps(document))
    matrix, metadata = load_mri_normalization(path)
    np.testing.assert_array_equal(matrix, np.eye(4))
    assert metadata["nonlinear_warp_applied"] is False
    document["unit"] = "voxel"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="MRI_TRANSFORM_CONVENTION"):
        load_mri_normalization(path)
    invalid = np.eye(4)
    invalid[0, 0] = 0
    with pytest.raises(ValueError, match="SPATIAL_AFFINE"):
        transform_points([[0, 0, 0]], invalid)


def test_direct_mni_head_projection_optode_midpoints_and_cortical_bypass(monkeypatch):
    calls = []

    def project(points, root):
        calls.append(points.copy())
        return points + [0, 0, -10], {"surface": "synthetic"}

    monkeypatch.setattr(spatial, "_project", project)
    mapping = [{"channel_id": 42, "source_id": "T3", "detector_id": "R7"}]
    result = register_mni(
        mapping, input_stage="mni_head", template_id="fixture", optodes={"T3": [10, 20, 70], "R7": [40, 20, 70]}
    )
    row = result["channels"][0]
    assert row["channel_id"] == 42
    assert row["head_mni_mm"] == [25, 20, 70]
    assert row["cortex_mni_mm"] == [25, 20, 60]
    assert "distance_mm" not in row
    # Registered JSON may retain an original subject-space xyz_mm field.
    row["xyz_mm"] = [999, 999, 999]
    bypass = register_mni([row], input_stage="mni_cortex", template_id="fixture")
    assert bypass["channels"][0]["cortex_mni_mm"] == [25, 20, 60]
    assert bypass["cortical_projection_applied"] is False
    assert len(calls) == 1
    with pytest.raises(ValueError, match="MNI_OPTODE_STAGE"):
        register_mni(mapping, input_stage="mni_cortex", template_id="fixture", optodes={})


def test_ordered_text_requires_original_ids_and_declared_mm(tmp_path):
    path = tmp_path / "mni.txt"
    path.write_text("1 2 3\n4 5 6\n")
    with pytest.raises(ValueError, match="MNI_UNIT_REQUIRED"):
        load_mni_coordinates(path)
    with pytest.raises(ValueError, match="MNI_ORDERED_MAPPING_REQUIRED"):
        load_mni_coordinates(path, input_unit="mm")
    result = load_mni_coordinates(path, mapping=[{"channel_id": 10}, {"channel_id": 42}], input_unit="mm")
    assert result["channels"] == [
        {"channel_id": 10, "xyz_mm": [1.0, 2.0, 3.0]},
        {"channel_id": 42, "xyz_mm": [4.0, 5.0, 6.0]},
    ]
    path = tmp_path / "optd.csv"
    path.write_text("optode_id,x,y,z\nT1,1,2,3\nT1,4,5,6\n")
    with pytest.raises(ValueError, match="MNI_OPTODE_DUPLICATE"):
        load_mni_coordinates(path, input_unit="mm")


def _geometry():
    references = {
        label: {"xyz_mm": point}
        for label, point in {"Nz": [0, 80, 0], "AL": [-70, 0, 0], "AR": [70, 0, 0], "Cz": [0, 0, 90]}.items()
    }
    return {
        "stage": "subject",
        "source_frame": "brainstorm_scs",
        "unit": "mm",
        "references": references,
        "optodes": {"T1": [0, 20, 80], "R1": [30, 20, 80]},
        "channels": [
            {
                "channel_id": 42,
                "source_id": "T1",
                "detector_id": "R1",
                "position_method": "midpoint",
                "distance_mm": 30,
                "xyz_mm": [15, 20, 80],
            }
        ],
    }


def test_mri_keeps_physical_distance_and_records_transform_chain():
    geometry = _geometry()
    mri_refs = {
        label: (np.array(row["xyz_mm"]) * 1.1 + [1, 2, 3]).tolist() for label, row in geometry["references"].items()
    }
    affine = np.eye(4)
    affine[0, 3] = 10
    result = register_mri(geometry, mri_refs, affine, "", template_id="fixture", project_to_cortex=False)
    row = result["channels"][0]
    np.testing.assert_allclose(row["mri_mm"], [17.5, 24, 91], atol=1e-12)
    np.testing.assert_allclose(row["head_mni_mm"], [27.5, 24, 91], atol=1e-12)
    assert row["distance_mm"] == 30
    assert result["stage"] == "mni_head" and "cortex_mni_mm" not in row
    assert result["normalization"]["nonlinear_warp_applied"] is False
    assert result["horn_fit"]["scale"] == pytest.approx(1.1)
    bad = deepcopy(mri_refs)
    bad["Iz"] = [0, -80, 0]
    with pytest.raises(ValueError, match="MRI_REFERENCE_LABEL_MISMATCH"):
        register_mri(geometry, bad, affine, "", template_id="fixture")


def test_localization_accepts_direct_channel_points_with_unknown_physical_distance():
    from types import SimpleNamespace

    from fnirs_flow.acquisition.geometry import build_geometry
    from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler
    from fnirs_flow.execution.operation_contracts import OperationContext

    original = _geometry()
    points = {
        "source_frame": "device",
        "points": [
            {"label": label, "role": "reference", "xyz_mm": row["xyz_mm"]}
            for label, row in original["references"].items()
        ]
        + [{"label": "CH42", "role": "sensor", "xyz_mm": [15, 20, 80]}],
    }
    geometry = build_geometry(
        original["channels"],
        points,
        distance_source="unknown",
        channel_position_method="digitized",
        fiducial_convention="anatomical fixture",
    )
    assert geometry["channels"][0]["distance_mm"] is None
    result = register_mri(
        geometry,
        {key: row["xyz_mm"] for key, row in original["references"].items()},
        np.eye(4),
        "",
        template_id="fixture",
        project_to_cortex=False,
    )
    np.testing.assert_allclose(result["channels"][0]["head_mni_mm"], [15, 20, 80], atol=1e-12)
    raw = SimpleNamespace(_fnirs_flow_acquisition={})
    context = OperationContext(None, raw, {"_inputs": {"geometry": geometry, "pathlength": {"values": [6]}}})
    with pytest.raises(ValueError, match="PHYSICAL_DISTANCE_REQUIRED"):
        BuiltinOperationHandler._execute_beer_lambert_law(context)


def test_registration_exports_and_imports_preserve_coordinate_stage_and_ids(tmp_path):
    from fnirs_flow.adapters.localization_import import import_projection_coordinate_csv

    result = register_mni([{"channel_id": 42, "xyz_mm": [1, 2, 3]}], input_stage="mni_cortex", template_id="fixture")
    result["optodes"] = {"T1": {"subject_mm": [999, 999, 999]}}
    paths = write_registration(result, tmp_path / "cortex")
    assert {p.name for p in paths} == {
        "registration.json",
        "registration.csv",
        "registration.mat",
        "channel_mapping.csv",
    }
    saved = loadmat(tmp_path / "cortex/registration.mat", simplify_cells=True)["preproc_info"]
    np.testing.assert_array_equal(saved["ch_MNI_mm"], [1, 2, 3, 1])
    reused = load_mni_coordinates(tmp_path / "cortex/registration.json")
    assert "optodes" not in reused
    assert reused["channels"][0]["cortex_mni_mm"] == [1, 2, 3]
    reused_csv = load_mni_coordinates(tmp_path / "cortex/registration.csv", input_unit="mm")
    assert reused_csv["stage"] == "mni_cortex" and reused_csv["template_id"] == "fixture"
    assert reused_csv["channels"][0] == {"channel_id": 42, "xyz_mm": [1.0, 2.0, 3.0]}
    imported = import_projection_coordinate_csv(
        tmp_path / "cortex/registration.mat",
        tmp_path / "imported",
        template_id="fixture",
        channel_mapping_path=tmp_path / "cortex/channel_mapping.csv",
    )
    assert imported["output"]["rows"][0]["channel_id"] == 42
    with pytest.raises(FileExistsError):
        write_registration(result, tmp_path / "cortex")
    head = register_mni(
        [{"channel_id": 42, "xyz_mm": [1, 2, 3]}],
        input_stage="mni_head",
        template_id="fixture",
        project_to_cortex=False,
    )
    write_registration(head, tmp_path / "head")
    saved_head = loadmat(tmp_path / "head/registration.mat", simplify_cells=True)["preproc_info"]
    assert "ch_head_MNI_mm" in saved_head and "ch_MNI_mm" not in saved_head


def test_compiled_direct_mni_atom_runs_without_a_scientific_backend(tmp_path, monkeypatch):
    from fnirs_flow.adapters.backend_registry import LazyAdapterPool
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    monkeypatch.setattr(LazyAdapterPool, "get", lambda *a, **kw: pytest.fail("MNI registration loaded MNE"))
    source = tmp_path / "locations.json"
    source.write_text(
        json.dumps(
            {
                "stage": "mni_cortex",
                "unit": "mm",
                "template_id": "fixture",
                "channels": [{"channel_id": 42, "xyz_mm": [1, 2, 3]}],
            }
        )
    )
    atom = create_method_atom_library().create_atom(
        "nirs_spm_spatial_registration",
        atom_id="register",
        config_override={"method": "direct_mni", "readiness_status": "ready"},
    )
    flow = FlowGraph(flow_id="direct-mni", name="Direct MNI", flow_atoms=[atom])
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path / "project")
    result = RunExecutionResult(run_id="test", status="running")
    ExecutionService()._execute_dag(
        RunContext(run_id="test", data_path=str(source)),
        compiled.execution_dag.model_dump(),
        tmp_path / "output",
        result,
    )
    assert result.status == "completed", [(a.atom_id, a.error) for a in result.atom_results]
    assert list((tmp_path / "output").rglob("registration.mat"))


def test_mri_handler_loads_named_references_and_declared_transform(tmp_path):
    from fnirs_flow.execution.acquisition_handlers import AcquisitionAdapter, nirs_spm_spatial_registration
    from fnirs_flow.execution.operation_contracts import OperationContext

    geometry = _geometry()
    references = {label: row["xyz_mm"] for label, row in geometry["references"].items()}
    (tmp_path / "references.json").write_text(
        json.dumps({"unit": "mm", "frame": "mri_world", "references": references})
    )
    (tmp_path / "affine.json").write_text(
        json.dumps({"source_frame": "mri_world", "target_frame": "mni", "unit": "mm", "matrix": np.eye(4).tolist()})
    )
    out = tmp_path / "results"
    parameters = {
        "method": "mri_with_transform",
        "_base_dir": str(tmp_path),
        "_outdir": str(out),
        "mri_reference_path": "references.json",
        "normalization_path": "affine.json",
        "template_id": "fixture",
        "project_to_cortex": False,
        "_inputs": {"geometry": geometry},
    }
    result = nirs_spm_spatial_registration(OperationContext(AcquisitionAdapter(out), None, parameters))
    assert result["registration"]["stage"] == "mni_head"
    np.testing.assert_allclose(result["registration"]["channels"][0]["head_mni_mm"], [15, 20, 80], atol=1e-12)
    assert result["registration"]["mri_reference_sha256"]
    assert (out / "registration.mat").is_file()


def test_direct_mni_handler_accepts_brainstorm_points_and_explicit_mapping(tmp_path):
    from fnirs_flow.execution.acquisition_handlers import AcquisitionAdapter, nirs_spm_spatial_registration
    from fnirs_flow.execution.operation_contracts import OperationContext

    points = {
        "source_frame": "mni",
        "unit": "mm",
        "points": [
            {"label": "T1", "role": "sensor", "xyz_mm": [0, 20, 80]},
            {"label": "R1", "role": "sensor", "xyz_mm": [30, 20, 80]},
        ],
    }
    parameters = {
        "method": "direct_mni",
        "_outdir": str(tmp_path / "result"),
        "template_id": "fixture",
        "mni_input_stage": "mni_head",
        "project_to_cortex": False,
        "_inputs": {"points": points, "mapping": _geometry()["channels"]},
    }
    context = OperationContext(AcquisitionAdapter(tmp_path), None, parameters)
    result = nirs_spm_spatial_registration(context)
    assert result["registration"]["channels"][0]["head_mni_mm"] == [15, 20, 80]
    # MNI midpoints do not supply a new physical distance to an optical model.
    assert result["registration"]["channels"][0]["distance_mm"] == 30
    parameters["mni_path"] = "another.json"
    with pytest.raises(ValueError, match="MNI_INPUT_AMBIGUOUS"):
        nirs_spm_spatial_registration(context)


@pytest.mark.real_data
def test_mri_route_matches_original_24_channel_output():
    root = resolve_nirsspm_reference_dir(Path(__file__).parents[1] / "References/NIRS_SPM_v4_r1")
    source = root / "Sample_data/Registration/channel_NIRS_fMRI.mat"
    transform = root / "Sample_data/T1_MRimage/uniform_sn.mat"
    if not source.exists() or not transform.exists():
        pytest.skip("optional NIRS-SPM MRI registration fixtures are not distributed")
    saved = loadmat(source, simplify_cells=True)["preproc_info"]
    geometry = {
        "stage": "subject",
        "source_frame": "device",
        "unit": "mm",
        "references": {f"ref{i}": {"xyz_mm": xyz.tolist()} for i, xyz in enumerate(saved["indi_digi"].T)},
        "optodes": {f"O{i + 1}": xyz.tolist() for i, xyz in enumerate(saved["optd_digi"].T)},
        "channels": [
            {
                "channel_id": i + 1,
                "source_id": f"O{pair[0]}",
                "detector_id": f"O{pair[1]}",
                "position_method": "midpoint",
            }
            for i, pair in enumerate(saved["ch_config"]["spec"])
        ],
    }
    mri = {f"ref{i}": xyz.tolist() for i, xyz in enumerate(saved["indi_mri"].T)}
    matrix, metadata = load_mri_normalization(transform)
    result = register_mri(
        geometry,
        mri,
        matrix,
        root,
        template_id="NIRS-SPM_v4_r1_SPM_T1",
        correspondence="nirsspm_permute",
        normalization_metadata=metadata,
    )
    np.testing.assert_array_equal([row["cortex_mni_mm"] for row in result["channels"]], saved["ch_MNI_mm"][:3].T)
    assert result["horn_fit"]["scale"] == pytest.approx(0.9642711044622639)
    assert result["normalization"]["nonlinear_parameters_present"] is True
    assert result["normalization"]["nonlinear_warp_applied"] is False
    assert len(result["reference_sha256"]) == 18
