"""Evidence strength and execution eligibility must not depend on row order."""

import json
import runpy
import sys

import pytest

from fnirs_flow.evidence.store import VersionedEvidenceStore
from fnirs_flow.recommendation import readiness, service
from fnirs_flow.recommendation.appraisal import appraise_evidence
from fnirs_flow.recommendation.calibration import CalibrationMetrics, evaluate_release_gates
from fnirs_flow.recommendation.contracts import (
    DecisionStatus,
    ExecutionFeasibility,
    ExecutionStatus,
    MethodFit,
    SourceMode,
    Tier,
)
from fnirs_flow.recommendation.store import RecommendationStore
from fnirs_flow.recommendation.synthesis import synthesize_evidence
from tests.test_evidence_snapshot_guards import write


def settings():
    return dict(
        scenario="task",
        slot_id="filtering_slot",
        candidates=(MethodFit(candidate_id="A", status="eligible"),),
        syntheses=(),
        appraisals=(),
    )


def test_calibration_fails_independent_of_other_errors():
    report = evaluate_release_gates(CalibrationMetrics(True, -1, 1, 2, 0.89, 0.99, False, scenarios=("task_glm",)))
    assert not report.passed and len(report.failures) == 7
    with pytest.raises(ValueError, match="unknown_claim_type"):
        appraise_evidence(evidence_id="e", claim_type="unknown", values={}, reasons={}, source_locator=None)


def test_execution_belongs_to_the_selected_method():
    a = ExecutionFeasibility(candidate_id="A", status=ExecutionStatus.BLOCKED)
    b = ExecutionFeasibility(candidate_id="B", status=ExecutionStatus.READY)
    options = settings()
    options["candidates"] += (MethodFit(candidate_id="B", status="eligible"),)
    for order in [(b, a), (a, b)]:
        decision = service.build_evidence_decision(**options, evidence_ready=True, execution=order)
        assert (
            decision.decision_status == DecisionStatus.NEEDS_INPUT
            and decision.execution_status == ExecutionStatus.BLOCKED
        )
    with pytest.raises(ValueError):
        service.build_evidence_decision(**options, evidence_ready=True, execution=(a, a))
    options["candidates"] = (MethodFit(candidate_id="A", status="needs_review"),)
    assert (
        service.build_evidence_decision(**options, evidence_ready=True).decision_status == DecisionStatus.NEEDS_REVIEW
    )


def test_snapshot_and_independent_review_are_both_required(tmp_path, monkeypatch):
    store = VersionedEvidenceStore(tmp_path / "store")
    store.append(write())
    manifest = store.publish_snapshot(
        input_sha256="1" * 64,
        slot_id="filtering_slot",
        benchmark_version="v",
        release_gate_passed=True,
        release_metrics_sha256="a" * 64,
    )
    args = dict(
        **settings(),
        snapshot_id=manifest.snapshot_id,
        evidence_store=store,
        independent_fnirs_benchmark=True,
        release_gate_passed=True,
    )

    def make(**kw):
        return service.build_automated_evidence_decision(**{**args, **kw})

    with pytest.raises(ValueError, match="required"):
        make(snapshot_id=" ")
    with pytest.raises(ValueError, match="eligible"):
        make(slot_id="other")
    assert make(release_gate_passed=False).source_mode is SourceMode.SHADOW
    approved = make(evidence_store=store.root)
    assert approved.tier is Tier.ALTERNATIVE and approved.source_mode is SourceMode.AUTOMATED_EVIDENCE
    with pytest.raises(ValueError):
        service.confirm_decision(approved, confirmed_by="  ")
    confirmed = service.confirm_decision(approved, confirmed_by=" reviewer ")
    assert confirmed.supersedes_decision_id == approved.decision_id and confirmed.user_override == "reviewer"
    assert not confirmed.required_user_confirmation and approved.required_user_confirmation
    db = RecommendationStore(tmp_path / "history.jsonl")
    db.save(approved)
    with db.path.open("a") as f:
        f.write("\n")
    db.save(confirmed)
    assert db.all() == [approved, confirmed]
    monkeypatch.setattr(service, "apply_policy", lambda **kw: (Tier.BEST, DecisionStatus.ELIGIBLE))
    assert make().tier is None


def row(name, **kw):
    return {
        **dict(
            evidence_id=name,
            study_id=name,
            admitted="true",
            direction="supports",
            calibrated="true",
            appraisal_complete="true",
            directness_resolved="true",
            precision_resolved="true",
        ),
        **kw,
    }


def test_admission_and_direction_are_deterministic():
    result = synthesize_evidence(
        "c",
        [
            row("a", withdrawn_or_corrected="true"),
            row("b", direction="background_only"),
            row("c", direction="invalid"),
            row("d", withdrawn_or_corrected=" TRUE "),
        ],
    )
    assert not result.evidence_ids
    assert {"withdrawn_or_corrected", "invalid_direction", "background_only"} <= set(result.reasons)
    first = row("a", direction="neutral")
    second = row("b")
    for rows in [[first, second], [second, first]]:
        result = synthesize_evidence("c", rows)
        assert result.direction.value == "neutral" and result.strength.value == "insufficient"


def test_study_and_dataset_overlap_is_transitive():
    rows = [row("a", dataset_id="one"), row("b", dataset_id="one"), row("c", study_id="b"), row("d")]
    result = synthesize_evidence("c", rows + rows)
    assert result.evidence_ids == ("a", "b", "c", "d")
    assert result.independent_study_clusters == (("a", "b", "c"), ("d",))
    assert result.strength.value == "low"
    assert result == synthesize_evidence("c", reversed(rows))
    with pytest.raises(ValueError):
        synthesize_evidence("c", [row("a"), row("a", direction="opposes")])


def test_audit_counts_affected_rows_once(tmp_path, monkeypatch):
    assert not readiness.audit_library(tmp_path).slots
    (tmp_path / "flow_slot_contracts.csv").write_text("slot_id\nempty\n")
    (tmp_path / "method_atoms.csv").write_text("atom_id,target_flow_slot\nA,slot\n")
    actual = tmp_path / "study.txt"
    actual.write_text("study")
    (tmp_path / "sources.csv").write_text(f"source_id,source_path_or_url\ns,{actual}\n")
    (tmp_path / "atom_evidence_links.csv").write_text(
        "link_id,source_id,target_object_id,quote_or_summary,review_verdict,disposition\n"
        "1,,A,,,defer\n2,s,A,text,REJECTED,\n"
    )
    audit = readiness.audit_library(tmp_path)
    empty, slot = sorted(audit.slots, key=lambda s: s.slot_id)
    assert empty.capability == "unsupported" and slot.capability == "fallback_only"
    assert slot.unevaluable_count == 1
    assert {"input_schema", "output_schema", "quote_or_summary"} <= set(slot.missing_fields)
    assert {"recheck_disposition", "replace_rejected_source_or_link"} <= set(slot.repair_backlog)
    assert "missing_source_id" in readiness.normalize_evidence_link({}).reasons
    assert readiness._source_access_status({"source_path_or_url": str(tmp_path)}, library_dir=tmp_path) != "local_file"
    markdown = tmp_path / "md/report.md"
    report = tmp_path / "data/report.json"
    monkeypatch.setattr(sys, "argv", ["readiness", str(tmp_path), "--output", str(report), "--markdown", str(markdown)])
    monkeypatch.delitem(sys.modules, "fnirs_flow.recommendation.readiness", raising=False)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("fnirs_flow.recommendation.readiness", run_name="__main__", alter_sys=True)
    assert exc.value.code == 0 and json.loads(report.read_text()) == audit.model_dump(mode="json")
    assert markdown.read_text() == audit.to_markdown()


def test_unknown_identity_or_calibration_stays_insufficient():
    result = synthesize_evidence("c", [row(""), row("a", calibrated=None)])
    assert result.evidence_ids == ("a",) and "missing_evidence_id" in result.reasons
    assert result.strength.value == "insufficient"


def test_review_dispositions_cannot_close_unverified_changes():
    from fnirs_flow.infrastructure import evidence_review as review

    source = dict(source_id="s", study_id="study", title="Title")
    link = dict.fromkeys(review.REVIEW_FIELDS, "field")
    link.update(
        link_id="new",
        source_id="s",
        study_id="study",
        target_object_type="method_atom",
        target_object_id="A",
        quote_sha256="b" * 64,
        source_sha256="a" * 64,
        extraction_review_status="reviewed",
        review_verdict="CONFIRMED",
        evidence_ref="ref",
        evidence_use="design",
        quote_or_summary="summary",
    )
    link["review_sha256"] = review.review_digest(link, source)
    assert review.review_issue(link, source) is None
    for changes, metadata, expected in [
        (dict(review_verdict="", review_date="", review_sha256=""), source, "review_missing"),
        (dict(review_verdict="YES"), source, "invalid_review_verdict"),
        ({}, None, "review_source_mismatch"),
        ({}, dict(source, source_type="project_definition"), "circular_method_reference"),
        (dict(quote_sha256="bad"), source, "invalid_source_span_hash"),
    ]:
        assert review.review_issue(dict(link, **changes), metadata) == expected
    old = dict(
        link,
        link_id="old",
        review_verdict="PARTIAL",
        disposition="corrected",
        successor_link_id="new",
        disposition_date="2026-12-24",
        disposition_reason="updated",
    )

    def resolved(change, next_change):
        row = dict(old, **change)
        row["review_sha256"] = review.review_digest(row, source)
        successor = dict(link, **next_change)
        row["disposition_sha256"] = review.disposition_digest(row, successor)
        return review.resolved_reviews([row, successor], {"s": source})

    assert resolved({}, {}) == {"old"}
    for changes, successor_change in [
        (dict(target_object_type="other"), {}),
        (dict(disposition_reason=" "), {}),
        (dict(disposition="retired"), {}),
        ({}, dict(source_id="other")),
        ({}, dict(review_verdict="PARTIAL")),
    ]:
        assert not resolved(changes, successor_change)


def test_batch_is_authoritative_when_explicitly_provided():
    from fnirs_flow.execution.scientific_model_handlers import site_diagnostics
    from tests.test_scientific_signal_integrity import call

    result = site_diagnostics(call("site_metadata_extraction", [], site=["a", "b"], batch=["x", "x"]))
    assert result["counts"] == {"x": 2}
