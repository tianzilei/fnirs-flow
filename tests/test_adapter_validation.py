"""Tests for adapter compatibility validation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.flow.models import (
    AdapterDefinition,
    FlowEdge,
    FlowGraph,
    FlowNode,
    NodeCategory,
    NodePort,
)
from fnirs_flow.validation.adapters import validate_adapters
from fnirs_flow.validation.api import validate_flow
from fnirs_flow.validation.graph import validate_atom_slot_contracts


class TestAdapterValidation:
    def _make_flow(self, source_schema, target_schema, adapter_id=None, registry=None):
        return FlowGraph(
            flow_atoms=[
                FlowNode(
                    id="src",
                    atom_type="a",
                    category=NodeCategory.DATA,
                    ports=[NodePort(name="out", direction="out", schema=source_schema)],
                ),
                FlowNode(
                    id="tgt",
                    atom_type="b",
                    category=NodeCategory.DATA,
                    ports=[NodePort(name="in", direction="in", schema=target_schema)],
                ),
            ],
            edges=[
                FlowEdge(
                    id="e1",
                    source="src",
                    target="tgt",
                    source_handle="out",
                    target_handle="in",
                    adapter_id=adapter_id,
                ),
            ],
            adapter_registry=registry or [],
        )

    def test_matching_schemas_no_risk(self):
        flow = self._make_flow("X", "X")
        risks = validate_adapters(flow)
        assert len(risks) == 0

    def test_missing_adapter_fatal(self):
        flow = self._make_flow("A", "B", adapter_id="missing-adapter")
        risks = validate_adapters(flow)
        assert any("not found" in r.message for r in risks)
        assert any(r.severity == "fatal" for r in risks)

    def test_adapter_type_mismatch(self):
        registry = [AdapterDefinition(adapter_id="ad1", name="AD1", source_type="A", target_type="C")]
        flow = self._make_flow("A", "B", adapter_id="ad1", registry=registry)
        risks = validate_adapters(flow)
        assert any("type mismatch" in r.message for r in risks)

    def test_auto_resolve_single_adapter(self):
        registry = [AdapterDefinition(adapter_id="ad1", name="AD1", source_type="A", target_type="B")]
        flow = self._make_flow("A", "B", registry=registry)
        risks = validate_adapters(flow)
        assert any("Auto-resolved" in r.message for r in risks)

    def test_ambiguous_adapters(self):
        registry = [
            AdapterDefinition(adapter_id="ad1", name="AD1", source_type="A", target_type="B"),
            AdapterDefinition(adapter_id="ad2", name="AD2", source_type="A", target_type="B"),
        ]
        flow = self._make_flow("A", "B", registry=registry)
        risks = validate_adapters(flow)
        assert any("Multiple adapter" in r.message for r in risks)

    def test_no_adapter_no_match_fatal(self):
        flow = self._make_flow("A", "B")
        risks = validate_adapters(flow)
        assert any("No adapter found" in r.message for r in risks)
        assert any(r.severity == "fatal" for r in risks)


    def test_slot_risk_requires_unique_compatible_adapter(self):
        registry = [AdapterDefinition(adapter_id="a", name="A", source_type="X", target_type="Y")]
        for adapter, expected in [(None, False), ("a", False), ("unknown", True)]:
            flow = self._make_flow("X", "Y", adapter_id=adapter, registry=registry)
            assert bool(validate_atom_slot_contracts(flow)) == expected
        assert validate_atom_slot_contracts(self._make_flow("X", "Y"))
        registry.append(AdapterDefinition(adapter_id="b", name="B", source_type="X", target_type="Y"))
        assert validate_atom_slot_contracts(self._make_flow("X", "Y", registry=registry))


@pytest.mark.parametrize("name", ["demo_resting_state_flow", "demo_ml_validation_flow"])
def test_demo_adapter_validation(name, tmp_path):
    demo = json.loads((Path(__file__).parents[1] / "configs" / f"{name}.json").read_text())
    result = validate_flow(demo)
    assert not result.errors
    assert not [risk for risk in result.risks if risk.severity in ("high", "fatal")]
    assert any(risk.code == "ADAPTER_AUTO_RESOLVED" for risk in result.risks)
    compile_flow(demo, tmp_path)
