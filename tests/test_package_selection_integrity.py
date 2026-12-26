"""Reject stale snapshot anchors and keep legacy forks independently runnable."""

import json
from copy import deepcopy
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api import app as api
from fnirs_flow.application import (
    package_imports as imports,
)
from fnirs_flow.application import (
    package_use_cases as packages,
)
from fnirs_flow.application import (
    run_exports as runs,
)
from fnirs_flow.application import (
    run_outputs,
)
from fnirs_flow.application.flow_use_cases import compile_project_flow
from fnirs_flow.compiler.matching import flows_match
from tests.test_api_export import _create_and_compile_flow, _save_export_run
from tests.test_api_export import setup_store as setup_store


def legacy(folder, dataset):
    compiled = folder / "compiled"
    compiled.mkdir(parents=True)
    (compiled / "plan.json").write_text('{"name":"Legacy"}')
    (compiled / "execution_dag.json").write_text(
        json.dumps(
            dict(
                atoms=[
                    dict(atom_id="a", atom_type="load", backend_id="mne", operation="read", backend_version_spec="1"),
                    dict(atom_id="b", atom_type="qc", parameters={"threshold": 0.3}),
                ],
                edges=[dict(source="a", target="b")],
            )
        )
    )
    (compiled / "data_manifest.json").write_text(json.dumps(dict(dataset_id=dataset)))


@pytest.mark.parametrize("dataset", ["d", ""])
def test_legacy_import_fork_and_binding(monkeypatch, tmp_path, dataset):
    store = MagicMock()
    store.get.return_value = None
    assert imports.fork_imported_project(store, "p", "copy") is None
    store.get.return_value = object()
    store.get_dataset_binding.return_value = tmp_path
    store.create.return_value.id = "fork"
    store.get_committed_output_dir.return_value = tmp_path / "committed"
    target = tmp_path / "target"
    tx = store.write_transaction.return_value.__enter__.return_value
    tx.output_dir = target

    def stage(source, destination, **kw):
        legacy(destination, dataset)
        return {"relinked": False}

    monkeypatch.setattr(imports, "import_package", stage)
    imports.import_project_package(store, "p", tmp_path / "original.zip")
    expected = json.loads((target / "compiled" / "flow.json").read_text())
    assert expected["flow_atoms"][1]["config"]["threshold"] == 0.3
    assert expected["flow_atoms"][0]["backend_binding"]["version_spec"] == "1"
    monkeypatch.setattr(imports, "fork_package", stage)
    result = imports.fork_imported_project(store, "p", "copy")
    assert result["fork_project_id"] == "fork"
    store.update_flow.assert_called_with("fork", expected)
    if dataset:
        store.bind_dataset.assert_called_once_with(dataset, tmp_path, project_id="fork")
    else:
        store.bind_dataset.assert_not_called()


def test_workspace_snapshot_does_not_match_boolean_and_number(tmp_path, monkeypatch):
    store = api.get_store()
    client = TestClient(api.app)
    pid = _create_and_compile_flow(client, tmp_path)
    current = store.get_flow(pid)
    numeric = deepcopy(current)
    boolean = deepcopy(current)
    numeric["flow_atoms"][0]["config"]["switch"] = 1
    boolean["flow_atoms"][0]["config"]["switch"] = True
    assert not flows_match(numeric, boolean)
    # Compile the numeric value so the workspace has the matching plan, DAG and digests.
    store.update_flow(pid, numeric)
    compile_project_flow(store, pid)
    assert flows_match(store.get_flow(pid), numeric)
    monkeypatch.setattr(
        store,
        "get_project_snapshots",
        lambda _: [
            dict(snapshot_id="old", flow=boolean),
            dict(snapshot_id="exact", flow=numeric),
            dict(snapshot_id="false-match", flow=boolean),
        ],
    )
    monkeypatch.setattr(packages, "_write_project_package", lambda *a, **kw: a[3])
    export = packages._export_workspace_package(store, store.get(pid), None, None, False, None)
    assert export["snapshot_id"] == "exact"


def test_export_excludes_foreign_or_unanchored_attempts(tmp_path):
    store = api.get_store()
    client = TestClient(api.app)
    pid = _create_and_compile_flow(client, tmp_path)
    output = store.get_output_dir(pid)
    path = output / "attempts/demo/job.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(project_id="other", attempt_id="demo")))
    assert packages._read_export_attempts(output, pid) == []
    path.write_text(json.dumps(dict(project_id=pid, attempt_id="demo")))
    with pytest.raises(ValueError, match="anchor"):
        packages._export_workspace_package(store, store.get(pid), None, "demo", False, None)
    for options, message in [
        (dict(run_id="a", attempt_id="b"), "different"),
        (dict(review=packages.ExportPreviewRequest(), include_history=True), "review"),
        (dict(guided_only=True), "formal"),
        (dict(run_id="unknown"), "Unknown"),
    ]:
        with pytest.raises(ValueError, match=message):
            packages.export_project_package(store, pid, **options)
    preview = packages.export_project_package(store, pid, review=packages.ExportPreviewRequest())
    with pytest.raises(ValueError, match="signature"):
        packages.export_project_package(
            store, pid, review=packages.ExportConfirmation(review_id=preview.review_id, archived_by="Owner")
        )


def test_missing_workspace_cannot_export():
    store = MagicMock()
    store.ensure_project_loaded.return_value = False
    assert packages.export_project_package(store, "p") is None
    store.ensure_project_loaded.return_value = True
    store.get.return_value = None
    assert packages.export_project_package(store, "p") is None


def test_legacy_workspace_receipt_still_requires_original_proof(monkeypatch, tmp_path):
    store = api.get_store()
    client = TestClient(api.app)
    pid = _create_and_compile_flow(client, tmp_path)
    snap, run, *_ = _save_export_run(client, store, pid)
    extract = store.extract_committed_project

    def pending(project, root, *a, **kw):
        info = extract(project, root, *a, **kw)
        (root / "outputs" / "attempts" / run / "job.json").unlink()
        return info

    monkeypatch.setattr(store, "extract_committed_project", pending)
    preview = packages.export_project_package(store, pid, run_id=run, review=packages.ExportPreviewRequest(run_id=run))
    assert preview.snapshot_id == snap
    review = packages.ExportConfirmation(run_id=run, review_id=preview.review_id, archived_by="Owner")
    invalid = packages.ExportResult(package_path="out", size_bytes=20, run_id="wrong", verified=True)
    monkeypatch.setattr(packages, "_write_project_package", lambda *a, **kw: invalid)
    with pytest.raises(runs.RunExportError, match="ZIP"):
        packages.export_project_package(store, pid, run_id=run, review=review)
    invalid.run_id = run
    monkeypatch.setattr(runs, "archive_formal_run", lambda *a, **kw: None)
    receipt = packages.export_project_package(store, pid, run_id=run, review=review)
    assert receipt.verified and receipt.archive is None and receipt.archive_error


def test_other_outputs_require_correct_plan_and_checksums(tmp_path):
    dag = dict(atoms=[dict(operation="preprocess")])
    with pytest.raises(ValueError, match="incomplete"):
        run_outputs.other_result_tables({}, dag, dict(data_branch="vendor_processed_hb"), {}, {})
    with pytest.raises(ValueError, match="registered"):
        run_outputs.other_result_tables({}, dag, {}, dict(artifacts=[]), {})
    (tmp_path / "result.csv").write_text("estimate\n1\n")
    with pytest.raises(ValueError, match="mismatched"):
        run_outputs.check_other_results(tmp_path, {"result.csv"}, {"project://outputs/result.csv": "wrong"})
