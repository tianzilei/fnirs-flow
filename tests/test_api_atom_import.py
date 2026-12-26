"""WebUI imports of static MethodAtom declarations."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.registry import atom_templates
from tests.data_paths import DATA_ROOT

ENDPOINT = "/api/atom-templates/import"
EXAMPLE = Path(__file__).resolve().parents[1] / "webui/src/features/atoms/atom-template.json"
DEFINITION = {
    "template_id": "local_review", "name": "Local review", "category": "validation",
    "atom_type": "local_review", "operation": "local_review",
    "ports": [{"name": "signal", "direction": "in", "schema": "HaemoglobinData"}],
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    directory = tmp_path / "atoms"
    with monkeypatch.context() as scoped:
        scoped.setattr(atom_templates, "settings", replace(atom_templates.settings, local_atom_dir=directory))
        yield TestClient(app)
    atom_templates.refresh_method_atom_templates(write_state=False)


def test_example_is_a_persistent_selectable_variant_and_keeps_builtin_defaults(client, tmp_path):
    payload = {"filename": "atom-template.json", "content": EXAMPLE.read_text(encoding="utf-8")}
    example = json.loads(payload["content"])

    def bandpass():
        return next(row for row in client.get("/api/atom-templates").json() if row["id"] == "bandpass_filter")

    before = bandpass()
    preview = client.post(ENDPOINT, json={**payload, "preview": True})
    assert preview.status_code == 200 and preview.json()[0]["registered_operation"]
    assert not (tmp_path / "atoms").exists()
    imported = client.post(ENDPOINT, json=payload)
    assert imported.status_code == 200 and imported.json() == preview.json()
    atom_templates.refresh_method_atom_templates(force=True, write_state=False)
    after = bandpass()
    assert before["default_config"] == after["default_config"]
    assert before["parameter_options"] == after["parameter_options"]
    selected = next(row for row in after["variants"] if row["id"] == example["template_id"])
    assert selected["origin"] == "imported"
    assert selected["default_config"] == example["default_config"]
    assert selected["flow_atom_blueprint"]["security_status"] == "quarantined"
    assert selected["operation_contract"]["execution_route"] == "native_adapter"
    assert selected["flow_atom_blueprint"]["capability_manifest"]["allowed_operations"] == ["bandpass"]
    assert client.post(ENDPOINT, json=payload).status_code == 409
    assert client.post(ENDPOINT, json={**payload, "preview": True}).status_code == 409
    assert len(list((tmp_path / "atoms").glob("*.json"))) == 1


def test_python_is_parsed_statically_and_only_normalized_templates_are_installed(client, tmp_path):
    marker = tmp_path / "side-effect"
    custom = dict(DEFINITION, implementation="local_methods:review", origin="builtin", security_status="trusted")
    code = f"open({str(marker)!r}, 'w').close()\nMETHOD_ATOM = {custom!r}\n"
    response = client.post(ENDPOINT, json={"filename": "../source.py", "content": code})
    assert response.status_code == 200, response.text
    assert response.json()[0]["implementation"] == "local_methods:review"
    assert not marker.exists() and not list(tmp_path.rglob("*.py"))
    saved, = (tmp_path / "atoms").glob("*.json")
    assert "side-effect" not in saved.read_text()
    local = next(item for item in client.get("/api/atom-templates").json() if item["id"] == "local_review")
    assert local["flow_atom_blueprint"]["execution_trust_level"] == "imported_custom"
    assert local["flow_atom_blueprint"]["security_status"] == "quarantined"
    assert local["implementation_module"] == "local_methods"
    assert local["implementation_callable"] == "review"


@pytest.mark.parametrize(("filename", "value", "status"), [
    ("input.py", "METHOD_ATOM = factory()", 422),
    ("input.json", "not json", 422),
    ("input.txt", json.dumps(DEFINITION), 422),
    ("input.json", "[]", 422),
    ("input.json", json.dumps([DEFINITION, DEFINITION]), 409),
    ("input.json", json.dumps([DEFINITION, dict(DEFINITION, template_id="first_level_glm")]), 409),
    ("input.json", json.dumps([DEFINITION, {"template_id": "missing_name"}]), 422),
    ("input.json", json.dumps(dict(DEFINITION, ports=DEFINITION["ports"] * 2)), 422),
    ("input.json", json.dumps(dict(DEFINITION, implementation=":run")), 422),
    ("input.json", json.dumps(dict(DEFINITION, implementation="other:run", operation="bandpass")), 409),
])
def test_invalid_batch_never_partially_installs(client, tmp_path, filename, value, status):
    response = client.post(ENDPOINT, json={"filename": filename, "content": value})
    assert response.status_code == status and response.json()["detail"]
    assert not list(tmp_path.rglob("*.json"))
    assert client.get("/api/atom-registry-status").json()["local_templates"] == 0


def test_concurrent_unrelated_imports_wait_for_publication(client, tmp_path):
    def install(index):
        declaration = dict(DEFINITION, template_id=f"variant_{index}")
        return client.post(ENDPOINT, json={"filename": "preset.json", "content": json.dumps(declaration)})

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(install, range(4)))
    assert [item.status_code for item in responses] == [200] * 4
    assert len(list((tmp_path / "atoms").glob("*.json"))) == 4
    assert client.get("/api/atom-registry-status").json()["local_templates"] == 4


def test_concurrent_import_installs_one_whole_batch(client, tmp_path):
    definitions = [DEFINITION, dict(DEFINITION, template_id="local_other", operation="other")]
    payload = {"filename": "examples.json", "content": json.dumps({"templates": definitions})}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: client.post(ENDPOINT, json=payload), range(2)))
    assert sorted(item.status_code for item in responses) == [200, 409]
    assert len(list((tmp_path / "atoms").glob("*.json"))) == 1
    assert client.get("/api/atom-registry-status").json()["local_templates"] == 2


def test_imported_preset_compiles_connects_and_runs_after_project_trust(client, tmp_path):
    from fnirs_flow.application.flow_use_cases import load_example_flow
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.service import ExecutionRequest, ExecutionService
    from fnirs_flow.exporters.package_importer import trust_atom
    from fnirs_flow.flow.serialization import load_canonical_flow

    sample = DATA_ROOT / "Sample/BIDS-NIRS-Tapping-master/sub-01/nirs"
    recording = sample / "sub-01_task-tapping_nirs.snirf"
    if not recording.is_file():
        pytest.skip("Public Tapping recording unavailable.")
    response = client.post(ENDPOINT, json={"filename": EXAMPLE.name, "content": EXAMPLE.read_text()})
    assert response.status_code == 200
    library = atom_templates.create_method_atom_library()
    preset = library.create_atom(response.json()[0]["template_id"], atom_id="filtering")
    flow = load_canonical_flow(load_example_flow("demo_task_glm_real.json"))
    flow.flow_atoms = [preset if atom.id == "filtering" else atom for atom in flow.flow_atoms]
    for edge in flow.edges:
        if edge.target == "filtering":
            edge.target_handle = "input_data"
    project = tmp_path / "project"
    compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), project)
    compiled = project / "compiled"
    manifest = json.loads((compiled / "method_atom_manifest.json").read_bytes())
    assert manifest["embedded_local_atoms"][0]["template_id"] == preset.template_id
    assert trust_atom(project, "filtering")["status"] == "trusted"
    (compiled / "data_manifest.json").write_text(json.dumps({"subject_session_runs": [{
        "subject": "01", "task": "tapping", "path": str(recording),
        "events_path": str(sample / "sub-01_task-tapping_events.tsv"),
    }]}))
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(project), attempt_id="imported-demo"))
    assert result.successful_runs == 1 and not result.failed_runs
    step, = [atom for atom in result.run_results[0].atom_results if atom.atom_id == "filtering"]
    assert step.status == "completed"


def test_same_file_presets_with_distinct_ids_remain_selectable(client):
    payload = [DEFINITION, dict(DEFINITION, name="Alternative review", template_id="alt_review")]
    response = client.post(ENDPOINT, json={"filename": "review.json", "content": json.dumps(payload)})
    assert response.status_code == 200
    assert all(not item["registered_operation"] for item in response.json())
    matches = [row for row in client.get("/api/atom-templates").json() if row["operation"] == "local_review"]
    primary, = matches
    assert primary["id"] == "local_review"
    assert [row["id"] for row in primary["variants"]] == ["alt_review"]


PYTHON_EXAMPLE = EXAMPLE.with_name("python-template.py")
EXPORT = "/api/atom-templates/export"


def test_python_registration_never_executes_source_and_exports_the_original(client, tmp_path, monkeypatch):
    marker = tmp_path / "imported"
    content = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n" + PYTHON_EXAMPLE.read_text()
    upload = {"filename": "../arbitrary.py", "content": content}
    check = client.post(ENDPOINT, json={**upload, "preview": True})
    assert check.status_code == 200
    assert check.json()[0]["python_source_sha256"]
    assert not (tmp_path / "atoms").exists()
    assert client.post(ENDPOINT, json=upload).json() == check.json()
    assert client.post(ENDPOINT, json=upload).status_code == 409
    atom_templates.refresh_method_atom_templates(force=True, write_state=False)
    row = next(r for r in client.get("/api/atom-templates").json() if r["id"] == "demo_od_center")
    assert row["flow_atom_blueprint"]["security_status"] == "quarantined"
    assert row["operation_contract"]["execution_route"] == "dedicated_handler"
    assert row["python_source_sha256"] == check.json()[0]["python_source_sha256"]
    assert "Path(" not in json.dumps(row)
    file = client.get(EXPORT, params={"template_id": "demo_od_center"}).json()
    assert file["filename"] == "demo_od_center.py"
    assert file["content"] == content
    assert file["sha256"] == row["python_source_sha256"]
    assert client.get(EXPORT, params={"template_id": "../anything"}).status_code == 404
    assert not list(tmp_path.rglob("*.py"))
    other = tmp_path / "another"
    with monkeypatch.context() as scoped:
        scoped.setattr(atom_templates, "settings", replace(atom_templates.settings, local_atom_dir=other))
        imported = client.post(ENDPOINT, json={"filename": file["filename"], "content": file["content"]})
        assert imported.json() == check.json()
    assert not marker.exists()


def test_registered_python_edit_is_versioned_and_requires_the_latest_hash(client, tmp_path):
    from fnirs_flow.execution.operation_contracts import OperationContext
    from fnirs_flow.execution.operations import create_default_registry
    from fnirs_flow.execution.python_atoms import bind_python_source
    from fnirs_flow.registry.python_atoms import source_path

    code = f"METHOD_ATOM = {DEFINITION!r}\ndef execute(context):\n    return 3\n"
    upload = {"filename": "review.py", "content": code}
    first = client.post(ENDPOINT, json=upload).json()[0]["python_source_sha256"]
    original = atom_templates.create_method_atom_library().create_atom("local_review").model_dump(mode="json")
    change = {**upload, "content": code.replace("return 3", "return 6"),
              "previous_sha256": first, "editing_id": "local_review"}
    assert client.post(ENDPOINT, json={**change, "editing_id": "bandpass_filter"}).status_code == 409
    assert client.post(ENDPOINT, json={**change, "content": code.replace("local_review", "other")}).status_code == 409
    assert client.post(ENDPOINT, json={**change, "preview": True}).status_code == 200
    assert client.get(EXPORT, params={"template_id": "local_review"}).json()["sha256"] == first
    updated = client.post(ENDPOINT, json=change)
    assert updated.status_code == 200
    second = updated.json()[0]["python_source_sha256"]
    assert second != first
    assert client.post(ENDPOINT, json={**change, "content": code}).status_code == 409
    assert client.get(EXPORT, params={"template_id": "local_review"}).json()["sha256"] == second
    current = atom_templates.create_method_atom_library().create_atom("local_review").model_dump(mode="json")
    registry = create_default_registry()

    def run(atom):
        parameters = {"_python_atom": ["local_review", second]}
        bind_python_source(atom, parameters)
        return registry.execute("local_review", OperationContext(None, None, parameters))

    with pytest.raises(ValueError, match="trust"):
        run(original)
    with pytest.raises(ValueError, match="no matching"):
        run({})
    original["security_status"] = current["security_status"] = "trusted"
    assert run(original) == 3
    assert run(current) == 6
    source_path(tmp_path / "atoms", second).write_text(code)
    assert client.get(EXPORT, params={"template_id": "local_review"}).status_code == 422
    with pytest.raises(ValueError, match="checksum"):
        run(current)
    assert run(original) == 3


@pytest.mark.parametrize("body", [
    "def execute(): return 1", "async def execute(ctx): return 1", "def unknown(ctx): return 1",
    "def execute(ctx): return 1\ndef execute(ctx): return 2", "def execute(a, b): pass", "return 2", "",
])
def test_python_editor_rejects_incomplete_or_ambiguous_sources(body, client, tmp_path):
    upload = {"filename": "input.py", "content": f"METHOD_ATOM = {DEFINITION!r}\n{body}", "python_source": True}
    assert client.post(ENDPOINT, json=upload).status_code == 422
    assert not list(tmp_path.rglob("*.src"))


def test_export_json_has_no_installation_paths_or_code_claims(client):
    data = dict(DEFINITION, metadata={"python_source_sha256": "a" * 64})
    assert client.post(ENDPOINT, json={"filename": "review.json", "content": json.dumps(data)}).status_code == 200
    file = client.get(EXPORT, params={"template_id": "local_review"}).json()
    assert file["filename"] == "local_review.json"
    assert "local_atom_file" not in file["content"] and "python_source_sha256" not in file["content"]
    assert json.loads(file["content"])["name"] == "Local review"


def test_draft_execution_runs_in_worker_without_registering_or_mutating_project(client, tmp_path, monkeypatch):
    from fnirs_flow.infrastructure.project_store import ProjectStore

    store = ProjectStore(tmp_path / "projects")
    monkeypatch.setitem(app.state._state, "store_provider", lambda: store)
    project = client.post("/api/projects", json={"name": "Atom trials"}).json()
    base = "/api/projects/" + project["id"]
    endpoint = base + "/atom-templates/test"
    content = PYTHON_EXAMPLE.read_text()
    data = {"content": content.replace("    return raw", "    print('finished')\n    return raw")}
    assert client.post(endpoint, json={**data, "recording": "/tmp/unlinked.snirf"}).status_code == 404
    assert client.post(endpoint, json=data, headers={"Origin": "https://example.org"}).status_code == 403
    result = client.post(endpoint, json=data)
    assert result.status_code == 200, result.text
    assert "2 channels × 600 samples" in result.json()["output_summary"]
    assert result.json()["log"] == "finished\n"
    error = client.post(endpoint, json={"content": content.replace("return raw", "raise ValueError('bad signal')")})
    assert error.status_code == 422 and "bad signal" in error.text and "Line " in error.text
    assert client.get(base).json()["revision"] == project["revision"]
    assert client.get("/api/atom-registry-status").json()["local_templates"] == 0


def test_registered_python_runs_on_tapping_without_module_installation(client, tmp_path):
    from fnirs_flow.application.flow_use_cases import load_example_flow
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.service import ExecutionRequest, ExecutionService
    from fnirs_flow.exporters.package_importer import trust_atom
    from fnirs_flow.flow.serialization import load_canonical_flow

    sample = DATA_ROOT / "Sample/BIDS-NIRS-Tapping-master/sub-01/nirs"
    recording = sample / "sub-01_task-tapping_nirs.snirf"
    if not recording.is_file():
        pytest.skip("Public Tapping recording unavailable.")
    payload = {"filename": "atom.py", "content": PYTHON_EXAMPLE.read_text()}
    response = client.post(ENDPOINT, json=payload)
    assert response.status_code == 200
    flow = load_canonical_flow(load_example_flow("demo_task_glm_real.json"))
    node = atom_templates.create_method_atom_library().create_atom("demo_od_center", atom_id="center")
    flow.flow_atoms.append(node)
    edge = next(e for e in flow.edges if e.source == "filtering" and e.target == "beer_lambert_law")
    flow.edges.append(edge.model_copy(update={"id": "to-center", "target": "center", "target_handle": "input_data"}))
    edge.source, edge.source_handle = "center", "centered_data"
    project = tmp_path / "demo"
    compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), project)
    assert trust_atom(project, "center")["status"] == "trusted"
    # Editing the library must not change the implementation in this compiled workflow.
    updated = client.post(ENDPOINT, json={
        **payload, "previous_sha256": response.json()[0]["python_source_sha256"], "editing_id": "demo_od_center",
        "content": payload["content"].replace("return raw", "raise RuntimeError('wrong version')"),
    })
    assert updated.status_code == 200
    (project / "compiled/data_manifest.json").write_text(json.dumps({"subject_session_runs": [{
        "subject": "01", "task": "tapping", "path": str(recording),
        "events_path": str(sample / "sub-01_task-tapping_events.tsv"),
    }]}))
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(project), attempt_id="python-atom"))
    assert result.successful_runs == 1 and not result.failed_runs
    status = {atom.atom_id: atom.status for atom in result.run_results[0].atom_results}
    assert status["center"] == status["beer_lambert_law"] == "completed"


LOCAL = "/api/atom-templates/local"


def test_edit_and_delete_managed_preset_preserves_siblings_and_rejects_stale_versions(client, tmp_path):
    first = dict(DEFINITION, default_config={"window": 1})
    second = dict(DEFINITION, template_id="other", name="Other review")
    upload = {"filename": "batch.json", "content": json.dumps({"templates": [first, second]})}
    assert client.post(ENDPOINT, json=upload).status_code == 200
    primary = next(row for row in client.get("/api/atom-templates").json() if row["id"] == "local_review")
    assert primary["webui_managed"] and primary["variants"][0]["webui_managed"]
    params = {"template_id": "local_review"}
    sibling = {"template_id": "other"}
    before = client.get(LOCAL, params=params)
    other = client.get(LOCAL, params=sibling)
    assert before.status_code == other.status_code == 200
    assert before.headers["cache-control"] == "no-store"
    headers = {"If-Match": before.headers["etag"]}
    updated = {**before.json(), "name": "Changed review", "default_config": {"window": 2}}
    assert client.put(LOCAL, params=params, json=updated).status_code == 428
    assert client.delete(LOCAL, params=params).status_code == 428
    for invalid in [
        dict(updated, template_id="other"), dict(updated, templates=[updated]),
        dict(updated, implementation="other:run"), dict(updated, metadata={"python_source_sha256": "a" * 64}),
        dict(updated, backend_binding={"backend_id": "unsupported"}),
        dict(updated, ports=DEFINITION["ports"] * 2),
    ]:
        assert client.put(LOCAL, params=params, json=invalid, headers=headers).status_code == 422
    assert client.put(LOCAL, params=params, json=updated, headers=headers).status_code == 204
    current = client.get(LOCAL, params=params)
    assert current.json() == updated
    assert current.headers["etag"] != before.headers["etag"]
    assert client.put(LOCAL, params=params, json=before.json(), headers=headers).status_code == 409
    assert client.delete(LOCAL, params=params, headers=headers).status_code == 409
    assert client.get(LOCAL, params=params).json() == updated
    assert client.get(LOCAL, params=sibling).headers["etag"] == other.headers["etag"]
    assert client.delete(LOCAL, params=params, headers={"If-Match": current.headers["etag"]}).status_code == 204
    assert client.get(LOCAL, params=params).status_code == 404
    assert client.get(LOCAL, params=sibling).json() == other.json()
    assert len(list((tmp_path / "atoms").glob("*.json"))) == 1
    assert client.delete(LOCAL, params=sibling, headers={"If-Match": other.headers["etag"]}).status_code == 204
    assert not list((tmp_path / "atoms").glob("*.json"))
    assert client.post(ENDPOINT, json=upload).status_code == 200
    assert client.delete(LOCAL, params=params, headers=headers).status_code == 409


def test_concurrent_preset_edit_and_delete_use_the_import_lock(client, tmp_path):
    from fnirs_flow.infrastructure.concurrency import try_open_file_lock

    upload = {"filename": "preset.json", "content": json.dumps(DEFINITION)}
    assert client.post(ENDPOINT, json=upload).status_code == 200
    params = {"template_id": "local_review"}
    headers = {"If-Match": client.get(LOCAL, params=params).headers["etag"]}
    updated = dict(DEFINITION, name="Replacement")
    with try_open_file_lock(tmp_path / "atoms" / ".import.lock"):
        assert client.delete(LOCAL, params=params, headers=headers).status_code == 409
        assert client.put(LOCAL, params=params, headers=headers, json=updated).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda name: client.put(
            LOCAL, params=params, headers=headers, json=dict(updated, name=name),
        ), ["First", "Second"]))
    assert sorted(response.status_code for response in responses) == [204, 409]
    assert client.get(LOCAL, params=params).json()["name"] in ("First", "Second")


def test_preset_editor_does_not_manage_bundled_manual_or_executable_templates(client, tmp_path):
    directory = tmp_path / "atoms"
    directory.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"templates": [dict(DEFINITION, template_id="linked")]}))
    (directory / ("atoms-" + "1" * 32 + ".json")).symlink_to(outside)
    manual = directory / "manual.json"
    manual.write_text(json.dumps(dict(DEFINITION, template_id="manual")))
    upload = {"filename": "demo.py", "content": PYTHON_EXAMPLE.read_text()}
    assert client.post(ENDPOINT, json=upload).status_code == 200
    custom = dict(DEFINITION, operation="custom_operation", implementation="my_module:execute")
    assert client.post(ENDPOINT, json={"filename": "module.json", "content": json.dumps(custom)}).status_code == 200
    rows = {r["id"]: r for r in client.get("/api/atom-templates?include_legacy=true").json()}
    for identifier in ("bandpass_filter", "manual", "linked", "demo_od_center", "local_review"):
        params = {"template_id": identifier}
        if identifier in rows:
            assert not rows[identifier]["webui_managed"]
        assert client.get(LOCAL, params=params).status_code == 404
        headers = {"If-Match": '"stale"'}
        assert client.put(LOCAL, params=params, json=DEFINITION, headers=headers).status_code == 404
        assert client.delete(LOCAL, params=params, headers=headers).status_code == 404
    assert manual.is_file() and outside.is_file()


def test_local_declaration_cannot_claim_a_verified_literature_backend(client, tmp_path):
    from fnirs_flow.execution.operations import create_default_registry

    claim = dict(DEFINITION, backend_binding={"backend_id": "cedalion", "operation": "custom"},
                 metadata={"source_atom_id": "ATOM_channel_distance_computation"})
    assert client.post(ENDPOINT, json={"filename": "binding.json", "content": json.dumps(claim)}).status_code == 422
    (tmp_path / "atoms" / "manual.json").write_text(json.dumps(claim))
    spec = create_default_registry().get("local_review")
    assert spec and not spec.handler_factory_for("cedalion")


def test_manifest_distinguishes_versions_of_one_preset_after_edit_and_delete(client, tmp_path):
    from fnirs_flow.compiler.manifests import write_method_atom_manifest
    from fnirs_flow.flow.models import FlowGraph

    preset = json.loads(EXAMPLE.read_text())
    assert client.post(ENDPOINT, json={"filename": "preset.json", "content": json.dumps(preset)}).status_code == 200
    params = {"template_id": preset["template_id"]}

    def node(identifier):
        library = atom_templates.create_method_atom_library()
        return library.create_atom(preset["template_id"], atom_id=identifier)

    original = node("before")
    old = client.get(LOCAL, params=params)
    edited = dict(old.json(), default_config={"l_freq": 0.02})
    assert client.put(LOCAL, params=params, json=edited, headers={"If-Match": old.headers["etag"]}).status_code == 204
    after = node("after")
    duplicate = node("same")
    version = client.get(LOCAL, params=params).headers["etag"]
    assert client.delete(LOCAL, params=params, headers={"If-Match": version}).status_code == 204
    flow = FlowGraph(flow_id="versions", flow_atoms=[original, after, duplicate])
    manifest = json.loads(write_method_atom_manifest(flow, tmp_path).read_text())
    assert manifest["embedded_local_atom_count"] == 2
    for record, threshold in zip(manifest["atoms"], [0.01, 0.02, 0.02], strict=True):
        saved = json.loads((tmp_path / record["embedded_definition"]).read_text())
        assert saved["default_config"]["l_freq"] == threshold
