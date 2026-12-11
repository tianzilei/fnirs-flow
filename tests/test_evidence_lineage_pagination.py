"""Pagination regression for the evidence lineage endpoint."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore
from fnirs_flow.evidence.contracts import EvidenceEvent, EvidenceObjectType, EvidenceReasonCode, EvidenceRole
from fnirs_flow.evidence.snapshots import AutomatedEvidenceWorkspace
from fnirs_flow.evidence.store import EvidenceWrite, VersionedEvidenceStore


def _source_payload(title: str, source_id: str = "S1") -> dict[str, object]:
    return {
        "source_id": source_id,
        "title": title,
        "authors": ["A. Reviewer"],
        "year": 2026,
        "source_type": "paper",
        "identifiers": {"doi": "10.1/example"},
    }


def test_lineage_supports_limit_and_offset(tmp_path: Path):
    original = app.state.store_provider
    store = original()
    app.state.store_provider = lambda: store
    original_base = store._base_dir
    store._base_dir = tmp_path
    try:
        with TestClient(app) as client:
            for index, title in enumerate(("first", "second")):
                response = client.post(
                    "/api/evidence/sources",
                    headers={"Idempotency-Key": f"source-{index}", "X-Actor-ID": "curator"},
                    json={
                        "object_type": "source_document",
                        "object_id": "S1",
                        "expected_version": index,
                        "payload": _source_payload(title),
                    },
                )
                assert response.status_code == 200, response.text

            response = client.get("/api/evidence/lineage/source_document/S1", params={"limit": 1, "offset": 1})

            assert response.status_code == 200
            body = response.json()
            assert body["total"] == 2
            assert body["limit"] == 1
            assert body["offset"] == 1
            assert len(body["events"]) == 1
            assert body["events"][0]["payload"]["title"] == "second"
    finally:
        store._base_dir = original_base
        app.state.store_provider = original


@pytest.fixture
def evidence_client(tmp_path):
    projects = ProjectStore(tmp_path)
    original = app.state.store_provider
    app.state.store_provider = lambda: projects
    try:
        with TestClient(app) as client:
            yield client, tmp_path / "automated_evidence"
    finally:
        app.state.store_provider = original


def _write_source(source_id, version):
    return EvidenceWrite(
        object_type=EvidenceObjectType.SOURCE_DOCUMENT,
        object_id=source_id,
        expected_version=version,
        actor_id="curator",
        actor_role=EvidenceRole.CURATOR,
        reason_code=EvidenceReasonCode.CREATED,
        payload=_source_payload(f"version {version + 1}", source_id),
    )


def test_lineage_pages_reuse_verified_events_and_refresh_after_append(evidence_client, monkeypatch):
    client, root = evidence_client
    store = VersionedEvidenceStore(root / "store")
    object_id = "sources/fNIRS #1"
    path = f"/api/evidence/lineage/source_document/{quote(object_id, safe='')}"
    store.append_batch((*(_write_source(object_id, version) for version in range(201)), _write_source("other", 0)))

    first = client.get(path)
    assert first.status_code == 200, first.text
    assert first.json()["total"] == 201
    assert [event["object_version"] for event in first.json()["events"]] == list(range(1, 201))

    def reject_reparse(*args, **kwargs):
        pytest.fail("A subsequent page reparsed the unchanged event log")

    with monkeypatch.context() as patch:
        patch.setattr(EvidenceEvent, "model_validate_json", reject_reparse)
        last = client.get(path, params={"offset": 200})
        assert last.status_code == 200, last.text
        assert [event["object_version"] for event in last.json()["events"]] == [201]
        empty = client.get(path, params={"offset": 10**20})
        assert empty.status_code == 200 and empty.json()["events"] == []
        assert empty.json()["total"] == 201

    store.tombstone(
        object_type=EvidenceObjectType.SOURCE_DOCUMENT, object_id=object_id, expected_version=201,
        actor_id="curator", actor_role=EvidenceRole.CURATOR,
    )
    updated = client.get(path, params={"offset": 200, "limit": 2}).json()
    assert updated["total"] == 202
    assert [event["action"] for event in updated["events"]] == ["upsert", "tombstone"]


def test_lineage_bounds_and_corrupt_log_failures(evidence_client):
    client, root = evidence_client
    store = VersionedEvidenceStore(root / "store")
    store.append(_write_source("S1", 0))
    path = "/api/evidence/lineage/source_document/S1"

    for params in ({"limit": 0}, {"limit": 1001}, {"limit": "x"}, {"offset": -1}):
        assert client.get(path, params=params).status_code == 422
    assert client.get("/api/evidence/lineage/unknown/S1").status_code == 404
    assert client.get("/api/evidence/lineage/source_document/missing").status_code == 404
    assert client.get(path).status_code == 200

    old_stat = store.events_path.stat()
    replacement = store.events_path.with_suffix(".replacement")
    replacement.write_bytes(store.events_path.read_bytes().replace(b"version 1", b"version 2", 1))
    assert replacement.stat().st_size == old_stat.st_size
    os.utime(replacement, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    os.replace(replacement, store.events_path)

    response = client.get(path)
    assert response.status_code == 503
    assert response.json()["detail"]["reason_code"] == "evidence_history_unavailable"


def test_workspace_evidence_pages_count_filtered_records_before_slicing(evidence_client):
    client, root = evidence_client
    workspace = AutomatedEvidenceWorkspace(root / "workspace.sqlite3")
    for run_id in ("one", "two"):
        workspace.start_run(run_id=run_id, stage="verify", idempotency_key=run_id, payload={}, provenance={})
    workspace.add_records_atomic("one", (
        {"object_type": "verification_result", "object_id": "A", "status": "verified"},
        {"object_type": "verification_result", "object_id": "B", "status": "quarantined"},
        {"object_type": "extraction_proposal", "object_id": "proposal", "status": "quarantined"},
    ))
    workspace.add_records_atomic("two", (
        {"object_type": "verification_result", "object_id": "C", "status": "quarantined"},
        {"object_type": "extraction_proposal", "object_id": "excluded", "status": "pending"},
    ))
    for url, filters, wanted, count in (
        ("/api/evidence/verification-runs/one", {}, "B", 2),
        ("/api/evidence/quarantine", {}, "B", 3),
        ("/api/evidence/proposals", {"status": "quarantined"}, None, 1),
    ):
        response = client.get(url, params={"limit": 1, "offset": 1, **filters})
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["count"], body["limit"], body["offset"]) == (count, 1, 1)
        assert [row["object_id"] for row in body["items"]] == ([wanted] if wanted else [])
    assert client.get("/api/evidence/verification-runs/missing").status_code == 404
    empty = client.get("/api/evidence/verification-runs/one", params={"offset": 10**20})
    assert empty.status_code == 200 and empty.json()["items"] == [] and empty.json()["count"] == 2


def test_claim_synthesis_paginates_and_preserves_not_found(evidence_client):
    client, root = evidence_client
    store = VersionedEvidenceStore(root / "store")
    store.append_batch(
        EvidenceWrite(
            object_type=EvidenceObjectType.SYNTHESIS,
            object_id=f"synthesis-{index}",
            actor_id="synthesizer",
            actor_role=EvidenceRole.SYNTHESIS_ENGINE,
            reason_code=EvidenceReasonCode.REVIEWED,
            payload={"synthesis_id": f"synthesis-{index}", "claim_id": "claim" if index < 2 else "other"},
        )
        for index in range(3)
    )

    response = client.get("/api/evidence/syntheses/claim", params={"limit": 1, "offset": 1})
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 2
    assert [row["object_id"] for row in response.json()["items"]] == ["synthesis-1"]
    assert client.get("/api/evidence/syntheses/unknown").status_code == 404
