"""Atlas counting, coordinate identity, and executable registration-to-label flow."""

import csv
import hashlib
import json
from copy import deepcopy
from pathlib import Path

import numpy as np
import pytest
from scipy.io import loadmat, savemat

from fnirs_flow.acquisition.anatomy import ATLASES, label_channels, write_anatomical_labels
from fnirs_flow.acquisition.reference_data import resolve_nirsspm_reference_dir


@pytest.fixture(params=["direct", "github_mirror"])
def reference_dir(tmp_path, request):
    root = tmp_path / "reference"
    data_root = root / "NIRS_SPM_v4_r1" if request.param == "github_mirror" else root
    mat = data_root / "nfri_functions" / "mat"
    mat.mkdir(parents=True)
    xyz = [[0, 0, 0], [3, 4, 0], [-3, 4, 0], [0, 0, 5], [0, 0, 5.01]]
    ids = [[1, 2, 1, 1], [2, 2, 2, 1], [2, 2, 2, 1], [1, 1, 1, 1], [2, 2, 2, 2]]
    savemat(mat / "XYZABLT.mat", {"XYZABLT": np.column_stack([xyz, ids])})
    for variable, labels in {"label_a": ["A, left", "B"], "label_b": ["BA1", "BA2"], "label_l": ["L", "R"]}.items():
        savemat(mat / f"{variable}.mat", {variable: np.array(labels, dtype=object)})
    return root


def _registration():
    return {
        "stage": "mni_cortex",
        "unit": "mm",
        "template_id": "fixture",
        "channels": [
            {"channel_id": 42, "cortex_mni_mm": [0, 0, 0], "xyz_mm": [999, 999, 999]},
            {"channel_id": 7, "cortex_mni_mm": [1000, 1000, 1000]},
        ],
    }


def test_boundary_counts_one_based_labels_empty_sphere_and_exports(reference_dir, tmp_path):
    registration = _registration()
    original = deepcopy(registration)
    result = label_channels(registration, reference_dir, atlases=list(ATLASES), radius_mm=5)
    assert registration == original
    first, empty = result["channels"]
    assert first["channel_id"] == 42 and first["sample_count"] == 4
    assert [(r["label"], r["point_count"], r["fraction"]) for r in first["atlases"]["aal"]] == [
        ("A, left", 2, 0.5), ("B", 2, 0.5),
    ]
    assert [r["fraction"] for r in first["atlases"]["brodmann_mricro"]] == [0.25, 0.75]
    assert first["atlases"]["brodmann_talairach"][0]["fraction"] == 1
    assert empty["channel_id"] == 7 and empty["status"] == "unassigned" and empty["sample_count"] == 0
    assert all(not labels for labels in empty["atlases"].values())
    assert len(result["reference_sha256"]) == 4
    paths = write_anatomical_labels(result, tmp_path / "out")
    assert json.loads(paths[0].read_text()) == result
    with paths[1].open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["label"] == "A, left"
    assert len([r for r in rows if r["status"] == "unassigned"]) == 4
    assert all(r["fraction"] == "" for r in rows if r["status"] == "unassigned")
    with pytest.raises(ValueError, match="ANATOMY_OUTPUT_EXISTS"):
        write_anatomical_labels(result, tmp_path / "out")


@pytest.mark.parametrize("radius", [None, -1, float("nan"), float("inf"), True])
def test_requires_explicit_valid_radius(reference_dir, radius):
    with pytest.raises(ValueError, match="ANATOMY_RADIUS_REQUIRED"):
        label_channels(_registration(), reference_dir, atlases=["aal"], radius_mm=radius)


def test_no_implicit_head_conversion_template_or_atlas_fallback(reference_dir):
    for key, value, message in [("stage", "mni_head", "CORTEX_MM"), ("unit", "m", "CORTEX_MM"),
                                 ("template_id", "", "TEMPLATE")]:
        source = {**_registration(), key: value}
        with pytest.raises(ValueError, match=message):
            label_channels(source, reference_dir, atlases=["aal"], radius_mm=10)
    for atlas in [[], "aal", ["unknown"], ["aal", "aal"]]:
        with pytest.raises(ValueError, match="ANATOMY_ATLAS"):
            label_channels(_registration(), reference_dir, atlases=atlas, radius_mm=10)
    source = _registration()
    source["channels"][0].pop("cortex_mni_mm")
    with pytest.raises(ValueError, match="ANATOMY_CORTICAL_POSITION_REQUIRED"):
        label_channels(source, reference_dir, atlases=["aal"], radius_mm=10)


def test_invalid_reference_ids_fail_instead_of_shifting_labels(reference_dir):
    path = resolve_nirsspm_reference_dir(reference_dir) / "nfri_functions/mat/XYZABLT.mat"
    table = loadmat(path)["XYZABLT"]
    table[0, 3] = 0
    savemat(path, {"XYZABLT": table})
    with pytest.raises(ValueError, match="ANATOMY_REFERENCE_LABEL_ID"):
        label_channels(_registration(), reference_dir, atlases=["aal"], radius_mm=5)


@pytest.mark.parametrize("standalone", [False, True])
def test_compiled_registration_to_labeling_runs_in_python(reference_dir, tmp_path, monkeypatch, standalone):
    from fnirs_flow.adapters.backend_registry import LazyAdapterPool
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowEdge, FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    monkeypatch.setattr(LazyAdapterPool, "get", lambda *a, **kw: pytest.fail("atlas labeling loaded MNE"))
    path = tmp_path / "coordinates.json"
    path.write_text(json.dumps(_registration()))
    library = create_method_atom_library()
    register = library.create_atom(
        "nirs_spm_spatial_registration", atom_id="register",
        config_override={"method": "direct_mni", "readiness_status": "ready"},
    )
    label = library.create_atom(
        "nirs_spm_anatomical_labeling", atom_id="label",
        config_override={"reference_dir": str(reference_dir), "atlases": list(ATLASES), "radius_mm": 5,
                         "readiness_status": "ready"},
    )
    flow = FlowGraph(
        flow_id="labeling", name="MNI registration and labeling",
        flow_atoms=[label] if standalone else [register, label],
        edges=[] if standalone else [FlowEdge(id="registration-labels", source="register", target="label",
                                              source_handle="registration", target_handle="registration")],
    )
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path / "project")
    result = RunExecutionResult(run_id="test", status="running")
    out = tmp_path / "out"
    ExecutionService()._execute_dag(
        RunContext(run_id="test", data_path=str(path)), compiled.execution_dag.model_dump(), out, result,
    )
    assert result.status == "completed", [(a.atom_id, a.error) for a in result.atom_results]
    for receipt in result.atom_results:
        assert compiled.execution_dag.atom_map()[receipt.atom_id].template_id
        assert receipt.artifacts
        for artifact in receipt.artifacts:
            file = out / artifact["relative_path"]
            assert hashlib.sha256(file.read_bytes()).hexdigest() == artifact["checksum"]
    report_path = next(p for p in out.rglob("anatomical_labels.json") if not p.name.startswith("._"))
    assert json.loads(report_path.read_text())["channels"][0]["sample_count"] == 4


def test_standalone_handler_reads_saved_json_and_records_hash(reference_dir, tmp_path):
    from fnirs_flow.execution.acquisition_handlers import AcquisitionAdapter, nirs_spm_anatomical_labeling
    from fnirs_flow.execution.operation_contracts import OperationContext

    path = tmp_path / "registration.json"
    path.write_text(json.dumps({"registration": _registration()}))
    out = tmp_path / "out"
    parameters = {"_base_dir": str(tmp_path), "_outdir": str(out), "registration_path": path.name,
                  "reference_dir": str(reference_dir), "atlases": ["aal"], "radius_mm": 5}
    result = nirs_spm_anatomical_labeling(OperationContext(AcquisitionAdapter(out), None, parameters))
    assert len(result["labels"]["registration_sha256"]) == 64
    parameters["_inputs"] = {"registration": _registration()}
    with pytest.raises(ValueError, match="ANATOMY_INPUT_AMBIGUOUS"):
        nirs_spm_anatomical_labeling(OperationContext(AcquisitionAdapter(out), None, parameters))


def test_original_reference_data_matches_source_formula_for_58_sample_channels():
    root = resolve_nirsspm_reference_dir(Path(__file__).resolve().parents[1] / "References/NIRS_SPM_v4_r1")
    if not (root / "nfri_functions/mat/XYZABLT.mat").exists():
        pytest.skip("external NIRS-SPM reference data are not distributed")
    table = loadmat(root / "nfri_functions/mat/XYZABLT.mat")["XYZABLT"]
    tested = 0
    for name in ["channel_nfri_mni_estimation_sample.mat", "channel_NIRS_fMRI.mat"]:
        info = loadmat(root / "Sample_data/Registration" / name, simplify_cells=True)["preproc_info"]
        xyz = info["ch_MNI_mm"][:3].T
        source = {"stage": "mni_cortex", "unit": "mm", "template_id": "NIRS-SPM_sample",
                  "channels": [{"channel_id": i + 1, "cortex_mni_mm": p.tolist()} for i, p in enumerate(xyz)]}
        result = label_channels(source, root, atlases=list(ATLASES), radius_mm=10)
        for point, channel in zip(xyz, result["channels"], strict=True):
            # Independent full-table selection following SphPoints.m's expression.
            distances = np.linalg.norm(table[:, :3] - point, axis=1)
            for atlas, (col, _) in ATLASES.items():
                values = table[distances <= 10, col]
                expected = [(int(v), int((values == v).sum())) for v in sorted(set(values))]
                actual = [(r["label_id"], r["point_count"]) for r in channel["atlases"][atlas]]
                assert actual == expected
                assert sum(r["fraction"] for r in channel["atlases"][atlas]) == pytest.approx(1)
            tested += 1
    assert tested == 58
