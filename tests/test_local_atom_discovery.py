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


def test_invalid_edit_purges_stale_local_atom(tmp_path):
    good_path = tmp_path / "good.json"
    good_path.write_text(json.dumps(GOOD_TEMPLATE), encoding="utf-8")
    try:
        refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path))
        from fnirs_flow.registry.atom_templates import ALL_METHOD_ATOM_TEMPLATES

        assert "local_demo" in {template.template_id for template in ALL_METHOD_ATOM_TEMPLATES}

        good_path.write_text("{not valid json", encoding="utf-8")
        state = refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path))

        assert state["local_errors"]
        assert "local_demo" not in {template.template_id for template in ALL_METHOD_ATOM_TEMPLATES}
    finally:
        refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path / "empty"))


LOCAL_TDDR_TEMPLATE = {
    "template_id": "my_tddr",
    "name": "My TDDR",
    "category": "preprocessing",
    "atom_type": "motion_correction",
    "operation": "tddr",
    "default_config": {"method": "tddr"},
    "ports": [
        {"name": "od_data", "direction": "in", "schema": "OpticalDensityData"},
        {"name": "od_corrected", "direction": "out", "schema": "OpticalDensityData"},
    ],
}


def test_local_atom_with_builtin_operation_keeps_its_id(tmp_path):
    """A local override must remain selectable instead of being merged away."""
    (tmp_path / "my_tddr.json").write_text(json.dumps(LOCAL_TDDR_TEMPLATE), encoding="utf-8")

    try:
        state = refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path))
        from fnirs_flow.registry.atom_templates import ALL_METHOD_ATOM_TEMPLATES
        from fnirs_flow.registry.node_library import MethodAtomLibrary

        identifiers = {template.template_id for template in ALL_METHOD_ATOM_TEMPLATES}
        assert "my_tddr" in identifiers
        assert "tddr_motion_correction" in identifiers
        assert "my_tddr" not in state["merged_template_ids"]

        library = MethodAtomLibrary()
        library.register_many(ALL_METHOD_ATOM_TEMPLATES)
        local = library.get("my_tddr")
        assert local is not None
        assert local.origin.value == "imported"
        assert local.operation == "tddr"
        assert library.get("tddr_motion_correction") is not None
    finally:
        refresh_method_atom_templates(force=True, write_state=False, local_atom_dir=str(tmp_path / "empty"))
