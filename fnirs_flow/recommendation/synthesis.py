"""Evidence synthesis using study/dataset independence and explicit conflicts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from fnirs_flow.evidence.clustering import ClusterEdge, ClusterRelation, conservative_components

from .contracts import EvidenceDirection, EvidenceStrength, EvidenceSynthesis


def _components(rows: list[dict[str, str | None]]) -> tuple[tuple[str, ...], ...]:
    # A study can span datasets and a dataset can be reused across studies.
    owners: dict[tuple[str, str], str] = {}
    edges = []
    ids = []
    for row in rows:
        eid = str(row["evidence_id"])
        ids.append(eid)
        for field in ("study_id", "dataset_id"):
            key = (row.get(field) or "").strip()
            if key:
                owner = owners.setdefault((field, key), eid)
                if owner != eid:
                    edges.append(ClusterEdge(
                        left_report_id=owner, right_report_id=eid, relation=ClusterRelation.SAME,
                        hard_rule=True, rule_id=field, rule_version="1",
                    ))
    return conservative_components(tuple(ids), tuple(edges))


def synthesize_evidence(
    claim_id: str,
    records: Iterable[Mapping[str, str | None]],
) -> EvidenceSynthesis:
    """Synthesize deterministically; duplicate study/dataset reports count once."""
    rows = sorted((dict(row) for row in records), key=lambda row: str(row.get("evidence_id", "")))
    seen: dict[str, dict[str, str | None]] = {}
    directions: set[str] = set()
    admitted: list[dict[str, str | None]] = []
    exclusion_reasons: set[str] = set()
    for row in rows:
        # Synthesis is fail-closed: only an explicit admission decision may
        # enter the evidence base. Missing admission metadata is not treated
        # as implicitly admitted.
        eid = (row.get("evidence_id") or "").strip()
        if not eid:
            exclusion_reasons.add("missing_evidence_id")
            continue
        if eid in seen:
            if seen[eid] != row:
                raise ValueError(f"Conflicting records for evidence ID {eid}")
            continue
        seen[eid] = row
        if str(row.get("admitted")).strip().lower() not in {"true", "1"}:
            exclusion_reasons.add("not_admitted")
            continue
        if str(row.get("withdrawn_or_corrected") or "").strip().lower() not in {"", "false", "0"}:
            exclusion_reasons.add("withdrawn_or_corrected")
            continue
        if row.get("direction") == EvidenceDirection.BACKGROUND_ONLY.value:
            exclusion_reasons.add("background_only")
            continue
        direction_raw = row.get("direction")
        if direction_raw not in {item.value for item in EvidenceDirection}:
            exclusion_reasons.add("invalid_direction")
            continue
        directions.add(EvidenceDirection(direction_raw).value)
        admitted.append(row)
    if not admitted:
        strength = EvidenceStrength.INSUFFICIENT
        direction = EvidenceDirection.NEUTRAL
    elif EvidenceDirection.SUPPORTS.value in directions and EvidenceDirection.OPPOSES.value in directions:
        strength = EvidenceStrength.CONFLICTING
        direction = EvidenceDirection.NEUTRAL
    else:
        # Report or cluster counts are coverage information, never a proxy for
        # scientific strength.  Until versioned appraisal/directness/
        # imprecision inputs pass calibration, synthesis must abstain.
        required = ("appraisal_complete", "directness_resolved", "precision_resolved")
        complete = len(directions) == 1 and all(
            str(row.get(field)).strip().lower() in {"true", "1"}
            for row in admitted for field in ("calibrated", *required)
        )
        strength = EvidenceStrength.LOW if complete else EvidenceStrength.INSUFFICIENT
        direction = EvidenceDirection(next(iter(directions))) if len(directions) == 1 else EvidenceDirection.NEUTRAL
    return EvidenceSynthesis(
        claim_id=claim_id,
        strength=strength,
        direction=direction,
        evidence_ids=tuple(str(row.get("evidence_id", "")) for row in admitted),
        independent_study_clusters=_components(admitted),
        coverage="known" if admitted else "unknown",
        conflicts=("opposing admitted evidence",) if strength is EvidenceStrength.CONFLICTING else (),
        reasons=tuple(sorted(exclusion_reasons)) + (
            "independence clustered by study/dataset",
            "cluster count does not determine evidence strength",
        ),
    )
