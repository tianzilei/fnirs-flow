"""Exercise review and admission against the real temporary event store."""

import asyncio
import hashlib
import json

import pytest

from fnirs_flow.api.routers import evidence_automation as api


@pytest.fixture(autouse=True)
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_root", lambda: tmp_path)


def expect_status(code, awaitable):
    with pytest.raises(api.HTTPException) as err:
        asyncio.run(awaitable)
    assert err.value.status_code == code
    return err.value.detail


def write(**payload):
    return api.EvidenceObjectWriteRequest(object_id="E", payload=payload)


def positive():
    return dict(
        admitted="TRUE",
        source_valid="1",
        source_locator="p.1",
        claim_id="C",
        target_object_type="atom",
        target_object_id="A",
        study_id="S",
        direction="supports",
        extraction_review_status="reviewed",
        withdrawn_or_corrected="0",
    )


@pytest.mark.parametrize(
    "value,expected", [(None, False), (True, True), (False, False), ("true", True), ("0", False), (" FALSE ", False)]
)
def test_boolean_roundtrip(value, expected):
    p = positive()
    p["admitted"] = value
    asyncio.run(api.admission("E", write(**p), "save", "reviewer"))
    payload = asyncio.run(api.get_admission("E"))["payload"]
    assert payload["admitted"] is expected
    assert payload["source_valid"] is True and payload["withdrawn_or_corrected"] is False
    if not expected:
        assert payload["admission_reason_codes"] == ["not_admitted"]


@pytest.mark.parametrize("bad", ["perhaps", 2, {}, [False]])
def test_invalid_flags(bad):
    detail = expect_status(422, api.admission("E", write(admitted=bad), "k", "reviewer"))
    assert detail["reason_code"] == "invalid_admission_flag"


@pytest.mark.parametrize(
    "change",
    [
        {"claim_id": " "},
        {"source_valid": False},
        {"source_locator": None},
        {"withdrawn_or_corrected": "1"},
        {"direction": "unknown"},
        {"extraction_review_status": "draft"},
    ],
)
def test_invalid_admission_is_not_saved(change):
    request = write(**{**positive(), **change})
    assert expect_status(422, api.admission("E", request, "k", "R"))["blocking_reasons"]
    expect_status(404, api.get_admission("E"))


@pytest.mark.parametrize("method,reader", [(api.admission, api.get_admission), (api.appraisal, api.get_appraisal)])
def test_versioned_write_and_replay(method, reader):
    expect_status(404, reader("E"))
    for path, request, key, actor in (
        ("F", write(), "a", "R"),
        ("E", write(evidence_id="F"), "b", "R"),
        ("E", write(), " ", "R"),
        ("E", write(), "k", " "),
    ):
        expect_status(422, method(path, request, key, actor))
    result = asyncio.run(method("E", write(), "k", "R"))
    assert result == asyncio.run(method("E", write(), "k", "R"))
    expect_status(409, method("E", write(score=3), "k", "R"))
    expect_status(409, method("E", write(), "new", "R"))
    assert asyncio.run(reader("E"))["object_version"] == 1


def test_claim_review_persists_in_schema():
    expect_status(404, api.claim("C"))

    def review(name, key):
        req = api.ClaimReviewRequest(reviewer_id=name, decision="accepted", rationale="Confirmed")
        return api.review_claim("C", req, key, "reviewer")

    expect_status(403, review("other", "k1"))
    expect_status(404, review("reviewer", "k2"))
    stamp = "2026-01-01T00:00:00Z"
    payload = dict(
        claim_id="C",
        evidence_id="E",
        source_id="s",
        source_locator=dict(document_version="1", locator="p.2", content_sha256="d" * 64, extraction_method="manual"),
        normalized_claim="Observed",
        claim_type="comparison",
        direction="neutral",
        target_object_type="atom",
        target_object_id="A",
        study_id="S",
        extraction_method="manual",
        created_by="author",
        extractor_id="author",
        created_at=stamp,
        updated_at=stamp,
    )
    api._store().append(
        api.EvidenceWrite(
            object_type=api.EvidenceObjectType.EVIDENCE_CLAIM,
            object_id="C",
            payload=payload,
            actor_id="author",
            actor_role=api.EvidenceRole.REVIEWER,
            reason_code=api.EvidenceReasonCode.CREATED,
        )
    )
    assert api.claims_queue(None, 5, 0)["count"] == 1 and api.claims_queue("reviewed", 5, 0)["count"] == 0
    req = api.ClaimReviewRequest(reviewer_id=" author ", decision="accepted")
    expect_status(422, api.review_claim("C", req, "k3", "author"))
    asyncio.run(review(" reviewer ", "k4"))
    saved = asyncio.run(api.claim("C"))["payload"]
    assert saved["review_record"]["reviewer_id"] == "reviewer"
    assert saved["review_rationale"] == "Confirmed" and saved["reviewed_by"] == ["reviewer"]
    assert api.claims_queue("reviewed", 5, 0)["count"] == 1


def test_run_trigger_validation():
    expect_status(422, api.reprocess(api.RunRequest(), "k"))
    req = api.RunRequest(options={"trigger": "registered_defect"})
    expect_status(422, api.reprocess(req, " "))
    result = asyncio.run(api.reprocess(req, "x"))
    assert result["dispatch_status"] == "not_configured"


def test_release_metrics_must_match_persisted_benchmark(tmp_path):
    metrics = api.ReleaseMetrics(**dict.fromkeys(api.ReleaseMetrics.model_fields, 0))
    base = dict(slot_id="slot", input_sha256="a" * 64)
    api._verify_gate_attestation(api.SnapshotBuildRequest(**base))
    for change in (dict(independent_fnirs_benchmark=True), dict(release_metrics=metrics)):
        with pytest.raises(ValueError):
            api.SnapshotBuildRequest(**base, **change)
    payload = dict(
        slot_id="slot",
        benchmark_version=None,
        independent_fnirs_benchmark=False,
        distribution_drift=False,
        release_metrics=metrics.model_dump(mode="json"),
    )
    digest = hashlib.sha256(api.canonical_json_bytes(payload)).hexdigest()
    req = api.SnapshotBuildRequest(**base, release_metrics=metrics, gate_attestation_sha256=digest)
    path = tmp_path / "gate_attestations" / (digest + ".json")
    path.parent.mkdir()
    for text in (None, "{", "{}"):
        if text is not None:
            path.write_text(text)
        with pytest.raises(api.HTTPException) as err:
            api._verify_gate_attestation(req)
        assert err.value.status_code == 422
    path.write_text(json.dumps(payload))
    api._verify_gate_attestation(req)
