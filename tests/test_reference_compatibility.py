"""Regressions for actual Brainstorm exports and optional-backend discovery."""

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.acquisition.geometry import build_geometry, read_digitize


def test_brainstorm_pos_without_eeg_counts_all_headpoints(tmp_path):
    path = tmp_path / "head.pos"
    path.write_text("5\n1 0 1 2\nEXTRA 3 4 5\nNasion 0 10 0\nHPI-N 1 2 3\nHLC-L 4 5 6\n")
    result = read_digitize(path)
    assert [p["role"] for p in result["points"]] == ["headshape", "headshape", "reference", "hpi", "hpi"]
    assert result["points"][2]["xyz_mm"] == [0, 100, 0]
    path.write_text("4\n" + "\n".join(path.read_text().splitlines()[1:]))
    with pytest.raises(ValueError, match="POS_COUNT"):
        read_digitize(path)


def _nirs_channel(name, detector):
    return {"Name": name, "Type": "NIRS", "Loc": np.column_stack([[0., 0., 0.], detector])}


def test_brainstorm_nirs_mat_retains_both_optodes_and_landmarks(tmp_path):
    path = tmp_path / "channel.mat"
    savemat(path, {
        "Channel": [_nirs_channel("S1D1WL760", [0.03, 0, 0]),
                    _nirs_channel("S1D1WL850", [0.03, 0, 0]),
                    _nirs_channel("S1D2HbO", [0, 0.04, 0])],
        "HeadPoints": [],
        "SCS": {"NAS": [0, 0.1, 0], "LPA": [-0.07, 0, 0], "RPA": [0.07, 0, 0]},
    })
    points = read_digitize(path, source_frame="brainstorm_scs")
    channels = [{"channel_id": i, "source_id": "S1", "detector_id": f"D{i}"} for i in (1, 2)]
    geometry = build_geometry(channels, points, distance_source="digitized",
                              reference_labels=["NAS", "LPA", "RPA"], fiducial_convention="anatomical")
    assert set(geometry["optodes"]) == {"S1", "D1", "D2"}
    assert [c["distance_mm"] for c in geometry["channels"]] == pytest.approx([30, 40])
    np.testing.assert_allclose([c["xyz_mm"] for c in geometry["channels"]], [[15, 0, 0], [0, 20, 0]])
    assert set(geometry["references"]) == {"Nz", "AL", "AR"}


def test_brainstorm_mat_rejects_inconsistent_optode_coordinates(tmp_path):
    path = tmp_path / "channel.mat"
    savemat(path, {"Channel": [_nirs_channel("S1D1WL760", [0.03, 0, 0]),
                              _nirs_channel("S1D1WL850", [0.04, 0, 0])]})
    with pytest.raises(ValueError, match="NIRS_POSITION_CONFLICT"):
        read_digitize(path)


def test_brainstorm_mat_rejects_unidentified_multiple_sensor_locations(tmp_path):
    path = tmp_path / "channel.mat"
    savemat(path, {"Channel": {"Name": "coil", "Type": "MEG", "Loc": np.zeros((3, 2))}})
    with pytest.raises(ValueError, match="LOCATION_AMBIGUOUS"):
        read_digitize(path)


def test_brainstorm_single_channel_with_empty_headpoints(tmp_path):
    path = tmp_path / "channel.mat"
    savemat(path, {"Channel": {"Name": "Cz", "Type": "EEG", "Loc": [0, 0, 0.05]}, "HeadPoints": []})
    result = read_digitize(path)
    assert result["points"][0]["xyz_mm"] == [0, 0, 50]


def test_nested_capability_probe_never_executes_parent_packages(tmp_path):
    package = tmp_path / "cedalion"
    package.mkdir()
    (package / "__init__.py").write_text("raise RuntimeError('backend must not be imported')")
    (package / "nirs").mkdir()
    (package / "nirs/__init__.py").write_text("raise RuntimeError('nirs must not be imported')")
    (package / "nirs/cw.py").touch()
    code = """
import sys
import importlib.metadata
sys.path.insert(0, sys.argv[1])
from fnirs_flow.dependencies.probes import probe_cedalion_capabilities
importlib.metadata.version = lambda name: '26.5.1'
result = probe_cedalion_capabilities()
assert result['capabilities']['int2od']
assert not result['capabilities']['channel_distances']
assert not any(name == 'cedalion' or name.startswith('cedalion.') for name in sys.modules)
"""
    subprocess.run([sys.executable, "-c", code, str(tmp_path)], cwd=Path(__file__).resolve().parents[1],
                   check=True, capture_output=True, text=True)


def test_cedalion_dependency_profile_detects_wrong_mne_version(monkeypatch):
    from types import SimpleNamespace

    import fnirs_flow.dependencies.resolver as module

    runtime = SimpleNamespace(prefix=module.sys.prefix, version="3.12.0", version_info=(3, 12, 0))
    monkeypatch.setattr(module, "sys", runtime)
    versions = {"cedalion": "26.5.1", "mne": "1.12.1", "numpy": "2.2.6"}
    monkeypatch.setattr(module.importlib.metadata, "version", versions.__getitem__)
    monkeypatch.setattr(module.importlib.util, "find_spec", lambda name: object())
    plan = module.DependencyResolver().resolve({"atoms": [{"atom_id": "ced", "backend_id": "cedalion"}]})
    mne = next(r for r in plan.requirements if r.package.distribution == "mne")
    assert mne.status == module.RequirementStatus.INCOMPATIBLE_VERSION


def test_mixed_cedalion_and_current_mne_cannot_be_fixed_by_install_approval():
    from fnirs_flow.dependencies.models import PlanStatus
    from fnirs_flow.dependencies.resolver import DependencyResolver

    plan = DependencyResolver().resolve({"atoms": [{"atom_id": "ced", "backend_id": "cedalion"},
                                                   {"atom_id": "mne", "backend_id": "mne_nirs"}]})
    assert plan.status == PlanStatus.BLOCKED
    assert not plan.requires_user_approval and not plan.environment_actions
    assert any("CEDALION_MNE_VERSION_CONFLICT" in warning for warning in plan.warnings)
    assert not plan.is_satisfied()
    assert "CEDALION_MNE_VERSION_CONFLICT" in plan.format_user_error()


def test_previously_compiled_mixed_backend_dag_is_rejected_before_loading_data(tmp_path):
    import json

    from fnirs_flow.execution.service import ExecutionRequest, ExecutionService

    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "plan.json").write_text("{}")
    (compiled / "execution_dag.json").write_text(json.dumps({"atoms": [
        {"atom_id": "ced", "backend_id": "cedalion"}, {"atom_id": "mne", "backend_id": "mne_nirs"},
    ]}))
    with pytest.raises(ValueError, match="CEDALION_MNE_VERSION_CONFLICT"):
        ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path)))


def test_mixed_backend_compile_does_not_publish_an_unrunnable_plan(tmp_path):
    import json
    from copy import deepcopy

    from fnirs_flow.compiler.compiler import compile_flow

    demo = json.loads((Path(__file__).resolve().parents[1] / "configs/demo_task_flow.json").read_text())
    selected = {node["id"]: node for node in demo["nodes"] if node["id"] in {"read_run", "optical_density"}}
    connection = next(edge for edge in demo["edges"] if edge["source"] == "read_run"
                      and edge["target"] == "optical_density")
    flow = {**demo, "nodes": [], "edges": []}
    for backend in ("cedalion", "mne_nirs"):
        for name, original in selected.items():
            node = deepcopy(original)
            node["id"] = f"{backend}-{name}"
            node["backend_binding"]["backend_id"] = backend
            flow["nodes"].append(node)
        edge = {**connection, "id": f"edge-{backend}", "source": f"{backend}-read_run",
                "target": f"{backend}-optical_density"}
        flow["edges"].append(edge)
    with pytest.raises(ValueError, match="CEDALION_MNE_VERSION_CONFLICT"):
        compile_flow(flow, tmp_path)
    assert not (tmp_path / "compiled/plan.json").exists()


def test_blocked_dependency_plan_cannot_record_approval(monkeypatch):
    import asyncio

    from fastapi import HTTPException

    from fnirs_flow.api.routers import dependencies
    from fnirs_flow.dependencies.resolver import DependencyResolver

    plan = DependencyResolver().resolve({"atoms": [{"atom_id": "ced", "backend_id": "cedalion"},
                                                   {"atom_id": "mne", "backend_id": "mne_nirs"}]})
    monkeypatch.setattr(dependencies, "_find_plan", lambda plan_id: (plan.model_dump(), "project"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(dependencies._record_approval(plan.plan_id))
    assert error.value.status_code == 409
