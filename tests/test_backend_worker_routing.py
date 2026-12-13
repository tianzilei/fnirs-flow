"""Isolated worker routing with two mock Python environments."""

from __future__ import annotations

import json
import os
import shlex
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from fnirs_flow.adapters.backend_compatibility import backend_conflict
from fnirs_flow.adapters.backend_worker_profiles import worker_profiles
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.dependencies.models import PlanStatus
from fnirs_flow.dependencies.resolver import DependencyResolver
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.settings import Settings

_MOCK_WORKER = """
import json
import os
import sys
from pathlib import Path

prefix = Path(sys.argv[1])
backend = prefix.name
versions = {"numpy": "2.2.6", "mne": "1.9.0" if backend == "cedalion" else "1.12.1",
            "cedalion": "26.5.1", "mne-nirs": "0.7.3"}
if len(sys.argv) == 6:
    packages = {distribution: [versions[distribution], True] for distribution, _ in json.loads(sys.argv[-1])}
    print(json.dumps({"prefix": str(prefix), "python": "3.12.0", "packages": packages}))
    raise SystemExit
directory = Path(sys.argv[-1])
assert json.loads((directory / "init.json").read_text())["backend"] == backend
for line in sys.stdin:
    assert line == "run\\n"
    request = json.loads((directory / "request.json").read_text())
    assert request["protocol"] == 1 and request["backend"] == backend
    response = {
        "protocol": 1, "sequence": request["sequence"], "backend": backend,
        "artifacts": [], "warnings": [], "versions": {"pid": str(os.getpid()), "mne": versions["mne"]},
    }
    if request["operation"] == "read_run":
        assert Path(request["raw"]).is_file()
        options = dict(request["parameters"]["mapping"])
        assert options == ({"recording_index": 2} if backend == "cedalion" else {})
        response["method_settings"] = options
        response["result"] = {"reference": {"backend_id": backend, "token": 1, "type_name": "MockRecording"}}
    elif request["operation"] == "optical_density":
        reference = request["raw"]["reference"]
        if reference["backend_id"] != backend:
            response["error"] = {"type": "ValueError", "message": "BACKEND_WORKER_HANDOFF_UNSUPPORTED"}
        else:
            assert reference["token"] == 1
            response["result"] = {"reference": {"backend_id": backend, "token": 2, "type_name": "MockDensity"}}
    else:
        raise ValueError(request["operation"])
    (directory / "response.tmp").write_text(json.dumps(response))
    (directory / "response.tmp").replace(directory / "response.json")
"""


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    script = tmp_path / "mock.py"
    script.write_text(_MOCK_WORKER)
    paths = {}
    for backend in ("cedalion", "mne_nirs"):
        prefix = tmp_path / backend
        binary = prefix / "bin" / "python"
        binary.parent.mkdir(parents=True)
        command = " ".join(shlex.quote(str(part)) for part in (sys.executable, script, prefix))
        binary.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        binary.chmod(0o700)
        monkeypatch.setenv(f"FNIRS_BACKEND_PYTHON_{backend.upper()}", str(binary))
        paths[backend] = binary
    return Settings(
        backend_python_cedalion=paths["cedalion"],
        backend_python_mne_nirs=paths["mne_nirs"],
        backend_worker_timeout=10,
    )


def _mixed_dag() -> dict:
    atoms = [
        {"atom_id": f"{backend}-{operation}", "operation": operation, "category": category, "backend_id": backend}
        for backend in ("cedalion", "mne_nirs")
        for operation, category in (("read_run", "data"), ("optical_density", "preprocessing"))
    ]
    return {"atoms": atoms, "edges": [
        {"source": f"{backend}-read_run", "target": f"{backend}-optical_density",
         "source_handle": "raw_data", "target_handle": "raw_data"}
        for backend in ("cedalion", "mne_nirs")
    ]}


def test_conflicting_backends_require_distinct_environments(isolated_settings):
    backends = ["cedalion", "mne_nirs"]
    assert "CEDALION_MNE_VERSION_CONFLICT" in backend_conflict(backends)
    same_environment = Settings(
        backend_python_cedalion=isolated_settings.backend_python_cedalion,
        backend_python_mne_nirs=isolated_settings.backend_python_cedalion,
    )
    assert backend_conflict(backends, worker_profiles(same_environment)) is not None
    assert backend_conflict(backends, worker_profiles(isolated_settings)) is None

    plan = DependencyResolver(runtime_settings=isolated_settings).resolve(_mixed_dag())
    assert plan.status == PlanStatus.SATISFIED, plan.model_dump()
    assert {r.installed_version for r in plan.requirements if r.package.distribution == "mne"} == {"1.9.0", "1.12.1"}
    assert not plan.environment_actions


def test_compiler_accepts_explicit_isolation(tmp_path, isolated_settings):
    recipe = Path(__file__).resolve().parents[1] / "configs" / "demo_task_flow.json"
    flow = json.loads(recipe.read_text())
    nodes = {node["id"]: node for node in flow["nodes"]}
    edge = next(e for e in flow["edges"] if e["source"] == "read_run" and e["target"] == "optical_density")
    flow["nodes"], flow["edges"] = [], []
    for backend in ("cedalion", "mne_nirs"):
        for operation in ("read_run", "optical_density"):
            node = deepcopy(nodes[operation])
            node["id"] = f"{backend}-{operation}"
            node["backend_binding"]["backend_id"] = backend
            flow["nodes"].append(node)
        flow["edges"].append({
            **edge, "id": f"edge-{backend}",
            "source": f"{backend}-read_run", "target": f"{backend}-optical_density",
        })
    compile_flow(flow, tmp_path / "compiled-output")
    plan = json.loads((tmp_path / "compiled-output" / "compiled" / "dependency_plan.json").read_text())
    assert plan["status"] == "satisfied"
    assert not plan["environment_actions"]


@pytest.mark.parametrize("cross_backend", [False, True])
def test_run_routes_to_separate_processes(tmp_path, isolated_settings, cross_backend):
    project = tmp_path / "project"
    compiled = project / "compiled"
    compiled.mkdir(parents=True)
    path = tmp_path / "input.snirf"
    path.write_bytes(b"mock recording")
    dag = _mixed_dag()
    dag["atoms"][0]["parameters"] = {"recording_index": 2}
    if cross_backend:
        dag["edges"][1]["source"] = "cedalion-read_run"
    (compiled / "execution_dag.json").write_text(json.dumps(dag))
    (compiled / "plan.json").write_text("{}")
    (compiled / "data_manifest.json").write_text(json.dumps({"subject_session_runs": [{"path": str(path)}]}))

    result = ExecutionService(runtime_settings=isolated_settings).execute(ExecutionRequest(project_dir=str(project)))
    run, = result.run_results
    atoms = {atom.atom_id: atom for atom in run.atom_results}
    assert atoms["cedalion-read_run"].provenance["method_settings"]["recording_index"] == 2
    assert atoms["cedalion-optical_density"].output_handles["data"] == "MockDensity"
    if cross_backend:
        assert run.status == "failed"
        assert atoms["mne_nirs-optical_density"].error == "BACKEND_WORKER_HANDOFF_UNSUPPORTED"
    else:
        assert run.status == "completed"
        assert atoms["mne_nirs-optical_density"].output_handles["data"] == "MockDensity"

    pid_by_backend = {}
    for atom in atoms.values():
        worker = atom.provenance["backend_worker"]
        pid = int(atom.provenance["backend_versions"]["pid"])
        assert pid != os.getpid()
        assert pid_by_backend.setdefault(worker, pid) == pid
    assert len(set(pid_by_backend.values())) == 2
    manifest = json.loads((project / "logs" / "environment_manifest.json").read_text())
    assert "mne=1.9.0" in manifest["backend_versions"]["cedalion"]
    assert "mne=1.12.1" in manifest["backend_versions"]["mne_nirs"]
