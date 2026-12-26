"""A stale registry cache or invalid worker reply cannot authorize a replacement."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fnirs_flow.application import atom_imports as atoms
from fnirs_flow.application import atom_trials as trials
from fnirs_flow.flow.atoms import BackendBinding
from fnirs_flow.registry import atom_templates as registry
from tests.test_api_atom_import import DEFINITION


def source(**changes):
    return f"METHOD_ATOM = {dict(DEFINITION, **changes)!r}\ndef execute(context):\n    return 1\n"


def upload(**kw):
    return atoms.AtomImportRequest(filename="review.py", content=source(), **kw)


def test_upload_and_metadata_validation(monkeypatch):
    with pytest.raises(ValueError, match="1,000,000"):
        atoms.parse_upload(upload().model_copy(update=dict(content=" " * 1000001)))
    with pytest.raises(ValueError, match="original"):
        atoms.parse_upload(upload(editing_id="local_review"))
    template = atoms.parse_upload(atoms.AtomImportRequest(filename="a.json", content=json.dumps(DEFINITION)))[0][0]
    for changes, reason in [
        (dict(template_id=" bad"), "template_id"),
        (dict(name=" "), "name"),
        (dict(metadata=dict(evidence_conditions=[])), "object"),
        (dict(ports=[template.ports[0].model_copy(update=dict(name=""))]), "schema"),
    ]:
        with pytest.raises(ValueError, match=reason):
            atoms._validate_template(template.model_copy(update=changes))
    template.backend_binding = BackendBinding(backend_id="mne_nirs")
    saved = atoms._checked_record(template, SimpleNamespace(handler_factory_for=lambda _: object()))
    assert saved["backend_binding"]["backend_id"] == "mne_nirs"
    template.implementation_module = "demo"
    template.implementation_callable = "run"
    monkeypatch.setattr(registry, "create_method_atom_library", lambda: {"local_review": template})
    exported = json.loads(atoms.export_atom_source("local_review").content)
    assert exported["implementation"] == "demo:run" and "implementation_module" not in exported


@pytest.mark.parametrize(
    "batch,error",
    [
        ({}, ValueError),
        ({"templates": []}, FileNotFoundError),
        ({"templates": [DEFINITION, DEFINITION]}, atoms.AtomConflict),
    ],
)
def test_damaged_saved_batch_is_not_editable(tmp_path, monkeypatch, batch, error):
    path = tmp_path / "batch.json"
    path.write_text(json.dumps(batch))
    monkeypatch.setattr(registry, "create_method_atom_library", lambda: {"local_review": object()})
    monkeypatch.setattr(atoms, "managed_preset_path", lambda _: path)
    with pytest.raises(error):
        atoms.read_preset("local_review")
    assert json.loads(path.read_bytes()) == batch


def test_compare_actual_file_inside_lock(monkeypatch, tmp_path):
    with monkeypatch.context() as patch:
        patch.setattr(registry, "settings", replace(registry.settings, local_atom_dir=tmp_path))
        cached = registry.create_method_atom_library()
        cached_routes = atoms.create_default_registry()
        first = atoms.import_atom_declarations(upload())[0]
        edit = upload(editing_id="local_review", previous_sha256=first.python_source_sha256)
        with pytest.raises(atoms.AtomConflict, match="operation"):
            atoms.import_atom_declarations(edit.model_copy(update=dict(content=source(operation="changed"))))
        live = registry.create_method_atom_library()
        target = atoms.registration_path(tmp_path, "local_review")
        old = target.read_bytes()
        patch.setattr(registry, "create_method_atom_library", lambda: cached)
        patch.setattr(atoms, "create_default_registry", lambda: cached_routes)
        with pytest.raises(atoms.AtomConflict, match="already registered"):
            atoms.import_atom_declarations(upload())
        assert target.read_bytes() == old
        patch.setattr(registry, "create_method_atom_library", lambda: live)
        for value in [
            {"templates": []},
            {"templates": [{"metadata": {}}]},
            {"templates": json.loads(old)["templates"] * 2},
            {"templates": [dict(json.loads(old)["templates"][0], template_id="different")]},
        ]:
            target.write_text(json.dumps(value))
            with pytest.raises(atoms.AtomConflict, match="changed"):
                atoms.import_atom_declarations(edit)
            assert json.loads(target.read_bytes()) == value
    registry.refresh_method_atom_templates(write_state=False)


@pytest.mark.parametrize(
    "report,reason", [(None, "valid report"), ([], "valid report"), ({"sha256": "old"}, "version")]
)
def test_worker_reports_require_an_object_and_matching_source(monkeypatch, report, reason):
    def worker(*args, cwd, **kwargs):
        if report is not None:
            (Path(cwd) / "result.json").write_text(json.dumps(report))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(trials.subprocess, "run", Mock(side_effect=worker))
    with pytest.raises(ValueError, match=reason):
        trials.test_python_source(source(), None)
