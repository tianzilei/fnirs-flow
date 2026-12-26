"""Validate compatibility APIs and preserve failed reviews as non-executable."""

import json
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from fnirs_flow import settings
from fnirs_flow.ai.draft_generator import generate_draft_flow
from fnirs_flow.compiler.execution_dag import DagNode
from fnirs_flow.domain.artifacts import _sanitize_for_json
from fnirs_flow.flow import research_parameters as research
from fnirs_flow.flow import schemas
from fnirs_flow.flow.migration import write_migration_audit
from fnirs_flow.flow.models import FlowGraph
from fnirs_flow.history.canonical import compute_semantic_flow_id
from fnirs_flow.history.service import HistoryService
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore
from fnirs_flow.recommendation.candidates import build_candidate_scope
from fnirs_flow.registry import (
    evidence_config,
    local_atoms,
    methodatom_library,
    node_library,
    presets,
    python_atoms,
    risk_rules,
    scenarios,
)
from fnirs_flow.reporting.qc_artifacts import iter_recording_qc_files
from fnirs_flow.validation import api, state


def test_tracker_and_schema_compatibility(monkeypatch, tmp_path):
    assert not list(iter_recording_qc_files(tmp_path))
    assert DagNode(atom_id="step", atom_type="filter").node_type == "filter"
    assert _sanitize_for_json(complex(2, 1)) == "(2+1j)"
    monkeypatch.setitem(sys.modules, "jsonschema", None)
    fallback = runpy.run_path(schemas.__file__)
    assert fallback["jsonschema"] is None
    assert fallback["validate_flow_dict"]({"flow_atoms": 5})


def test_bad_limits_do_not_fall_back_to_defaults(monkeypatch):
    monkeypatch.setenv("TRIALS", "5.6")
    for f, args in [(settings._positive_int, (3,)), (settings._optional_positive_int, ())]:
        with pytest.raises(settings.SettingsValidationError, match="integer"):
            f("TRIALS", *args)
    key = sorted(research.STRUCTURED)[0]
    with pytest.raises(ValueError, match="valid JSON"):
        research.typed_parameters({key: "["})


def test_state_transitions_and_untrusted_draft_digest(monkeypatch):
    assert state.validate_execution_transition("queued", "running")
    assert not state.validate_execution_transition("failed", "executed")
    assert state.validate_security_transition("quarantined", "blocked")
    assert not state.validate_security_transition("blocked", "trusted")
    flow = generate_draft_flow("task")
    ai = flow["metadata"]["ai_generation"]
    ai.update(
        base_flow_version="legacy",
        confirmed_parameters=ai["requires_user_confirmation"],
        confirmed_by="Reviewer",
        confirmed_at="2026-12-11T10:00:00Z",
        not_used_for_execution=False,
        confirmed_flow_sha256="a" * 64,
    )
    monkeypatch.setattr(FlowGraph, "ai_confirmation_digest", Mock(side_effect=ValueError("invalid")))
    assert any(r.code == "AI_CONFIRMATION_STALE" for r in api.validate_flow(flow).risks)
    monkeypatch.setattr(api, "load_canonical_flow", Mock(side_effect=ValueError("invalid model")))
    assert any("Flow model parsing failed" in e for e in api.validate_flow(flow).errors)


def test_registered_defaults_cannot_mark_an_invalid_atom_ready(tmp_path):
    record = dict(
        template_id="custom",
        atom_type="filter",
        name="filter",
        category="preprocessing",
        default_config={"readiness_status": "fake"},
    )
    file = tmp_path / "templates.json"
    file.write_text(json.dumps([record, {}]))
    library = node_library.MethodAtomLibrary()
    assert library.load_from_file(file) == 1
    atom = library.create_atom("custom", config_override={"readiness_status": "wrong"})
    assert atom.readiness_status == node_library.ReadinessStatus.NOT_CONFIGURED
    assert atom.metadata["invalid_readiness_status"] == "fake"
    assert "readiness_status" not in atom.config


def test_registry_lookups_retain_unknown_coverage():
    rules = risk_rules.RiskRuleLibrary()
    rule = risk_rules.RiskRule(rule_id="r", name="tests", domain="qc")
    rules.register(rule)
    assert rules.by_domain("qc") == [rule] and rules.by_domain("other") == []
    bank = presets.create_builtin_preset_library()
    first = bank.get(bank.all_ids()[0])
    assert first in bank.by_domain(first.domain)
    registry = scenarios.ScenarioRegistry()
    assert sorted(s.scenario_id for s in registry.all()) == registry.list_ids()
    scope = build_candidate_scope("filter", [{"candidate_id": "z", "known": False}, {"candidate_id": "a"}, {}])
    assert (
        tuple(scope.candidate_ids) == ("a", "z")
        and tuple(scope.unknown_coverage) == ("z",)
        and tuple(scope.known_coverage) == ("a",)
    )


def test_missing_local_evidence_is_not_a_valid_binding(monkeypatch, tmp_path):
    assert local_atoms.default_local_atom_dir() == Path.home() / ".fnirsflow" / "atoms"
    (tmp_path / evidence_config.PRESET_FILENAME).write_text("{")
    with pytest.raises(ValueError, match="Invalid"):
        evidence_config.ConfigManager(tmp_path)
    with pytest.raises(ValueError, match="source version unavailable"):
        python_atoms.read_python_atom(tmp_path, "a" * 64, "filter", "filter")

    def visible(path, *, root):
        path.unlink()
        return True

    monkeypatch.setattr(local_atoms, "is_visible_data_file", visible)
    assert local_atoms.local_atom_library_state(tmp_path)["local_atom_files"] == []
    monkeypatch.setitem(sys.modules, "fnirs_flow.adapters.cedalion_bindings", None)
    get, verified = methodatom_library._cedalion_enrichment.__wrapped__()
    assert get("test") is None and not verified("test")


def test_history_recovers_the_committed_design(tmp_path, monkeypatch):
    flow = {"flow_id": "demo", "flow_atoms": []}
    history = HistoryService(ZipJsonHistoryStore(tmp_path))
    history.initialize(flow)
    assert history.get_current_flow() == flow
    assert compute_semantic_flow_id({"nodes": 0}) != compute_semantic_flow_id({"nodes": 1})
    audit = write_migration_audit(tmp_path / "notes" / "migration.json", {"count": 3})

    def interrupted(source, target):
        os.unlink(source)
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        ZipJsonHistoryStore._write_json(audit, {"count": 4})
    assert json.loads(audit.read_text()) == {"count": 3}
