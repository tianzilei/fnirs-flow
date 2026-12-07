"""Robustness regressions for local MethodAtom discovery."""

from __future__ import annotations

import json

from fnirs_flow.registry.atom_templates import LOCAL_METHOD_ATOM_TEMPLATES, refresh_method_atom_templates
from fnirs_flow.registry.local_atoms import discover_local_method_atom_templates

GOOD_TEMPLATE = {
    "template_id": "local_demo",
    "name": "Local demo",
    "operation": "filtering",
    "atom_type": "filter",
    "category": "preprocessing",
}


def test_broken_python_file_is_reported_not_raised(tmp_path):
    (tmp_path / "broken.py").write_text("def broken(\n", encoding="utf-8")

    discovery = discover_local_method_atom_templates(tmp_path)

    assert discovery.errors
    assert "broken.py" in discovery.errors[0]


def test_non_mapping_metadata_is_reported_not_raised(tmp_path):
    payload = dict(GOOD_TEMPLATE, metadata=5)
    (tmp_path / "bad.json").write_text(json.dumps(payload), encoding="utf-8")

    discovery = discover_local_method_atom_templates(tmp_path)

    assert discovery.errors


def test_valid_files_survive_a_broken_neighbour(tmp_path):
    (tmp_path / "good.json").write_text(json.dumps(GOOD_TEMPLATE), encoding="utf-8")
    (tmp_path / "broken.py").write_text("def broken(\n", encoding="utf-8")

    discovery = discover_local_method_atom_templates(tmp_path)

    assert [template.template_id for template in discovery.templates] == ["local_demo"]
    assert discovery.errors


def test_refresh_keeps_valid_local_atoms_when_one_file_is_broken(tmp_path):
    (tmp_path / "good.json").write_text(json.dumps(GOOD_TEMPLATE), encoding="utf-8")
    (tmp_path / "broken.py").write_text("def broken(\n", encoding="utf-8")

    try:
        refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path))
        assert "local_demo" in {template.template_id for template in LOCAL_METHOD_ATOM_TEMPLATES}
    finally:
        refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path / "empty"))
