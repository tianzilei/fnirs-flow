"""Regression tests for compiled identity, legacy packages and transactional project state."""

import asyncio
import json
import os
import zipfile

import pytest

from fnirs_flow.ai.parameter_contract import parameter_context, validate_parameter_patch
from fnirs_flow.api.routers import results
from fnirs_flow.application.execution_use_cases import get_project_status
from fnirs_flow.application.flow_use_cases import assert_compiled_plan_current, compile_project_flow
from fnirs_flow.application.package_imports import import_project_package
from fnirs_flow.application.package_use_cases import export_project_package
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.exporters.package_importer import relink_package_data
from fnirs_flow.exporters.package_verifier import verify_package
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.history.errors import WorktreeDirty
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.package_inputs import write_package_inputs


def _flow(name, bandpass=False, ai=False):
    lib = create_method_atom_library()

    def atom(kind, name):
        return lib.create_atom(kind, atom_id=name, config_override={"readiness_status": "ready"})

    def edge(a, b, c, d):
        return FlowEdge(id=a + "-" + c, source=a, source_handle=b, target=c, target_handle=d)

    atoms = [atom("read_run", "read"), atom("optical_density", "od")]
    edges = [edge("read", "raw_data", "od", "raw_data")]
    if bandpass:
        atoms.append(atom("atom_bandpass_filter", "bpf"))
        edges.append(edge("od", "od_data", "bpf", "input_data"))
    data = FlowGraph(flow_id=name, flow_atoms=atoms, edges=edges).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )
    if ai:
        data.setdefault("metadata", {})["ai_generation"] = {"model": "fixture"}
    return data


def test_compile_uses_saved_template_identity_and_retires_old_confirmation(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Draft").id
    store.update_flow(pid, _flow("prior", ai=True))
    compile_project_flow(store, pid)
    assert (store.get_output_dir(pid) / "compiled" / "parameter_confirmation_record.json").is_file()
    store.update_flow(pid, _flow("current", bandpass=True))
    for _ in range(2):
        compile_project_flow(store, pid)
        assert get_project_status(store, pid).compiled
        assert_compiled_plan_current(store, pid)
    compiled = store.get_output_dir(pid) / "compiled"
    (compiled / "method_atoms").mkdir(exist_ok=True)
    (compiled / "method_atoms/obsolete.json").write_text("{}")
    (compiled / "participant_table.snapshot").write_text("local-only")
    with zipfile.ZipFile(export_project_package(store, pid).package_path) as package:
        assert not any(name.endswith(("participant_table.snapshot", "obsolete.json")) for name in package.namelist())
        assert json.loads(package.read("flow.json"))["flow_id"] == "current"
        assert "parameter_confirmation_record.json" not in package.namelist()


@pytest.mark.parametrize("patch", [{"freqs": [1.5]}, {"freqs": [-1.0]}, {"notch_widths": -1.0}])
def test_invalid_notch_parameters_fail_before_execution(patch):
    template = create_method_atom_library().get("notch_filter")
    current = {"freqs": [50.0, 100.0], "notch_widths": 2.0}
    with pytest.raises(ValueError):
        validate_parameter_patch(
            template.operation, current, parameter_context(template, current), patch, sampling_rate_hz=2.0
        )


def test_legacy_import_restores_flow_and_default_dataset_binding(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    src = tmp_path / "old"
    dest = src / "compiled"
    write_package_inputs(dest)
    (dest / "plan.json").write_text(json.dumps({"flow_id": "legacy"}))
    (dest / "execution_dag.json").write_text(json.dumps({"nodes": []}))
    manifest = {"local_root": "/old", "subject_session_runs": [dict(relative_path="run.snirf", path="/old/run.snirf")]}
    (dest / "data_manifest.json").write_text(json.dumps(manifest))
    path = export_package(src, tmp_path / "legacy.fnirsflow.zip")
    assert verify_package(path).valid
    pid = store.create("Legacy").id
    (tmp_path / "run.snirf").touch()
    result = import_project_package(store, pid, path, data_root=str(tmp_path))
    assert result["relinked"]
    assert store.get_dataset_binding("dataset", project_id=pid)
    assert verify_package(export_project_package(store, pid).package_path).valid


def test_incomplete_export_leaves_no_package(tmp_path):
    src = tmp_path / "compiled"
    write_package_inputs(src)
    (src / "risk_register.json").unlink()
    target = tmp_path / "partial.fnirsflow.zip"
    with pytest.raises(ValueError, match="risk_register.json"):
        export_package(src, target)
    assert not target.exists()


def test_declared_events_must_exist_before_changing_bindings(tmp_path):
    data = tmp_path / "local"
    data.mkdir()
    (data / "run_nirs.snirf").touch()
    manifest = tmp_path / "data_manifest.json"
    run = dict(relative_path="run_nirs.snirf", events_uri="external-data://ds/run_events.tsv")
    original = json.dumps(dict(dataset_id="ds", subject_session_runs=[run]))
    manifest.write_text(original)
    result = relink_package_data(tmp_path, data)
    assert result["missing_paths"] == [str(data.resolve() / "run_events.tsv")]
    assert manifest.read_text() == original
    assert not (tmp_path / "uri_bindings.json").exists()
    (data / "run_events.tsv").touch()
    assert not relink_package_data(tmp_path, data)["missing_paths"]


def test_uncommitted_design_survives_branch_switch_attempt(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("First").id
    store.update_flow(pid, _flow("before"))
    store.initialize_design_history(pid)
    store.create_design_branch(pid, "second")
    store.update_flow(pid, _flow("edited", bandpass=True))
    with pytest.raises(WorktreeDirty):
        store.switch_design_branch(pid, "second")
    assert ProjectStore(tmp_path / "projects").get_flow(pid)["flow_id"] == "edited"


def test_failed_bundle_replace_rolls_back_workspace(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("First").id
    store.update_flow(pid, _flow("before"))
    bundle = store._bundles.bundle_path(pid)
    replace = os.replace

    def fail_replace(src, dst):
        if dst == bundle:
            raise OSError("replace failed")
        return replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_replace)
        with pytest.raises(OSError, match="replace failed"):
            store.update_flow(pid, _flow("after"))
    assert store.get_flow(pid)["flow_id"] == "before"
    store.update_state(pid, testing=True)
    with zipfile.ZipFile(bundle) as archive:
        assert json.loads(archive.read("project.json"))["flow"]["flow_id"] == "before"


def test_imported_project_does_not_expose_prior_channel_results(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Destination").id
    with store.write_transaction(pid, "flow_saved") as tx:
        old = tx.output_dir / "derivatives/channel/priorResult.json"
        old.parent.mkdir(exist_ok=True, parents=True)
        old.write_text('[{"beta": "previous-channel-value"}]')
        tx.commit()
    src = tmp_path / "source"
    write_package_inputs(src)
    (src / "flow.json").write_text(json.dumps(_flow("imported")))
    package = export_package(src, tmp_path / "source.fnirsflow.zip")
    import_project_package(store, pid, package)
    monkeypatch.setattr(results, "_store", lambda: store)
    response = asyncio.run(results.project_results_endpoint(pid, "channel", 10, 20, None))
    assert response["file_count"] == 0
    assert "previous-channel-value" not in str(response)


def test_relink_normalizes_windows_relative_paths_before_checking_files(tmp_path):
    root = tmp_path / "local"
    (root / "sub-01").mkdir(parents=True)
    (root / "sub-01/run_nirs.snirf").touch()
    (root / "sub-01/run_events.tsv").touch()
    run = dict(relative_path=r"sub-01\run_nirs.snirf", events_path=r"sub-01\run_events.tsv")
    manifest = tmp_path / "data_manifest.json"
    manifest.write_text(json.dumps({"subject_session_runs": [run]}))
    assert not relink_package_data(tmp_path, root)["missing_paths"]
    linked = json.loads(manifest.read_text())["subject_session_runs"][0]
    assert linked["relative_path"] == "sub-01/run_nirs.snirf"
    assert linked["events_uri"] == "external-data://dataset/sub-01/run_events.tsv"
