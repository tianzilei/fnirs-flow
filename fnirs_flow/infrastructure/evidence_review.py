"""Source-bound review records for MethodAtom literature links.

A confirmed extraction documents a narrowly scoped observation. It does not
establish comparative superiority or authorize a runtime parameter.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

REVIEW_FIELDS = (
    "claim_id", "claim_type", "study_id", "source_locator", "direction",
    "extraction_review_status", "review_verdict", "review_reason", "review_date",
    "source_sha256", "source_span", "quote_sha256",
)
DISPOSITION_FIELDS = ("disposition", "successor_link_id", "disposition_reason", "disposition_date")
_BINDINGS = ("link_id", "evidence_ref", "target_object_type", "target_object_id", "source_id",
             "evidence_use", "quote_or_summary", *REVIEW_FIELDS)
_SOURCE = ("source_id", "study_id", "title", "year", "doi", "pmid", "pmcid", "source_path_or_url")


def review_digest(link: dict[str, str], source: dict[str, str]) -> str:
    """Detect stale reviews after an edit to a claim, binding or source."""
    fields = [[link.get(k) or "" for k in _BINDINGS], [source.get(k) or "" for k in _SOURCE]]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def review_issue(link: dict[str, str], source: dict[str, str] | None) -> str | None:
    """Return the reason a reviewed link must be withheld, preserving legacy input support."""
    if (link.get("withdrawn_or_corrected") or "").strip().lower() in {"true", "yes", "1"}:
        return "withdrawn_or_corrected"
    if link.get("disposition") or link.get("disposition_sha256"):
        # A successor never lends its approval back to the obsolete claim.
        return "superseded_or_retired"
    if not (link.get("review_verdict") or link.get("review_sha256") or link.get("review_date")):
        if link.get("target_object_type") == "method_atom" and "review_verdict" in link:
            return "review_missing"
        return None
    verdict = link.get("review_verdict")
    if verdict in {"REJECTED", "PARTIAL", "BLOCKED"}:
        return f"review_{verdict.lower()}"
    if verdict != "CONFIRMED" or link.get("extraction_review_status") != "reviewed":
        return "invalid_review_verdict"
    if not source or source.get("source_id") != link.get("source_id") or source.get("study_id") != link.get("study_id"):
        return "review_source_mismatch"
    if source.get("source_type") == "project_definition":
        return "circular_method_reference"
    if not all((link.get(key) or "").strip() for key in _BINDINGS):
        return "incomplete_review"
    if not all(re.fullmatch("[0-9a-f]{64}", link[key]) for key in ("quote_sha256", "source_sha256")):
        return "invalid_source_span_hash"
    if link.get("review_sha256") != review_digest(link, source):
        return "stale_review"
    return None


def disposition_digest(link: dict[str, str], successor: dict[str, str] | None) -> str:
    """Bind a closure to both review versions and to the stated decision."""
    fields = [link.get(k, "") for k in ("review_sha256", *DISPOSITION_FIELDS)]
    fields.append((successor or {}).get("review_sha256", ""))
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def resolved_reviews(links: list[dict[str, str]], sources: dict[str, dict[str, str]]) -> set[str]:
    """Recognize closed items only while their original and successor bindings hold."""
    counts = Counter(r.get("link_id") for r in links)
    unique = {r["link_id"]: r for r in links if r.get("link_id") and counts[r["link_id"]] == 1}
    closed = set()
    for key, row in unique.items():
        decision = row.get("disposition")
        if decision not in {"corrected", "replaced", "retired"}:
            continue
        if row.get("target_object_type") != "method_atom" or row.get("review_verdict") not in {"PARTIAL", "REJECTED"}:
            continue
        source = sources.get(row.get("source_id", ""))
        if not source or row.get("review_sha256") != review_digest(row, source):
            continue
        if not row.get("disposition_date") or not (row.get("disposition_reason") or "").strip():
            continue
        successor_id = row.get("successor_link_id")
        successor = unique.get(successor_id or "")
        if decision == "retired":
            if successor_id:
                continue
        else:
            if not successor or successor.get("target_object_type") != "method_atom":
                continue
            if successor.get("target_object_id") != row.get("target_object_id"):
                continue
            if decision == "corrected" and row.get("source_id") != successor.get("source_id"):
                continue
            if successor.get("review_verdict") != "CONFIRMED":
                continue
            if review_issue(successor, sources.get(successor.get("source_id", ""))):
                continue
        if row.get("disposition_sha256") == disposition_digest(row, successor):
            closed.add(key)
    return closed
