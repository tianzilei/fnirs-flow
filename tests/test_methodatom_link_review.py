"""Contract and integrity tests for the 2026-12-19 MethodAtom extraction review."""

import csv
from collections import Counter

import pytest

from fnirs_flow.evidence.migration import _repair_reasons
from fnirs_flow.infrastructure.evidence_review import disposition_digest, resolved_reviews, review_digest
from fnirs_flow.recommendation.readiness import audit_library, normalize_evidence_link
from fnirs_flow.registry.methodatom_library import PACKAGE_LIBRARY_DIR, load_literature_method_atom_templates


@pytest.fixture(scope="module")
def library():
    def read(name):
        with (PACKAGE_LIBRARY_DIR / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    return ([r for r in read("atom_evidence_links.csv") if r["target_object_type"] == "method_atom"],
            {r["source_id"]: r for r in read("sources.csv")})


def test_review_conserves_all_proposals_and_keeps_verdicts_separate(library):
    links, sources = library
    assert len(links) == len({r["link_id"] for r in links}) == len({r["claim_id"] for r in links}) == 1352
    original = [r for r in links if not r["link_id"].startswith("EVLINK_REVIEW_")]
    assert len(original) == 1200
    assert sum(r["review_verdict"] == "CONFIRMED" for r in original) == 445
    assert len({r["source_id"] for r in links}) == 393
    assert Counter(r["review_verdict"] for r in links) == {"REJECTED": 665, "PARTIAL": 90, "CONFIRMED": 597}
    pairs = set()
    for link in links:
        source = sources[link["source_id"]]
        assert link["review_sha256"] == review_digest(link, source)
        assert link["review_reason"] and link["study_id"] == source["study_id"]
        admission = normalize_evidence_link(link, source)
        assert admission.admitted == (link["review_verdict"] == "CONFIRMED")
        assert admission.admitted == (not _repair_reasons(link, source))
        if admission.admitted:
            assert link["source_locator"].startswith("https://")
            assert link["source_span"] and link["quote_sha256"] and link["source_sha256"]
            assert link["direction"] == "neutral"
            assert source["source_type"] != "project_definition"
            pairs.add((link["source_id"], link["target_object_id"]))
        else:
            assert link["direction"] == "background_only"
    assert len(pairs) == 486
    audit = audit_library(PACKAGE_LIBRARY_DIR)
    assert sum(slot.admitted_count for slot in audit.slots) == 597
    assert sum(slot.review_verdict_counts.get("REJECTED", 0) for slot in audit.slots) == 665


def test_changed_or_rejected_link_cannot_be_promoted_by_review_flag(library):
    links, sources = library
    row = next(r for r in links if r["review_verdict"] == "CONFIRMED")
    source = sources[row["source_id"]]
    for change in ({"source_locator": ""}, {"quote_or_summary": "different claim"}, {"direction": "supports"},
                   {"target_object_id": "ATOM_other"}, {"quote_sha256": ""}, {"review_sha256": ""},
                   {"review_verdict": "PARTIAL"}, {"withdrawn_or_corrected": " yes "}):
        assert not normalize_evidence_link({**row, **change}, source).admitted
    assert not normalize_evidence_link(row, {**source, "doi": "wrong"}).admitted
    for verdict in ("REJECTED", "PARTIAL"):
        excluded = next(r for r in links if r["review_verdict"] == verdict)
        assert not normalize_evidence_link({**excluded, "extraction_review_status": "reviewed"},
                                           sources[excluded["source_id"]]).admitted


def test_all_excluded_never_falls_back_to_legacy_reference(tmp_path, library):
    links, _ = library
    excluded = next(r for r in links if r["review_verdict"] == "REJECTED")
    atoms = tmp_path / "method_atoms.csv"
    atoms.write_text("atom_id,operation,domain,evidence_refs\n"
                     f"{excluded['target_object_id']},method,analysis,legacy\n", encoding="utf-8")
    path = tmp_path / "atom_evidence_links.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(excluded))
        writer.writeheader()
        writer.writerow(excluded)
    template, = load_literature_method_atom_templates(atoms, path)
    assert not template.evidence_refs
    assert not template.reference
    assert template.metadata["excluded_evidence_refs"] == [excluded["evidence_ref"]]


def test_method_coverage_and_dispositions(library):
    links, sources = library
    confirmed = [r for r in links if r["review_verdict"] == "CONFIRMED"]
    old = {r["target_object_id"] for r in confirmed if not r["link_id"].startswith("EVLINK_REVIEW_")}
    newly_covered = {
        r["target_object_id"] for r in confirmed if r["link_id"].startswith("EVLINK_REVIEW_A_")
        and sources[r["source_id"]]["content_level"] == "full_text"
    }
    assert len(old) == 52 and len(newly_covered) == 89 and not old & newly_covered
    with (PACKAGE_LIBRARY_DIR / "method_atoms.csv").open(encoding="utf-8-sig", newline="") as f:
        atoms = list(csv.DictReader(f))
    assert {a["atom_id"] for a in atoms} == old | newly_covered
    for atom in atoms:
        refs = {r["evidence_ref"] for r in confirmed if r["target_object_id"] == atom["atom_id"]}
        assert refs and set(atom["evidence_refs"].split("|")) == refs
    closed = resolved_reviews(links, sources)
    assert closed == {r["link_id"] for r in links if r["review_verdict"] in {"PARTIAL", "REJECTED"}}
    assert Counter(r["disposition"] for r in links if r["link_id"] in closed) == {
        "corrected": 30, "replaced": 671, "retired": 54,
    }
    audit = audit_library(PACKAGE_LIBRARY_DIR)
    assert sum(slot.resolved_review_count for slot in audit.slots) == 755


def test_successor_must_be_current_unique_and_about_same_method(library):
    links, sources = library
    old = next(r for r in links if r["disposition"] == "corrected")
    new = next(r for r in links if r["link_id"] == old["successor_link_id"])
    assert resolved_reviews([old, new], sources) == {old["link_id"]}
    assert not resolved_reviews([old], sources)
    assert not resolved_reviews([old, new, new], sources)
    assert not resolved_reviews([{**old, "disposition_reason": "edited"}, new], sources)
    assert not resolved_reviews([old, {**new, "quote_or_summary": "changed"}], sources)
    assert not resolved_reviews([old, {**new, "withdrawn_or_corrected": "true"}], sources)
    other = next(r for r in links if r["review_verdict"] == "CONFIRMED"
                 and r["target_object_id"] != old["target_object_id"])
    wrong = {**old, "disposition": "replaced", "successor_link_id": other["link_id"]}
    wrong["disposition_sha256"] = disposition_digest(wrong, other)
    assert not resolved_reviews([wrong, other], sources)
    assert not normalize_evidence_link({**new, "disposition": "retired"}, sources[new["source_id"]]).admitted
