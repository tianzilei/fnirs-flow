"""Configured research and reference graphs must not require placeholder recordings."""

import importlib.metadata
import json
import shutil
import zipfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.dependencies.resolver import resolve_dependencies
from fnirs_flow.execution.engine import dry_run
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.project_inputs import project_run
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.registry.atom_templates import create_method_atom_library

EXAMPLE = Path(__file__).resolve().parents[1] / "configs/nimare/roi_decoding.json"


@pytest.mark.parametrize(("node", "change", "field"), [
    ("database", {"studyset_path": "  "}, "studyset_path"),
    ("database", {"release": ""}, "release"),
    ("terms", {"min_df": None}, "min_df"),
    ("terms", {"max_df": 1.4}, "max_df"),
    ("terms", {"text_path": "extra.tsv"}, "text_path"),
    ("roi", {"roi_name": ""}, "roi_name"),
    ("roi", {"roi_mode": "channel"}, "registration"),
    ("roi", {"radius_mm": -1}, "radius_mm"),
    ("roi", {"template_id": "unknown"}, "template_id"),
    ("decode", {"min_studies": 1.5}, "min_studies"),
    ("decode", {"inference": "neurosynth", "prior": 1}, "prior"),
    ("decode", {"inference": "neurosynth", "prior": 0.5}, "correction"),
])
def test_ready_reference_atom_rejected_before_compiling(tmp_path, node, change, field):
    flow = json.loads(EXAMPLE.read_text())
    next(a for a in flow["flow_atoms"] if a["id"] == node)["config"].update(change)
    with pytest.raises(ValueError, match=field):
        compile_flow(flow, tmp_path)
    assert not (tmp_path / "compiled/execution_dag.json").exists()


def test_standalone_csv_cannot_be_bound_to_a_different_reference(tmp_path):
    flow = json.loads(EXAMPLE.read_text())
    flow["edges"] = [e for e in flow["edges"] if e["target"] != "terms"]
    next(a for a in flow["flow_atoms"] if a["id"] == "terms")["config"]["text_path"] = "abstracts.tsv"
    with pytest.raises(ValueError, match="studyset texts"):
        compile_flow(flow, tmp_path)


def test_reference_web_project_checks_files_and_archives_one_run(monkeypatch, tmp_path):
    pytest.importorskip("nimare")
    from fastapi.testclient import TestClient
    from nimare.utils import get_resource_path

    from fnirs_flow.api.app import app
    from fnirs_flow.api.projects import ProjectStore
    from fnirs_flow.settings import settings

    store = ProjectStore(tmp_path)
    monkeypatch.setattr(importlib.import_module("fnirs_flow.api.app"), "_store", store)
    monkeypatch.setitem(app.state._state, "settings", replace(settings, allowed_path_roots=(tmp_path.resolve(),)))
    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "reference"}).json()["id"]
    url = f"/api/projects/{pid}"
    etag = client.get(url + "/flow").headers.get("etag")
    saved = client.put(url + "/flow", json={"flow": json.loads(EXAMPLE.read_text())},
                       headers={"If-Match": etag} if etag else {})
    assert saved.status_code == 200
    assert client.post(url + "/validate").json()["is_valid"]
    assert client.post(url + "/compile").status_code == 200
    assert not client.get(url + "/status").json()["data_discovered"]
    assert client.post(url + "/dry-run").status_code == 422
    rejected = client.post(url + "/execute")
    assert rejected.status_code == 409 and "studyset_path" in rejected.text
    root = store.get_output_dir(pid)
    source = Path(get_resource_path()) / "neurosynth_laird_studyset.json"
    shutil.copyfile(source, root / source.name)
    assert client.get(url + "/status").json()["runnable_runs"] == 1
    assert client.post(url + "/dry-run").json()["total_runs"] == 1
    started = client.post(url + "/execute")
    assert started.status_code == 202
    attempt = started.json()["attempt_id"]
    for _ in range(60):
        job = client.get(f"{url}/attempts/{attempt}?wait_seconds=1").json()
        if job.get("status") in {"completed", "failed", "cancelled"}:
            break
    assert job["status"] == "completed", job
    archive = root / "attempts" / attempt / "results"
    assert (archive / "run_archive.json").is_file()
    assert not (archive / source.name).exists()
    for filename in ("roi_terms.tsv", "terms.npz", "roi_hit_studies.tsv"):
        (file,) = archive.rglob(filename)
        assert file.read_bytes() == (root / file.relative_to(archive)).read_bytes()
    export = client.post(url + "/export-package", json={"run_id": attempt})
    assert export.status_code == 200 and export.json()["verified"], export.text
    with zipfile.ZipFile(export.json()["package_path"]) as package:
        members = {Path(name).name: name for name in package.namelist()}
        assert source.name not in members and "terms.npz" not in members
        for name in ("roi_terms.tsv", "roi_hit_studies.tsv", "axes.json", "roi_term_decoding.json"):
            member = members[name]
            assert package.read(member) == (root / member).read_bytes()


def _chain(tmp_path, first, config, second, downstream):
    library = create_method_atom_library()
    atoms = [library.create_atom("atom_" + op, atom_id=key, config_override={"readiness_status": "ready", **p})
             for key, op, p in (("a", first, config), ("b", second, downstream))]
    edge = FlowEdge(id="link", source="a", source_handle="output_data", target="b", target_handle="input_data")
    graph = FlowGraph(flow_id="chain", name="chain", flow_atoms=atoms, edges=[edge])
    compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)


def _execute_analysis(tmp_path):
    preview = dry_run(tmp_path)
    assert [r.run_id for r in preview.planned_runs] == ["analysis"]
    with pytest.raises(ValueError, match="filters"):
        dry_run(tmp_path, participant_labels=["01"])
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path / "out")))
    (run,) = result.run_results
    assert run.run_id == "analysis" and run.completed_steps == ["a", "b"], run.failed_error


def test_no_manifest_for_point_cloud_and_pca(tmp_path):
    target = np.array([[10., 0, 0], [0, 10., 0], [0, 0, 10.], [-10., 0, 0]])
    source = (target[:, [1, 2, 0]] + 5).tolist()
    obs = dict(scalp_mm=source, measured_fiducials_mm=source, atlas_fiducials_mm=target.tolist())
    mean = np.vstack([target * .9, target * .6])
    warp = dict(mean_vertices_mm=mean.tolist(), modes_mm=[(mean / 9).tolist()],
                tissues=["scalp"] * 4 + ["cortex"] * 4, min_separation_mm=1)
    _chain(tmp_path, "scalp_pointcloud_registration", {"observations": obs}, "pca_head_model_warping", warp)
    _execute_analysis(tmp_path)


@pytest.mark.parametrize("with_manifest", [True, False])
def test_matrix_chain_once_even_with_multiple_recordings(tmp_path, with_manifest):
    pytest.importorskip("lingam")
    data = np.random.default_rng(44).laplace(size=(500, 2))
    data[:, 1] += 2 * data[:, 0]
    params = dict(independent_samples=True, random_state=5)
    _chain(tmp_path, "causal_morph", dict(params, observations=data.tolist(), node_names=["A", "B"]),
           "direct_lingam", params)
    if with_manifest:
        records = [{"subject": s, "path": "unused.snirf"} for s in ("01", "02")]
        (tmp_path / "data_manifest.json").write_text(json.dumps({"subject_session_runs": records}))
    _execute_analysis(tmp_path)


def test_no_recording_bypass_for_missing_or_mixed_inputs(tmp_path):
    atom = {"atom_id": "x", "operation": "direct_lingam", "parameters": {}}
    dag = {"atoms": [atom]}
    assert project_run(dag, tmp_path) is None
    atom["parameters"]["observations"] = {"array_file": "missing.npy", "sha256": "0" * 64}
    with pytest.raises(ValueError, match="array_file"):
        project_run(dag, tmp_path)
    atom["parameters"]["observations"] = {"array_file": "matrix.json"}
    (tmp_path / "matrix.json").write_text("[[0,1]]")
    with pytest.raises(ValueError, match="SHA-256"):
        project_run(dag, tmp_path)
    dag["atoms"].append({"atom_id": "y", "operation": "optical_density"})
    assert project_run(dag, tmp_path) is None


def test_legacy_dependency_checks_detect_missing_optional_packages(monkeypatch):
    optional = {"lingam", "mtrenirs-alignment", "mtrenirs-models", "torch"}
    original = importlib.metadata.version

    def missing(name):
        if name in optional:
            raise importlib.metadata.PackageNotFoundError(name)
        return original(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)

    def required(operation, **params):
        atom = {"atom_id": "x", "backend_id": "mne_nirs", "operation": operation, "parameters": params}
        plan = resolve_dependencies({"atoms": [atom]}, flow_id="missing")
        return optional.intersection(r.package.distribution for r in plan.blocked_requirements())

    assert required("direct_lingam") == {"lingam"}
    assert required("causal_morph") == {"lingam"}
    assert not required("causal_morph", parent_graph=[[0, 0], [1, 0]], causal_order=[0, 1])
    assert required("montage_harmonization") == {"mtrenirs-alignment"}
    assert required("mtrenirs_embedding") == {"mtrenirs-models", "torch"}
