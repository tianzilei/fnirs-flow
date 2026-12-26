"""Recovery receipts must be scoped to the requested project and publication."""

from unittest.mock import Mock

from fastapi.testclient import TestClient

from fnirs_flow.api import app as api
from fnirs_flow.api.routers import packages
from fnirs_flow.exporters import package_importer
from tests.test_api_export import _create_and_compile_flow
from tests.test_api_export import setup_store as setup_store


def test_missing_package_project_returns_not_found(tmp_path):
    client = TestClient(api.app)
    base = "/api/projects/missing/"
    for path in ["bundle", "version-history", "export-package/download?file=a", "export-package?run_id=attempt"]:
        result = client.get(base + path)
        assert result.status_code == 404, (path, result.text)
    for path in [
        "bundle/restore/1?base_revision=2",
        "attempts/run/archive",
        "import-package?package_path=demo",
        "fork",
        "relink-data?data_root=demo",
        "bind-dataset?data_root=demo&dataset_id=x",
    ]:
        reply = client.post(base + path, json={"archived_by": "Owner"})
        assert reply.status_code == 404, (path, reply.text)


def test_read_moving_export_returns_recovery_link(monkeypatch):
    client = TestClient(api.app)
    problem = packages.RunExportError("RUN_PACKAGE_CHANGED", "publication replaced")
    monkeypatch.setattr(packages, "read_formal_run_package", Mock(side_effect=problem))
    reply = client.get("/api/projects/proj/export-package?run_id=run")
    assert reply.status_code == 409
    next_request = reply.json()["detail"]["next_request"]
    assert next_request["method"] == "GET" and "run" in str(next_request)
    assert (
        "next_request"
        not in client.get("/api/projects/proj/export-package?run_id=run&include_history=true").json()["detail"]
    )
    for code in ["RUN_ARCHIVE_INVALID", "RUN_PACKAGE_CHANGED"]:
        error = packages._run_evidence_error(packages.RunExportError(code, "changed"), "archive")
        assert error.status_code == 409 and error.detail["code"] == code


def test_dataset_binding_and_import_root(monkeypatch, tmp_path):
    store = api.get_store()
    client = TestClient(api.app)
    pid = store.create("Unbound").id
    base = f"/api/projects/{pid}/"
    for dataset, status in [("unknown", 404), ("bids-nirs-tapping", 200)]:
        response = client.post(base + "bind-dataset", params=dict(dataset_id=dataset, data_root=str(tmp_path)))
        assert response.status_code == status, response.text
    assert store.get_dataset_binding("bids-nirs-tapping", project_id=pid) == tmp_path
    package = tmp_path / "f.fnirsflow.zip"
    package.touch()
    install = Mock(return_value={"installed": True})
    monkeypatch.setattr(packages, "import_project_package", install)
    response = client.post(base + "import-package", params=dict(package_path=str(package), data_root=str(tmp_path)))
    assert response.json() == dict(installed=True)
    assert install.call_args.kwargs["data_root"] == str(tmp_path)


def test_only_selected_atom_changes_and_errors_roll_back(monkeypatch, tmp_path):
    store = api.get_store()
    client = TestClient(api.app)
    pid = _create_and_compile_flow(client, tmp_path)
    base = f"/api/projects/{pid}/trust-atom/"
    initial = store.get(pid).revision
    assert client.post(base + "missing").status_code == 404
    assert store.get(pid).revision == initial
    flow = store.get_flow(pid)
    key = flow["flow_atoms"][0]["id"]
    reply = client.post(base + key)
    assert reply.status_code == 200, reply.text
    updated = store.get_flow(pid)["flow_atoms"]
    assert updated[0]["metadata"]["trusted_at"] == reply.json()["trusted_at"]
    assert updated[1:] == flow["flow_atoms"][1:]
    monkeypatch.setattr(package_importer, "trust_atom", lambda *_: dict(trusted_at="now"))
    monkeypatch.setattr(store, "get_flow", lambda _: None)
    assert client.post(base + key).status_code == 200
