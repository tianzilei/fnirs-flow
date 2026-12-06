"""Regression: save must not package a workspace stub."""

from __future__ import annotations

import shutil

from fnirs_flow.application.project_use_cases import ProjectStore
from fnirs_flow.infrastructure.project_bundle import WORKSPACE_STATE_FILE


def test_save_recovers_outputs_after_workspace_was_wiped(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create("Marker")
    assert store.update_flow(project.id, {"flow_id": "f1", "nodes": [], "edges": []})

    outputs = store.get_output_dir(project.id) / "derivatives"
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "result.csv").write_text("value\n1\n", encoding="utf-8")
    store.update_state(project.id, stage="compiled")

    workspace = tmp_path / ".workspaces" / project.id
    assert (workspace / WORKSPACE_STATE_FILE).is_file()
    shutil.rmtree(workspace)

    # Materialize state is still registered in this store instance; save now
    # sees a recreated stub workspace and must restore the bundle first.
    assert store.save_draft(project.id, {"flow_id": "draft", "nodes": [], "edges": []})

    reopened = ProjectStore(tmp_path)
    recovered = reopened.get_output_dir(project.id) / "derivatives" / "result.csv"
    assert recovered.read_text(encoding="utf-8") == "value\n1\n"
    assert reopened.get_draft(project.id) is not None
