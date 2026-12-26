import csv
import json
from pathlib import Path

import pytest

from fnirs_flow.registry import (
    atom_templates as catalog,
)
from fnirs_flow.registry import (
    local_atoms as local,
)
from fnirs_flow.registry import (
    methodatom_library as source,
)
from fnirs_flow.registry import (
    node_library as nodes,
)
from fnirs_flow.registry import (
    python_atoms as python,
)
from tests.test_api_atom_import import DEFINITION


def template(**values):
    return nodes.MethodAtomTemplate.model_validate({**DEFINITION, **values})


def test_backend_identity_and_executable_config_are_not_descriptive_aliases():
    bound = template(backend_binding={"backend_id": "cedalion", "operation": "read"})
    other = template(template_id="plain")
    assert len(catalog.method_atom_catalog([bound, other])[0]) == 2
    base = template(template_id="optical_density", default_config={"parameters": [False]})
    variant = template(template_id="other", default_config={"parameters": [1]})
    assert len(catalog.method_atom_catalog([base, variant])[0]) == 2
    zero = template(template_id="zero", default_config={"parameters": [0]})
    assert len(catalog.method_atom_catalog([base, zero])[0]) == 2


def test_discovery_rejects_collisions_and_preserves_nested_overrides():
    base = template(default_config={"weights": [1, 2]})
    assert nodes.discover_method_atom_templates({"one": base, "alias": base, "group": [base]}) == [base]
    with pytest.raises(ValueError, match="Duplicate"):
        nodes.discover_method_atom_templates({"one": base, "other": base.model_copy(deep=True)})
    lib = nodes.MethodAtomLibrary()
    lib.register_many([base])
    extra = {"execution_scope": "subject", "contrast": [1, -1]}
    instance = lib.create_atom(base.template_id, config_override=extra)
    assert instance.execution_scope == "subject"
    instance.config["weights"][0] = 20
    extra["contrast"][0] = 99
    assert instance.config["contrast"] == [1, -1]
    assert lib.create_atom(base.template_id).config["weights"] == [1, 2]


@pytest.mark.parametrize(
    "filename,content",
    [
        ("x.py", "other = 1\nMETHOD_ATOM: dict\n"),
        ("x.json", "[0]"),
        ("x.txt", "{}"),
        ("x.json", json.dumps(dict(DEFINITION, implementation="missing"))),
    ],
)
def test_unusable_declarations_do_not_register(filename, content):
    with pytest.raises(ValueError):
        local.parse_local_method_atoms(Path(filename), content)


def test_python_source_version_and_scope_are_bound(tmp_path):
    with pytest.raises(ValueError):
        python.source_path(tmp_path, "bad")
    code = f"METHOD_ATOM={DEFINITION!r}\ndef execute(ctx):\n    return ctx\n"
    for values in [[template(), template(template_id="second")], [template(default_execution_scope="group")]]:
        with pytest.raises(ValueError):
            python.inspect_python_atom(code, values, required=True)
    digest = python.fingerprint(code)
    target = python.source_path(tmp_path, digest)
    target.parent.mkdir()
    target.write_text(code)
    with pytest.raises(ValueError, match="selected"):
        python.read_python_atom(tmp_path, digest, "other", DEFINITION["operation"])
    content, selected = python.read_python_atom(tmp_path, digest, DEFINITION["template_id"], DEFINITION["operation"])
    assert content == code and selected.metadata[python.SOURCE_KEY] == digest


def test_local_refresh_reports_collisions_without_replacing_bundled_atoms(tmp_path, monkeypatch):
    reserved = catalog.HANDWRITTEN_ATOM_TEMPLATES[0]
    (tmp_path / "bad.py").write_text("METHOD_ATOM = object()")
    (tmp_path / "entries.json").write_text(
        json.dumps([DEFINITION, DEFINITION, dict(DEFINITION, template_id=reserved.template_id)])
    )
    for key in ["ALL_ATOM_TEMPLATES", "ALL_METHOD_ATOM_TEMPLATES", "LOCAL_METHOD_ATOM_TEMPLATES"]:
        monkeypatch.setattr(catalog, key, [])
    monkeypatch.setattr(catalog, "_LOCAL_LIBRARY_STATE", None)
    report = catalog.refresh_method_atom_templates(local_atom_dir=str(tmp_path), write_state=False)
    assert report["local_templates"] == 1 and len(report["local_errors"]) == 3
    assert any("bad.py" in msg for msg in report["local_errors"])
    assert [t.name for t in catalog.ALL_ATOM_TEMPLATES if t.template_id == reserved.template_id] == [reserved.name]


def test_unverified_literature_backend_is_experimental(tmp_path, monkeypatch):
    path = tmp_path / "methods.csv"
    links = tmp_path / "links.csv"
    assert source._count_csv_rows(path) == 0 and source.load_literature_method_atom_templates(path, links) == []
    row = dict(
        atom_id="custom",
        parameters="[1, 2]",
        parameter_status="[]",
        input_schema="[]",
        output_schema="{}",
        evidence_refs='"ref"',
        operation="custom_calc",
    )
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, list(row))
        writer.writeheader()
        writer.writerow(row)
    monkeypatch.setattr(source, "_cedalion_enrichment", lambda: (lambda _: "trial", lambda _: False))
    (built,) = source.load_literature_method_atom_templates(path, links)
    assert built.template_id == "atom_custom" and "experimental" in built.tags
    assert "value" not in built.default_config
    assert built.default_readiness_status.value == "needs_attention"
    assert built.evidence_refs == ["ref"]


def test_matching_templates_share_method_and_preserve_reference_ids():
    a = template(template_id="one", evidence_refs=["first"])
    b = template(template_id="two", evidence_refs=["second"])
    visible, aliases, _ = catalog.method_atom_catalog([a, b])
    assert aliases == {"two": "one"} and visible[0].evidence_refs == ["first", "second"]
    assert a.evidence_refs == ["first"]
    for raw in ['["a","b"]', "a| b"]:
        assert source._evidence_refs({"evidence_refs": raw}) == ["a", "b"]
