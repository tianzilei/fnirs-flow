"""Check compiled contrasts against the scientific condition order."""

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from fnirs_flow.compiler import compiler as cc
from fnirs_flow.compiler import manifests
from fnirs_flow.flow.models import FlowGraph, NodePort
from tests.test_atom_agi_project_export import _report_flow
from tests.test_validation_identity_integrity import edge, node

CONFIG = Path(__file__).resolve().parents[1] / "configs"


def demo():
    return json.loads((CONFIG / "demo_task_flow.json").read_text())


def compiled(d, tmp_path):
    return {a.atom_id: a for a in cc.compile_flow(d, tmp_path).execution_dag.atoms}


def contrast(d):
    return next(n for n in d["nodes"] if n["id"] == "estimate_contrast")["config"]


def test_layers_never_include_missing_vertices_or_cycles():
    a, b = node("a"), node("b")
    f = FlowGraph(flow_atoms=[a, b], edges=[edge("missing", "a"), edge("b", "a")])
    assert cc._topological_layers(f) == [["b"], ["a"]]
    f.edges.append(edge("a", "b"))
    with pytest.raises(ValueError, match="Cycle"):
        cc._topological_layers(f)


@pytest.mark.parametrize("adapter", [None, "arbitrary"])
def test_binding_is_not_a_validated_backend_bridge(adapter):
    nodes = [
        NS(atom_id="a", backend_id="cedalion", adapter_id=None),
        NS(atom_id="b", backend_id="mne_nirs", adapter_id=adapter),
    ]
    with pytest.raises(ValueError, match="Cross-backend"):
        cc._validate_cross_backend_edges(nodes, [edge("a", "b")])


def test_duplicate_design_or_project_conditions(tmp_path):
    d = demo()
    design = dict(id="d", type="study_design", category="design", config={"conditions": ["A", "B"]})
    d["nodes"].extend([design, dict(design, id="d2")])
    with pytest.raises(ValueError, match="only one"):
        cc.compile_flow(d, tmp_path)
    d["study_design"]["conditions"] = ["A", "A"]
    for _ in range(2):
        d["nodes"].pop()
        with pytest.raises(ValueError, match="unique nonempty"):
            cc.compile_flow(d, tmp_path)


def test_short_channel_and_filter_aliases(minimal_flow_dict, tmp_path):
    n = minimal_flow_dict["nodes"][1]
    n.update(
        type="short_channel_regression",
        config=dict(short_channel_distance_mm=12, regression_type="linear"),
        required_capabilities=["z", "a"],
        adapter_bindings=[{"definition_id": "unit"}],
    )
    a = compiled(minimal_flow_dict, tmp_path)["node-2"]
    assert a.required_capabilities == ["a", "z"] and a.adapter_id == "unit"
    assert a.parameters["short_channel_threshold"] == 0.012
    assert a.parameter_sources["short_channel_threshold"] == "flow_config:short_channel_distance_mm"
    assert a.parameter_sources["method"] == "flow_config:regression_type"
    n.update(type="filtering", config=dict(method="lowpass"))
    a = compiled(minimal_flow_dict, tmp_path)["node-2"]
    assert a.parameters["filter_type"] == "lowpass"
    assert a.parameter_sources["filter_type"] == "flow_config:method"
    assert a.parameter_sources.get("implementation") != "flow_config:method"
    n["config"] = {"method": "iir"}
    assert compiled(minimal_flow_dict, tmp_path)["node-2"].parameter_sources["implementation"] == "flow_config:method"


@pytest.mark.parametrize(
    "selection,weights",
    [
        ({"name": "tapping_minus_rest", "conditions": ["rest", "tapping"]}, [-1, 1]),
        ({"name": "reverse", "condition": "rest", "baseline": "tapping"}, [-1, 1]),
        ({"name": "tapping_minus_rest"}, [1, -1]),
    ],
)
def test_contrast_derivation_preserves_condition_identity(tmp_path, selection, weights):
    f = demo()
    contrast(f)["contrasts"] = [selection]
    (result,) = compiled(f, tmp_path)["estimate_contrast"].parameters["contrasts"]
    assert result["weights"] == weights


def test_legacy_selections_and_unnamed_regressor_weights(tmp_path):
    f = demo()
    contrast(f)["contrasts"] = ["tapping > rest", {"name": "position", "conditions": [], "weights": [0.0, 1.0, -1.0]}]
    out = compiled(f, tmp_path)["estimate_contrast"].parameters["contrasts"]
    assert out == contrast(f)["contrasts"]


@pytest.mark.parametrize(
    "changes",
    [
        {"conditions": ["tapping", "tapping"]},
        {"conditions": ["tapping", "other"]},
        {"weights": [0, 0]},
        {"weights": [1, True]},
        {"weights": [1, 10**500]},
        {"condition": "typo", "baseline": "rest"},
    ],
)
def test_invalid_contrasts_fail_before_writing_execution_dag(tmp_path, changes):
    f = demo()
    contrast(f)["contrasts"] = [dict(name="tapping_minus_rest", **changes)]
    with pytest.raises(ValueError, match="contrast"):
        cc.compile_flow(f, tmp_path)
    assert not (tmp_path / "compiled/execution_dag.json").exists()


def test_no_processed_hb_project_data_export(tmp_path):
    d = json.loads((CONFIG / "vendor_processed_hb_flow.json").read_text())
    overlay = _report_flow().model_dump(mode="json", by_alias=True, exclude_none=True)
    for key in ["flow_atoms", "edges"]:
        d[key].extend(overlay[key])
    with pytest.raises(ValueError, match="UNSUPPORTED_BRANCH"):
        cc.compile_flow(d, tmp_path)


def test_project_export_must_be_terminal(tmp_path):
    f = _report_flow()
    last = node("end", "empty_marker")
    last.category = f.flow_atoms[1].category
    last.ports = [NodePort(name="y", direction="in", schema="B")]
    f.flow_atoms[-1].ports.append(NodePort(name="x", direction="out", schema="B"))
    f.flow_atoms.append(last)
    f.edges.append(edge("export", "end"))
    with pytest.raises(ValueError, match="TERMINAL"):
        cc.compile_flow(f.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)


def test_only_retire_unchanged_compiler_snapshots(tmp_path):
    folder = tmp_path / "method_atoms"
    folder.mkdir()
    content = b'{"old":true}'
    retired = folder / manifests._definition_filename("old", content)
    edited = folder / manifests._definition_filename("edited", content)
    retired.write_bytes(content)
    edited.write_bytes(b"changed")
    manifests.write_method_atom_manifest(FlowGraph(), tmp_path)
    assert not retired.exists() and edited.read_bytes() == b"changed"


def test_unavailable_registered_template_fails_before_compile(minimal_flow_dict, tmp_path, monkeypatch):
    from fnirs_flow.registry import atom_templates

    minimal_flow_dict["nodes"][0]["template_id"] = "deleted"
    library = NS(get=lambda key: NS(operation="dataset_discovery"), create_atom=lambda *a, **kw: None)
    monkeypatch.setattr(atom_templates, "create_method_atom_library", lambda: library)
    with pytest.raises(ValueError, match="Cannot instantiate"):
        cc.compile_flow(minimal_flow_dict, tmp_path)


def test_inherited_contrast_cannot_silently_drop_a_condition(tmp_path):
    d = demo()
    contrast(d)["contrasts"] = [{"name": "tapping_minus_rest", "conditions": ["rest"]}]
    with pytest.raises(ValueError, match="different set"):
        cc.compile_flow(d, tmp_path)


def test_explicit_filter_type_keeps_config_provenance(tmp_path):
    d = demo()
    config = next(n["config"] for n in d["nodes"] if n["id"] == "filtering")
    config.update(method="lowpass", filter_type="bandpass")
    item = compiled(d, tmp_path)["filtering"]
    assert item.parameter_sources["filter_type"] == "flow_config" and item.parameters["filter_type"] == "bandpass"
