"""Optimistic revision guard used by AI draft imports."""

from __future__ import annotations

from fnirs_flow.application.project_use_cases import ProjectStore


def test_update_flow_if_revision_rejects_stale_requests(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Revision")
    assert store.update_flow(project.id, {"flow_id": "v1", "nodes": [], "edges": []})
    stale_revision = store.get(project.id).revision

    assert store.update_flow(project.id, {"flow_id": "v2", "nodes": [], "edges": []})
    unchanged = store.get_flow(project.id)

    stale_flow = {"flow_id": "stale", "nodes": [], "edges": []}
    assert store.update_flow_if_revision(project.id, stale_flow, stale_revision) is False
    assert store.get_flow(project.id) == unchanged


def test_update_flow_if_revision_applies_when_current(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Revision")
    assert store.update_flow(project.id, {"flow_id": "v1", "nodes": [], "edges": []})
    revision = store.get(project.id).revision

    assert store.update_flow_if_revision(project.id, {"flow_id": "v2", "nodes": [], "edges": []}, revision) is True
    assert store.get_flow(project.id)["flow_id"] == "v2"


def test_save_ai_draft_keeps_draft_but_skips_stale_flow(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("AI conflict")
    assert store.update_flow(project.id, {"flow_id": "user", "nodes": [], "edges": []})
    expected = store.get(project.id).revision
    assert store.update_flow(project.id, {"flow_id": "newer", "nodes": [], "edges": []})
    current_flow = store.get_flow(project.id)
    draft = {"flow_id": "provider", "nodes": [], "edges": []}

    applied = store.save_ai_draft(project.id, draft, apply_flow=True, expected_revision=expected)

    assert applied is False
    assert store.get_flow(project.id) == current_flow
    assert store.get_draft(project.id) == draft
