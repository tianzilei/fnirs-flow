"""Exercise public status codes and immutable recommendation decisions through HTTP."""

import asyncio
import hashlib
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api import app as api
from fnirs_flow.api.routers import evidence_automation as evidence
from fnirs_flow.api.routers import execution
from fnirs_flow.application.models import ExecutionJobRead
from tests.test_api_export import setup_store as setup_store


@pytest.fixture
def client(monkeypatch):
    jobs = Mock()
    monkeypatch.setattr(execution, "_jobs", lambda: jobs)
    return TestClient(api.app)


def test_unavailable_project_does_not_report_validation_success(client):
    base = "/api/projects/missing"
    for path in ["status", "flow", "validate", "compile", "lock", "attempts"]:
        reply = client.get(f"{base}/{path}")
        assert reply.status_code == 404, (path, reply.text)
    for method, path, body in [
        ("put", "flow", dict(flow={})),
        ("post", "validate-preview", dict(flow={})),
        ("patch", "history/branches", dict(name="x", new_name="y")),
        ("post", "snapshots", None),
        ("post", "execute", None),
        ("post", "dry-run", None),
        ("post", "validate", None),
    ]:
        reply = client.request(method, f"{base}/{path}", json=body)
        assert reply.status_code == 404, (path, reply.text)


def test_lock_conflicts_and_disappearing_project(client, monkeypatch):
    store = api.get_store()
    pid = store.create("Project").id
    base = f"/api/projects/{pid}"
    assert client.get(base + "/lock").status_code == 200
    for operation in ["execute", "dry-run"]:
        assert client.post(base + "/" + operation).status_code == 409
    assert client.get(base + "/history/diff").status_code == 422
    query = base + "/history/diff?from_commit=x&to_commit=y"
    assert client.get(query).status_code == 409
    assert client.post(base + "/history/initialize").status_code == 200
    assert client.get(query).status_code == 404
    monkeypatch.setattr(store, "save_flow_versioned", Mock(return_value=None))
    reply = client.put(base + "/flow", headers={"If-Match": '"before"'}, json={"flow": {}})
    assert reply.status_code == 404 and reply.json()["detail"]["code"] == "PROJECT_NOT_FOUND"


def test_cancel_requires_existing_job(client):
    from unittest.mock import AsyncMock

    pid = api.get_store().create("Execution").id
    base = f"/api/projects/{pid}/attempts/attempt"
    jobs = execution._jobs()
    jobs.wait_for_status = AsyncMock(return_value=None)
    jobs.cancel.return_value = None
    assert client.get(base).status_code == 404
    assert client.post(base + "/cancel").status_code == 404
    jobs.cancel.return_value = ExecutionJobRead(
        attempt_id="attempt", project_id=pid, status="cancelled", created_at="now"
    )
    reply = client.post(base + "/cancel")
    assert reply.status_code == 200 and reply.json()["status"] == "cancelled"


def test_recommendation_decision_history_is_project_scoped(client):
    store = api.get_store()
    pid = store.create("Decision").id
    other = store.create("Other").id
    proposal = dict(scenario="task", slot_id="filtering_slot", candidate_id="bandpass")
    user = dict(confirmed_by="Reader")
    shared = "/api/recommendations"
    base = f"/api/projects/{pid}/recommendations"
    assert client.post("/api/projects/absent/recommendations/static", json=proposal).status_code == 404
    assert client.get(base).status_code == 404
    for prefix in [shared, base]:
        assert client.get(prefix + "/missing").status_code == 404
        assert client.post(prefix + "/missing/confirm", json=user).status_code == 404
        before = client.post(prefix + "/static", json=proposal).json()
        path = prefix + "/" + before["decision_id"]
        assert client.get(path).json() == before
        assert client.post(path + "/confirm", json={"confirmed_by": "  "}).status_code == 422
        confirmed = client.post(path + "/confirm", json=user).json()["decision"]
        assert confirmed["supersedes_decision_id"] == before["decision_id"]
        assert client.get(path).json() == before
    assert client.get(base).json() == confirmed
    assert client.get(path.replace(pid, other)).status_code == 404
    assert client.get(path + "/diff/missing").status_code == 404
    assert client.post(base + "/missing/reevaluate").status_code == 404
    result = client.post(path + "/reevaluate").json()
    after = result["decision"]
    assert after["supersedes_decision_id"] == before["decision_id"]
    assert client.get(path + "/diff/" + after["decision_id"]).json() == result["diff"]


def test_failing_attested_metrics_cannot_activate_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence, "_root", lambda: tmp_path)
    metrics = evidence.ReleaseMetrics(**dict.fromkeys(evidence.ReleaseMetrics.model_fields, 0))
    payload = dict(
        slot_id="filtering_slot",
        benchmark_version=None,
        independent_fnirs_benchmark=False,
        distribution_drift=False,
        release_metrics=metrics.model_dump(mode="json"),
    )
    digest = hashlib.sha256(evidence.canonical_json_bytes(payload)).hexdigest()
    path = tmp_path / "gate_attestations" / (digest + ".json")
    path.parent.mkdir()
    path.write_text(json.dumps(payload))
    request = evidence.SnapshotBuildRequest(**payload, input_sha256="a" * 64, gate_attestation_sha256=digest)
    result = asyncio.run(evidence.build_snapshot(request, "gated"))
    assert not result["release_gate"]["passed"]
    assert result["manifest"]["release_metrics_sha256"] == digest
    assert not result["manifest"]["release_gate_passed"]
