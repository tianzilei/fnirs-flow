"""Bundle header validation and lossless 1.0 upgrade behavior."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from fnirs_flow.infrastructure.project_bundle import ProjectBundleError, ProjectBundleManager


def _bundle(path: Path, manifest: dict, project_metadata: object | None = None) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("bundle_manifest.json", json.dumps(manifest))
        if project_metadata is not None:
            archive.writestr("project.json", json.dumps(project_metadata))


def test_malformed_header_is_reported_without_crashing(tmp_path):
    base = tmp_path / "store"
    manager = ProjectBundleManager(base)
    _bundle(
        base / "broken.fnirsflow",
        {"schema_version": "1.1.0", "project_id": "broken", "revision": "not-an-int", "files": {}},
        {"id": "broken", "name": "Broken"},
    )

    loaded = manager.load_all()
    assert loaded["broken"]["integrity_status"] == "failed"
    assert "revision" in loaded["broken"]["integrity_error"]


def test_non_object_project_metadata_is_reported_without_crashing(tmp_path):
    base = tmp_path / "store"
    manager = ProjectBundleManager(base)
    _bundle(
        base / "broken.fnirsflow",
        {"schema_version": "1.1.0", "project_id": "broken", "revision": 1, "files": {}},
        [],
    )

    loaded = manager.load_all()
    assert loaded["broken"]["integrity_status"] == "failed"
    assert "JSON object" in loaded["broken"]["integrity_error"]


def test_bundle_one_zero_save_refuses_to_silently_drop_files(tmp_path):
    base = tmp_path / "store"
    manager = ProjectBundleManager(base)
    project_id = "legacy"
    files = {
        "project.json": json.dumps({"id": project_id, "name": "Legacy"}).encode(),
        "outputs/work/intermediate.json": b'{"step": 1}',
    }
    manifest = {
        "schema_version": "1.0.0",
        "project_id": project_id,
        "revision": 1,
        "saved_at": "2026-01-01T00:00:00+00:00",
        "reason": "legacy",
        "files": {
            name: {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
            for name, content in files.items()
        },
    }
    bundle = manager.bundle_path(project_id)
    with zipfile.ZipFile(bundle, "w") as archive:
        archive.writestr("bundle_manifest.json", json.dumps(manifest))
        for name, content in files.items():
            archive.writestr(name, content)

    manager.extract_verified(project_id)
    with pytest.raises(ProjectBundleError, match="cannot preserve"):
        manager.save(project_id, reason="upgrade")

    assert (base / ".workspaces" / project_id / "outputs" / "work" / "intermediate.json").is_file()
    assert manager.read_manifest(bundle)["schema_version"] == "1.0.0"
