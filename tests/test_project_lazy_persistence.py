"""Regressions for persisting lazily loaded project headers."""

from __future__ import annotations

from fnirs_flow.application.project_use_cases import ProjectStore


def test_save_draft_after_restart_keeps_the_saved_flow(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Lazy")
    assert store.update_flow(project.id, {"flow_id": "f1", "nodes": [], "edges": []})
    flow = store.get_flow(project.id)

    reloaded = ProjectStore(tmp_path)  # lazy headers only
    assert reloaded.save_draft(project.id, {"flow_id": "draft", "nodes": [], "edges": []})

    assert reloaded.get_flow(project.id) == flow
    assert reloaded.get_draft(project.id) is not None

    reopened = ProjectStore(tmp_path)
    assert reopened.get_flow(project.id) == flow


def test_update_state_after_restart_keeps_the_saved_flow(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Lazy state")
    assert store.update_flow(project.id, {"flow_id": "f2", "nodes": [], "edges": []})
    flow = store.get_flow(project.id)

    reloaded = ProjectStore(tmp_path)
    reloaded.update_state(project.id, stage="compiled")

    assert reloaded.get_flow(project.id) == flow

    reopened = ProjectStore(tmp_path)
    assert reopened.get_flow(project.id) == flow
    assert reopened._projects[project.id]["state"]["stage"] == "compiled"
