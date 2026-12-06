"""Top-level diff and SPA fallback regressions."""

from __future__ import annotations

from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.history.diff import compute_flow_diff


def test_diff_reports_top_level_setting_changes():
    before = {"flow_atoms": [], "edges": [], "settings": {"order_policy": "strict"}}
    after = {"flow_atoms": [], "edges": [], "settings": {"order_policy": "lenient"}}

    changes = compute_flow_diff(before, after)

    assert [(change.kind, change.path) for change in changes] == [("flow_changed", "settings")]


def test_unknown_api_path_returns_json_404_not_spa_html():
    response = TestClient(app).get("/api/does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["detail"] == "Not found"
