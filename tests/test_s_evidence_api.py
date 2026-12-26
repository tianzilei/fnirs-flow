"""Audit evidence writes, snapshot transitions and permission failures against isolated storage."""

import asyncio
from unittest.mock import Mock

import pytest

from fnirs_flow.api.routers import evidence_automation as api
from tests.test_evidence_result_integrity import expect_status, write
from tests.test_evidence_store_v2 import _source_payload


@pytest.fixture(autouse=True)
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_root", lambda: tmp_path)


def test_recorded_requests_are_not_dispatched_by_default():
    for action in (api.harvest, api.verify):
        result = asyncio.run(action(api.RunRequest(), "same"))
        assert result["dispatch_status"] == "not_configured"
        assert result == asyncio.run(action(api.RunRequest(), "same"))


@pytest.mark.parametrize(
    "create,read,payload",
    [
        (api.create_source, api.sources, _source_payload("E")),
        (api.create_cluster, api.clusters, dict(cluster_id="E")),
        (api.create_synthesis, api.syntheses, dict(synthesis_id="E")),
    ],
)
def test_creation_and_optimistic_versions(create, read, payload):
    initial = asyncio.run(create(write(**payload), "first", "reviewer"))
    assert initial == asyncio.run(create(write(**payload), "first", "reviewer"))
    assert expect_status(409, create(write(**payload), "second", "reviewer"))["reason_code"] == "version_conflict"
    report = read(limit=2, offset=0, **({"source_id": "E"} if read is api.sources else {}))
    assert report["count"] == 1 and report["items"][0]["object_id"] == "E"
    assert report["items"][0]["object_version"] == 1


def test_permission_failure_does_not_mutate_materialized_results(monkeypatch):
    store = api._store()
    monkeypatch.setattr(api, "_store", lambda: store)
    monkeypatch.setattr(store, "append", Mock(side_effect=PermissionError("denied")))
    for invoke in [
        api.create_source(write(**_source_payload("E")), "a", "R"),
        api.admission("E", write(), "b", "R"),
        api.appraisal("E", write(), "c", "R"),
    ]:
        assert expect_status(403, invoke)["reason_code"] == "permission_denied"
    assert not store.materialize()


def test_concurrent_claim_review_preserves_revision(monkeypatch):
    store = Mock()
    store.materialize.return_value = [
        dict(
            object_id="C",
            object_version=8,
            object_type=api.EvidenceObjectType.EVIDENCE_CLAIM.value,
            deleted=False,
            payload=dict(extractor_id="different"),
        )
    ]
    store.append.side_effect = ValueError("changed")
    monkeypatch.setattr(api, "_store", lambda: store)
    review = api.ClaimReviewRequest(reviewer_id="owner", decision="accepted")
    assert expect_status(409, api.review_claim("C", review, "attempt", "owner"))["reason_code"] == "version_conflict"
    assert store.append.call_args.args[0].expected_version == 8


def test_failed_snapshot_lookup_and_verified_rollback():
    store = api._store()
    absent = "esnap-" + "0" * 24
    for call in (api.snapshot_qa(absent), api.activate_snapshot(absent, "a"), api.rollback_snapshot(absent, "b")):
        assert expect_status(404, call)["reason_code"] == "snapshot_not_found"
    asyncio.run(api.create_source(write(**_source_payload("E")), "created", "R"))

    def publish(digit):
        return store.publish_snapshot(
            input_sha256=digit * 64,
            release_gate_passed=True,
            slot_id="filtering_slot",
            benchmark_version="test",
            release_metrics_sha256="a" * 64,
            activate=False,
        )

    first, second = publish("1"), publish("2")
    for entry, key in [(first, "first"), (second, "second")]:
        result = asyncio.run(api.activate_snapshot(entry.snapshot_id, key))
        assert result["manifest"]["snapshot_id"] == entry.snapshot_id
        assert asyncio.run(api.snapshot_qa(entry.snapshot_id))["errors"] == []
    result = asyncio.run(api.rollback_snapshot(first.snapshot_id, "back"))
    assert result["reason_code"] == "snapshot_rolled_back"
    assert store.current_snapshot() == first
