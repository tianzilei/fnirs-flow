"""A failed package operation or annotation edit cannot imply a saved change."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from fnirs_flow.api.routers import discovery as d
from fnirs_flow.api.routers import packages as p
from fnirs_flow.domain.errors import ProjectBundleError, ProjectLockTimeoutError
from fnirs_flow.infrastructure.project_store import ProjectStore
from tests.test_s_routes import reject


def test_package_operations_separate_bad_input_busy_and_internal_failure(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "store")
    pid = store.create("trial").id
    monkeypatch.setattr(p, "_store", lambda: store)
    monkeypatch.setattr(p, "_resolve_package_path", lambda *_: tmp_path / "package")
    assert p._export_download_url(store, pid, str(tmp_path / "unknown")) is None
    with pytest.raises(HTTPException) as error:
        p.download_export_package_endpoint(pid, "absent.fnirsflow.zip")
    assert error.value.status_code == 404
    for worker, route in [
        ("import_project_package", p.import_package_endpoint),
        ("fork_imported_project", p.fork_project_endpoint),
    ]:
        invoke = Mock(
            side_effect=[
                ProjectLockTimeoutError(pid, 1),
                ValueError("bad input"),
                OSError("busy"),
                RuntimeError("failed"),
            ]
        )
        monkeypatch.setattr(p, worker, invoke)
        with pytest.raises(ProjectLockTimeoutError):
            asyncio.run(route(pid, "new"))
        for code in [400, 500, 500]:
            reject(route(pid, "new"), code)
    monkeypatch.setattr(store, "get_bundle_status", Mock(side_effect=ProjectBundleError("invalid")))
    reject(p.project_bundle_status_endpoint(pid), 409, "PROJECT_BUNDLE_CORRUPT")
    monkeypatch.setattr(store, "restore_bundle_revision", Mock(side_effect=ProjectBundleError("gone")))
    reject(p.restore_project_bundle_endpoint(pid, 2, 3), 404, "PROJECT_REVISION_NOT_FOUND")
    monkeypatch.setattr(p, "export_project_package", Mock(side_effect=OSError("full")))
    reject(p.prepare_export_response(pid, p.ExportRequest()), 500, "EXPORT_FAILED")
    monkeypatch.setattr(p, "resolve_authorized_data_root", lambda *_: tmp_path)
    monkeypatch.setattr(p, "current_settings", lambda: None)
    monkeypatch.setattr(p, "relink_project_package", Mock(side_effect=FileNotFoundError()))
    reject(p.relink_project_data_endpoint(pid, str(tmp_path)), 404)


def test_failed_discovery_preserves_project(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("trial").id
    monkeypatch.setattr(d, "_store", lambda: store)
    monkeypatch.setattr(d, "current_settings", lambda: None)
    monkeypatch.setattr(d, "_EXAMPLE_FLOWS", {"bad": {"path": tmp_path / "bad.json"}})
    monkeypatch.setattr(d, "load_example_flow", Mock(side_effect=OSError()))
    reject(d.get_example_flow_endpoint("bad"), 500)
    worker = NS(discover=Mock(side_effect=[FileNotFoundError(), KeyError(), RuntimeError()]))
    monkeypatch.setattr(d, "_service", lambda: worker)
    for code, name in [(404, "DATA_FOLDER_NOT_FOUND"), (404, "DATASET_NOT_FOUND"), (500, "DATA_DISCOVERY_FAILED")]:
        reject(d.discover_data_endpoint(pid, "project", None, None, None), code, name)
    monkeypatch.setattr(d, "list_project_data_folders", Mock(side_effect=OSError()))
    reject(d.list_project_data_folders_endpoint(pid, ""), 422, "PROJECT_DATA_FOLDER_INVALID")
    assert store.get(pid).revision == 1


def test_recording_annotations_are_scoped_and_optimistically_versioned(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("trial").id
    monkeypatch.setattr(d, "_store", lambda: store)
    monkeypatch.setattr(d, "current_settings", lambda: None)
    name = "valid.snirf"
    (tmp_path / name).write_bytes(b"unreadable")
    manifest = dict(dataset_id="dataset", subject_session_runs=[{"path": "../other.snirf"}, {"path": name}])
    monkeypatch.setattr(d, "load_data_manifest", lambda *_: manifest)
    monkeypatch.setattr(store, "get_dataset_binding", lambda *a, **kw: tmp_path)
    monkeypatch.setattr(d, "resolve_authorized_data_root", lambda *_: tmp_path)
    assert list(d._raw_recording_sources(pid)) == [name]
    monkeypatch.setattr(d, "cluster_recording_channels", Mock(side_effect=ValueError("bad window")))
    reject(d.recording_clusters_endpoint(pid, name, 4, 3, 2), 422)
    uid = uuid4()
    message = d.RecordingAnnotationWrite(channel=2, time_s=1.25, text="event", version=0)
    check = Mock(side_effect=[ValueError("out of range"), None, None])
    monkeypatch.setattr(d, "validate_annotation_location", check)
    with pytest.raises(HTTPException) as error:
        d.save_recording_annotation_endpoint(pid, uid, message, name)
    assert error.value.status_code == 422 and d.recording_annotations_endpoint(pid, name) == []
    saved = d.save_recording_annotation_endpoint(pid, uid, message, name)
    assert saved.version == 1 and saved.id == uid and saved.time_s == 1.25
    with pytest.raises(HTTPException) as conflict:
        d.save_recording_annotation_endpoint(pid, uid, message.model_copy(update={"time_s": 3.0}), name)
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as conflict:
        d.delete_recording_annotation_endpoint(pid, uid, name, 2)
    assert conflict.value.status_code == 409 and d.recording_annotations_endpoint(pid, name) == [saved]
    d.delete_recording_annotation_endpoint(pid, uid, name, 1)
    assert d.recording_annotations_endpoint(pid, name) == []
