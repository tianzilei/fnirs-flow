"""Pagination regression for the evidence lineage endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from fnirs_flow.api.app import app


def _source_payload(title: str) -> dict[str, object]:
    return {
        "source_id": "S1",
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
