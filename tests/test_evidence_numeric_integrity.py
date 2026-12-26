"""Admission requires a reproducible numeric token, its unit, and matching verification receipts."""

from datetime import datetime, timezone

import pytest

from fnirs_flow.evidence import document_pipeline as doc
from fnirs_flow.evidence import segment_ledger as ledger
from fnirs_flow.evidence.consensus import AdmissionOutcome, decide_consensus
from fnirs_flow.evidence.deterministic_verifier import verify_proposal
from fnirs_flow.evidence.extraction_proposals import (
    ExtractionProposal,
    ExtractorLane,
    NumericValue,
    TargetType,
    validate_extractor_independence,
)
from fnirs_flow.evidence.routing import RoutedObjectType, route_proposal
from fnirs_flow.evidence.semantic_verifier import EvidenceSpan, SemanticVerdict, SemanticVerificationResult
from tests.test_automated_evidence_system import TEXT, _proposal, _segment


def proposals():
    return _proposal(ExtractorLane.A, "Alpha", "a"), _proposal(ExtractorLane.B, "Beta", "b")


def check(p, segment, text):
    return verify_proposal(
        p,
        segment,
        text,
        verification_run_id="verify-" + p.proposal_id,
        verifier_version="1",
        valid_target_ids={p.target_id},
    )


@pytest.mark.parametrize(
    "raw,value,unit,accepted",
    [
        ("5e-3 Hz", 0.005, "Hz", True),
        ("5e-3 Hz", 5, "Hz", False),
        ("5E+2 Hz", 500, "Hz", True),
        (".50 Hz", 0.5, "Hz", True),
        (".50 Hz", 50, "Hz", False),
        ("1e-14 Hz", 0, "Hz", False),
        ("0.00000000000001 Hz", 0, "Hz", False),
        ("1e-400 Hz", 0, "Hz", False),
        ("1e309 Hz", 1, "Hz", False),
        ("1,024 Hz", 1024, "Hz", True),
        ("0,5 Hz", 5, "Hz", False),
        ("10 ms", 10, "s", False),
        ("10 ms", 10, "ms", True),
        ("10 MHz", 10, "mHz", False),
        ("10 mHz", 10, "mHz", True),
        ("1-2 Hz", 1, "Hz", False),
        ("5", 5, "Hz", False),
        ("Hz", 0, "Hz", False),
        ("0.5 Hz", 0.5, "mm", False),
    ],
)
def test_numeric_token_must_round_trip_without_unit_or_magnitude_drift(raw, value, unit, accepted):
    text = f"The parameter is {raw}."
    loc = ledger.SegmentLocator(document_version="v1", page=1, char_start=0, char_end=len(text))
    segment = ledger.make_segment(
        source_version_id="sv1", kind=ledger.SegmentKind.PARAGRAPH, raw_text=text, locator=loc, parser_version="p"
    )
    a, _ = proposals()
    p = a.model_copy(
        update=dict(
            quote=text,
            locator=loc,
            segment_id=segment.segment_id,
            object=raw,
            numeric=NumericValue(raw=raw, value=value, unit=unit),
        )
    )
    assert check(p, segment, text).passed is accepted


@pytest.mark.parametrize(
    "extra", [{"value": float("inf")}, {"value": True}, {"lower": 2, "upper": 1}, {"uncertainty": -1}]
)
def test_invalid_numeric_descriptor(extra):
    with pytest.raises(ValueError):
        NumericValue(raw="1 Hz", unit="Hz", **extra)


def test_ocr_and_substrings_do_not_supply_a_different_number():
    a, _ = proposals()
    low = ledger.DocumentSegment.model_validate(
        dict(
            _segment().model_dump(),
            ocr_page_image_sha256="1" * 64,
            ocr_engine_version="v",
            ocr_min_character_confidence=0.75,
        )
    )
    assert not check(a, low, TEXT).passed
    assert check(a.model_copy(update={"numeric": None}), _segment(), TEXT).passed
    part = a.model_copy(update={"numeric": NumericValue(raw="5 Hz", value=5, unit="Hz")})
    assert not check(part, _segment(), TEXT).passed


def test_source_integrity_and_transition_provenance():
    now = datetime.now(timezone.utc)
    data = dict(
        source_id="source",
        source_version_id="v1",
        content_level=doc.ContentLevel.FULL_TEXT,
        acquired_at=now,
        parser_version="p",
    )
    for bad in [None, "short"]:
        with pytest.raises(ValueError):
            doc.SourceVersion(**data, raw_sha256=bad)
    assert doc.SourceVersion(**data, raw_sha256="a" * 64).synthesis_eligible
    event = dict(
        object_id="src",
        old_state=doc.PipelineState.DISCOVERED,
        new_state=doc.PipelineState.QUARANTINED,
        reason_code="unavailable",
        input_sha256="a" * 64,
        execution_version="1",
        occurred_at=now,
    )
    with pytest.raises(ValueError, match="SHA-256"):
        doc.StateTransition(**event, output_sha256="short")
    t = doc.StateTransition(**event, output_sha256="b" * 64)
    doc.validate_transition(t.old_state, t.new_state)
    with pytest.raises(ValueError, match="transition"):
        doc.validate_transition(doc.PipelineState.INVALIDATED, t.old_state)


def test_text_and_location_must_match_exactly():
    seg = _segment()
    for loc in [dict(char_start=2, char_end=1, page=1), dict(char_start=0, char_end=1)]:
        with pytest.raises(ValueError):
            ledger.SegmentLocator(document_version="v", **loc)
    for change in [dict(kind=ledger.SegmentKind.TABLE_CELL), dict(ocr_engine_version="v")]:
        with pytest.raises(ValueError):
            ledger.DocumentSegment.model_validate(dict(seg.model_dump(), **change))
    for text, change in [
        (TEXT + "x", {"normalized_text": "other"}),
        ("changed", {}),
        (TEXT.replace("0.5", "0.6"), {}),
        (TEXT, {"locator": seg.locator.model_copy(update={"char_end": len(TEXT) + 1})}),
    ]:
        with pytest.raises(ValueError):
            ledger.replay_locator(text, seg.model_copy(update=change))
    with pytest.raises(ValueError):
        EvidenceSpan(segment_id="ref", char_start=1, char_end=1)


def test_independent_lanes_and_anchoring():
    a, b = proposals()
    for other in [
        a,
        b.model_copy(update={"model_family": "Alpha"}),
        b.model_copy(update={"segment_id": "other"}),
        b.model_copy(update={"model_family": "alpha"}),
        b.model_copy(update={"proposal_id": "a"}),
    ]:
        with pytest.raises(ValueError):
            validate_extractor_independence(a, other)
    with pytest.raises(ValueError, match="external_knowledge"):
        ExtractionProposal.model_validate(dict(a.model_dump(), external_knowledge={"guess": "value"}))


@pytest.mark.parametrize(
    "reason",
    [
        "swapped",
        "receipt",
        "span",
        "empty",
        "failed",
        "source",
        "cluster",
        "semantic",
        "family",
        "changed",
        "qualifiers",
        "verdict",
    ],
)
def test_unbound_verification_never_admits_a_claim(reason):
    a, b = proposals()
    seg = _segment()
    da, db = check(a, seg, TEXT), check(b, seg, TEXT)
    span = EvidenceSpan(segment_id=a.segment_id, char_start=0, char_end=len(TEXT))
    semantic = SemanticVerificationResult(
        verification_run_id="sv",
        proposal_id="a",
        verifier_model_family="gamma",
        verifier_model_version="1",
        prompt_sha256="a" * 64,
        verdict=SemanticVerdict.ENTAILED,
        evidence_spans=(span,),
        checks={"quote_entails_normalized_claim": SemanticVerdict.ENTAILED},
    )
    if reason == "swapped":
        da, db = db, da
    elif reason == "receipt":
        da = da.model_copy(update={"checks": ()})
    elif reason == "qualifiers":
        b = b.model_copy(update={"qualifiers": {"stage": "unrelated"}})
        db = check(b, seg, TEXT)
    elif reason == "changed":
        a, b = (p.model_copy(update={"object": "unverified"}) for p in [a, b])
    else:
        changes = {
            "span": dict(evidence_spans=()),
            "empty": dict(checks={}),
            "failed": dict(checks={"units": SemanticVerdict.INSUFFICIENT}),
            "semantic": dict(proposal_id="different"),
            "family": dict(verifier_model_family="Alpha"),
            "verdict": dict(verdict=SemanticVerdict.CONTRADICTED),
        }
        semantic = semantic.model_copy(update=changes.get(reason, {}))
    result = decide_consensus(
        a,
        b,
        da,
        db,
        semantic,
        admission_run_id="admission",
        segment_length=len(TEXT),
        source_active=reason != "source",
        cluster_blocked=reason == "cluster",
    )
    assert result.outcome == AdmissionOutcome.QUARANTINED and result.claim_fingerprint is None


def test_explicit_candidate_routes():
    a, _ = proposals()

    def route(target, claim):
        p = a.model_copy(update={"target_type": target, "claim_type": claim, "numeric": None})
        return route_proposal(p, claim_id="id", candidate_id="candidate")

    for name, expected in [
        ("adapter_definition", RoutedObjectType.ADAPTER_DEFINITION),
        ("flow_template", RoutedObjectType.FLOW_TEMPLATE),
    ]:
        assert route(TargetType.REPRODUCIBILITY_ARTIFACT, name).object_type == expected
    for target in [TargetType.REPRODUCIBILITY_ARTIFACT, TargetType.PARAMETER_CANDIDATE]:
        with pytest.raises(ValueError):
            route(target, "unknown")
    assert route(TargetType.METHOD_ATOM, "atom").payload["execution"] == "unavailable"
