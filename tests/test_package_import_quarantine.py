"""Quarantine-coverage regressions for imported packages."""

from __future__ import annotations

import json
import zipfile

from fnirs_flow.exporters.package_importer import import_package


def _write_package(path):
    manifest = {"schema_version": "1.0.0", "profile": "", "files": {"plan.json": {"sha256": ""}}}
    plan = {
        "method_atoms": [{"atom_id": "plan-ok", "operation": "bandpass_filter"}],
        "preprocessing_atoms": [],
        "analysis_atoms": [],
        "output_atoms": [],
    }
    flow = {
        "flow_atoms": [
            {"id": "flow-evil", "operation": "evil_flow_op"},
            {"id": "flow-ok", "operation": "bandpass_filter"},
        ]
    }
    dag = {"atoms": [{"atom_id": "dag-evil", "operation": "evil_dag_op"}]}
    atom_manifest = {"atoms": [{"atom_id": "manifest-evil", "operation": "evil_manifest_op"}]}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("plan.json", json.dumps(plan))
        archive.writestr("flow.json", json.dumps(flow))
        archive.writestr("execution_dag.json", json.dumps(dag))
        archive.writestr("method_atom_manifest.json", json.dumps(atom_manifest))


def test_custom_atoms_in_flow_and_dag_are_quarantined(tmp_path):
    package = tmp_path / "custom.fnirsflow.zip"
    _write_package(package)

    result = import_package(package, tmp_path / "imported")

    assert result["quarantined_atoms"] == [
        "dag-evil",
        "flow-evil",
        "manifest-evil",
    ]
    dag = json.loads((tmp_path / "imported" / "execution_dag.json").read_text(encoding="utf-8"))
    assert dag["atoms"][0]["security_status"] == "quarantined"
    flow = json.loads((tmp_path / "imported" / "flow.json").read_text(encoding="utf-8"))
    statuses = {atom["id"]: atom.get("security_status") for atom in flow["flow_atoms"]}
    assert statuses == {"flow-evil": "quarantined", "flow-ok": None}


def test_invalid_json_member_fails_before_writing_anything(tmp_path):
    import pytest

    package = tmp_path / "broken-json.fnirsflow.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"schema_version": "1.0.0"}))
        archive.writestr("plan.json", json.dumps({"method_atoms": []}))
        archive.writestr("execution_dag.json", "{not json")
    destination = tmp_path / "imported"

    with pytest.raises(ValueError, match="execution_dag.json"):
        import_package(package, destination)

    assert not (destination / "plan.json").exists()
    assert not (destination / "import_metadata.json").exists()


def test_failed_import_leaves_destination_untouched_and_cleans_staging(tmp_path, monkeypatch):
    import pytest

    from fnirs_flow.exporters import package_importer

    package = tmp_path / "cleanup.fnirsflow.zip"
    _write_package(package)
    destination = tmp_path / "imported"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep", encoding="utf-8")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("quarantine failed")

    monkeypatch.setattr(package_importer, "_quarantine_imported_atoms", _boom)

    with pytest.raises(RuntimeError, match="quarantine failed"):
        package_importer.import_package(package, destination)

    assert (destination / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not (destination / "plan.json").exists()
    assert list(tmp_path.glob(".imported.import-*")) == []
