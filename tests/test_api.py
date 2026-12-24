"""Tests for FastAPI backend."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore


def _put_flow(client, url, **kwargs):
    """Ordinary test saves carry the version read by that editor."""
    current = client.get(url)
    headers = {"If-Match": current.headers["etag"]} if "etag" in current.headers else {}
    return client.put(url, headers=headers, **kwargs)


@pytest.fixture(autouse=True)
def setup_store(tmp_path, monkeypatch):
    """Use a temporary store for each test."""
    import fnirs_flow.api.app as api_module
    from fnirs_flow.settings import settings

    store = ProjectStore(tmp_path)
    monkeypatch.setitem(app.state._state, "settings", replace(settings, allowed_path_roots=(tmp_path.resolve(),)))
    with patch.object(api_module, "_store", store):
        yield


def test_health():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_atom_templates_api_is_not_shadowed_by_spa_fallback():
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/api/atom-templates")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert isinstance(response.json(), list)


def test_packaged_spa_is_registered_and_served():
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "id=\"root\"" in response.text


def test_datasets_api_lists_builtin_registry():
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/api/datasets")
    assert response.status_code == 200
    dataset_ids = {item["dataset_id"] for item in response.json()}
    assert {"mne-fnirs-motor", "bids-nirs-tapping"} <= dataset_ids


def test_example_flow_api_loads_official_demo():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    listing = client.get("/api/example-flows")
    assert listing.status_code == 200
    assert listing.json()[0] == {"id": "blank_template", "label": "Blank Template"}
    assert any(item["id"] == "demo_task_glm_real" for item in listing.json())

    blank = client.get("/api/example-flows/blank_template")
    assert blank.status_code == 200
    assert blank.json()["flow_id"] == "blank-template"
    assert blank.json()["nodes"] == []
    assert blank.json()["flow_atoms"] == []
    assert blank.json()["edges"] == []

    response = client.get("/api/example-flows/demo_task_glm_real")
    assert response.status_code == 200
    assert response.json()["flow_id"] == "demo-task-glm-real"


def test_task_draft_models_additional_recorded_labels_without_contrasting_them(tmp_path):
    from fastapi.testclient import TestClient

    data = tmp_path / "recordings"
    folder = data / "sub-01" / "nirs"
    folder.mkdir(parents=True)
    (folder / "sub-01_task-task_nirs.snirf").touch()
    (folder / "sub-01_task-task_events.tsv").write_text(
        "onset\tduration\ttrial_type\tinclude\n0\t1\tControl\t1\n1\t1\tTask\t1\n"
        "2\t1\t15.0\t1\n3\t1\tExcluded\t0\n", encoding="utf-8",
    )
    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Recorded labels", "data_root": str(data)})
    assert project.status_code == 200, project.text
    ai = f"/api/projects/{project.json()['id']}/ai"
    response = client.get(f"{ai}/task-events")
    assert response.json() == {
        "recordings": 1, "unreadable_recordings": 0,
        "labels": [
            {"name": "15.0", "recordings": 1},
            {"name": "Control", "recordings": 1},
            {"name": "Task", "recordings": 1},
        ],
    }
    invalid = client.post(f"{ai}/draft-flow", json={"scenario": "task", "conditions": ["typo", "Control"]})
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["code"] == "TASK_DRAFT_EVENTS_INCOMPATIBLE"
    generated = client.post(f"{ai}/draft-flow", json={"scenario": "task", "conditions": ["Task", "Control"]})
    assert generated.status_code == 200, generated.text
    draft = client.get(f"{ai}/draft").json()["draft"]
    atoms = {atom["id"]: atom["config"] for atom in draft["flow_atoms"]}
    assert atoms["n_study_design"]["conditions"] == ["Task", "Control", "15.0"]
    [contrast] = atoms["n_contrast"]["contrasts"]
    assert contrast["conditions"] == ["Task", "Control", "15.0"]
    assert contrast["weights"] == [1, -1, 0]


def test_template_draft_does_not_claim_client_supplied_model_or_provider():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "AI Settings"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/ai/draft-flow",
        json={
            "scenario": "task",
            "ai_settings": {
                "mode": "template",
                "provider": "OpenAI compatible",
                "base_url": "https://api.openai.com/v1",
                "api_key_present": True,
                "model": "gpt-5-mini",
                "temperature": 0.2,
                "max_tokens": 4096,
                "timeout_seconds": 60,
            },
        },
    )
    assert response.status_code == 200

    draft = client.get(f"/api/projects/{project['id']}/ai/draft").json()["draft"]
    generation = draft["metadata"]["ai_generation"]
    assert generation["generation_source"] == "template" and generation["model"] == "template_based"
    assert not generation.get("settings")
    assert "gpt-5-mini" not in json.dumps(draft) and "api.openai.com" not in json.dumps(draft)


def test_external_draft_requires_configured_provider_and_does_not_store_inline_key(provider_file):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "AI Settings Legacy"}).json()
    response = client.post(
        f"/api/projects/{project['id']}/ai/draft-flow",
        json={
            "scenario": "task",
            "ai_settings": {
                "mode": "openai-compatible",
                "api_key": "sk-secret",
                "model": "gpt-5-mini",
            },
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "AI_PROVIDER_NOT_CONFIGURED"
    assert "sk-secret" not in response.text and not provider_file.exists()
    assert client.get(f"/api/projects/{project['id']}/ai/draft").status_code == 404


def test_ai_draft_openai_compatible_uses_server_provider(monkeypatch):
    from fastapi.testclient import TestClient

    from fnirs_flow.ai.draft_generator import generate_draft_flow

    monkeypatch.setenv("FNIRS_FLOW_ALLOW_EXTERNAL_AI_IN_TESTS", "1")
    generated_flow = generate_draft_flow(
        "task",
        study_name="Provider Draft",
        data_format="snirf",
        conditions=["left", "right"],
        model_name="deepseek-v4-pro",
        assumptions=["LLM assumption: inspect event timing."],
        user_confirmations=["LLM confirmation: verify GLM basis function."],
    )
    generated_flow["flow_id"] = "provider-flow-001"
    generated_flow["metadata"]["ai_generation"].update(
        generated_by="generative_ai", generation_source="external_model", model="deepseek-v4-pro",
    )
    with patch("fnirs_flow.ai.openai_compatible.generate_openai_compatible_flow") as generate:
        generate.return_value = {
            "flow": generated_flow,
            "settings": {
                "mode": "openai-compatible",
                "provider": "DeepSeek compatible",
                "base_url": "https://api.deepseek.com",
                "model": "deepseek-v4-pro",
                "temperature": 0.2,
                "max_tokens": 4096,
                "timeout_seconds": 60,
                "api_key_present": True,
                "endpoint": "chat/completions",
                "direct_import": True,
                "generation_source": "external_api_flow_json",
            },
            "usage": {"total_tokens": 64},
        }

        client = TestClient(app)
        project = client.post("/api/projects", json={"name": "Server Provider Draft"}).json()
        response = client.post(
            f"/api/projects/{project['id']}/ai/draft-flow",
            json={
                "scenario": "task",
                "study_name": "Provider Draft",
                "data_format": "snirf",
                "conditions": ["left", "right"],
                "ai_settings": {
                    "mode": "openai-compatible",
                    "provider": "OpenAI compatible",
                    "base_url": "https://api.openai.com/v1",
                    "model": "gpt-5-mini",
                    "temperature": 0.2,
                    "max_tokens": 4096,
                    "timeout_seconds": 60,
                },
            },
        )

    assert response.status_code == 200
    assert response.json()["imported_to_flow"] is False
    generate.assert_called_once()
    draft = client.get(f"/api/projects/{project['id']}/ai/draft").json()["draft"]
    current_flow = client.get(f"/api/projects/{project['id']}/flow").json()
    assert current_flow.get("flow_id") != "provider-flow-001"
    assert draft["flow_id"] == "provider-flow-001"
    ai = draft["metadata"]["ai_generation"]
    assert ai["model"] == "deepseek-v4-pro"
    assert "LLM assumption: inspect event timing." in ai["assumptions"]
    assert "LLM confirmation: verify GLM basis function." in ai["requires_user_confirmation"]
    assert "direct_import" not in ai["settings"]
    assert ai["settings"]["endpoint"] == "chat/completions"
    assert "api_key" not in ai["settings"]
    assert "sk-secret" not in json.dumps(draft)
    discarded = client.delete(f"/api/projects/{project['id']}/ai/draft", params={"draft_id": draft["flow_id"]})
    assert discarded.status_code == 200
    assert client.get(f"/api/projects/{project['id']}/flow").json() == current_flow


@pytest.fixture
def provider_file(tmp_path, monkeypatch):
    path = tmp_path / "providers.json"
    monkeypatch.setenv("FNIRS_AI_CONFIG_PATH", str(path))
    return path


def _example_ai_providers():
    return {"providers": [
        {
            "id": "first", "name": "Provider One", "endpoint": "https://one.example/v1/",
            "api_key": "first-provider-secret", "models": ["shared-model", "other-model"],
        },
        {
            "id": "second", "endpoint": "https://two.example/v1/chat/completions",
            "api_key": "second-provider-secret", "models": [
                {"id": "shared-model", "name": "Shared", "temperature": 0.4, "max_tokens": 8000},
            ],
            "timeout_seconds": 15,
        },
    ]}


def test_ai_provider_import_returns_catalog_without_secrets(provider_file):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert client.get("/api/ai/provider").json() == {"providers": []}
    response = client.post("/api/ai/provider", json=_example_ai_providers())
    assert response.status_code == 200
    catalog = response.json()
    assert client.get("/api/ai/provider").json() == catalog
    assert [provider["id"] for provider in catalog["providers"]] == ["first", "second"]
    assert catalog["providers"][0]["endpoint"] == "https://one.example/v1/chat/completions"
    assert [model["id"] for model in catalog["providers"][0]["models"]] == ["shared-model", "other-model"]
    assert catalog["providers"][1]["models"] == [{
        "id": "shared-model", "name": "Shared", "temperature": 0.4, "max_tokens": 8000, "timeout_seconds": 15,
    }]
    assert "api_key" not in response.text
    assert "provider-secret" not in response.text
    assert json.loads(provider_file.read_text())["providers"][1]["api_key"] == "second-provider-secret"
    if os.name == "posix":
        assert provider_file.stat().st_mode & 0o777 == 0o600


def test_invalid_ai_provider_import_leaves_catalog_intact(provider_file):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    catalog = client.post("/api/ai/provider", json=_example_ai_providers()).json()
    original = provider_file.read_bytes()
    invalid = _example_ai_providers()
    invalid["providers"][1]["endpoint"] = "https://two.example/v1?key=hidden-endpoint-value"

    response = client.post("/api/ai/provider", json=invalid)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "INVALID_AI_PROVIDER_FILE"
    assert "providers.1.endpoint" in response.text
    assert "hidden-endpoint-value" not in response.text
    assert "provider-secret" not in response.text
    response = client.post("/api/ai/provider", content=b"not JSON", headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    response = client.post(
        "/api/ai/provider", content=json.dumps(_example_ai_providers()),
        headers={"Content-Type": "text/plain"},
    )
    assert response.status_code == 415
    assert client.get("/api/ai/provider").json() == catalog
    assert provider_file.read_bytes() == original


def test_ai_endpoint_and_generation_use_selected_json_provider(provider_file, monkeypatch):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    selection = {"provider_id": "second", "model": "shared-model"}
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = {"choices": [{"message": {"role": "assistant", "content": "OK"}}]}
        response = client.post("/api/ai/test-endpoint", json={
            **selection, "timeout_seconds": 1, "base_url": "https://other.example", "api_key": "browser-secret",
        })
    assert response.status_code == 200
    assert response.json()["model"] == "shared-model"
    assert response.json()["latency_ms"] >= 0
    assert "provider-secret" not in response.text
    chat.assert_called_once_with(
        endpoint="https://two.example/v1/chat/completions",
        api_key="second-provider-secret",
        timeout=15,
        payload={
            "model": "shared-model", "temperature": 0.4, "max_tokens": 256,
            "messages": [{"role": "user", "content": "Reply with OK."}],
        },
    )

    monkeypatch.setenv("FNIRS_FLOW_ALLOW_EXTERNAL_AI_IN_TESTS", "1")
    draft = {
        "overrides": {"n_filtering": {"fir_design": "firwin2"}},
        "assumptions": ["Confirm the task timing."],
        "review_items": ["Review the filter design."],
    }
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = {"choices": [{"message": {"content": json.dumps(draft)}}]}
        response = client.post("/api/ai/draft-flow", json={
            "scenario": "task", "study_name": "Example task", "conditions": ["left", "right"],
            "research_intent": "Check FIR window choice.",
            "ai_settings": {**selection, "mode": "openai-compatible", "max_tokens": 2},
        })
    assert response.status_code == 200, response.text
    request = chat.call_args.kwargs
    assert request["endpoint"] == "https://two.example/v1/chat/completions"
    assert request["api_key"] == "second-provider-secret"
    assert request["timeout"] == 15
    assert request["payload"]["max_tokens"] == 8000
    assert request["payload"]["temperature"] == 0.4
    result = response.json()
    assert result["metadata"]["ai_generation"]["settings"]["provider_id"] == "second"
    assert next(a for a in result["flow_atoms"] if a["id"] == "n_filtering")["config"]["fir_design"] == "firwin2"
    assert json.loads(request["payload"]["messages"][1]["content"])["research_intent"] == "Check FIR window choice."
    assert "provider-secret" not in response.text


def test_ai_draft_requires_server_generated_reviews_for_high_impact_overrides(provider_file, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from fnirs_flow.compiler.compiler import compile_flow

    monkeypatch.setenv("FNIRS_FLOW_ALLOW_EXTERNAL_AI_IN_TESTS", "1")
    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    pid = client.post("/api/projects", json={"name": "High-impact parameter review"}).json()["id"]
    url = f"/api/projects/{pid}"
    overrides = {
        "n_bad_channel_detection": {"sci_threshold": 0.75, "cv_threshold": 0.2, "snr_threshold": 2.5},
        "n_beer_lambert_law": {"ppf": 5.5},
        "n_short_channel_regression": {"short_channel_threshold": 0.02, "method": "linear"},
    }
    completion = {"overrides": overrides, "assumptions": [], "review_items": []}
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = {"choices": [{"message": {"content": json.dumps(completion)}}]}
        generated = client.post(f"{url}/ai/draft-flow", json={
            "scenario": "task", "conditions": ["Left", "Control"],
            "ai_settings": {"mode": "openai-compatible", "provider_id": "second", "model": "shared-model"},
        })
        assert generated.status_code == 200, generated.text
        chat.assert_called_once()

    draft = client.get(f"{url}/ai/draft").json()["draft"]
    generation = draft["metadata"]["ai_generation"]
    items = generation["parameter_review_items"]
    changed = [
        "Confirm n_bad_channel_detection.sci_threshold = 0.75 (was 0.8)",
        "Confirm n_bad_channel_detection.cv_threshold = 0.2 (was 0.15)",
        "Confirm n_bad_channel_detection.snr_threshold = 2.5 (was 2.0)",
        "Confirm n_beer_lambert_law.ppf = 5.5 (was 6.0)",
        "Confirm n_short_channel_regression.short_channel_threshold = 0.02 m (was 0.01 m)",
        'Confirm n_short_channel_regression.method = "linear" (was "joint_ols")',
    ]
    assert set(changed) <= set(items)
    assert not any("n_filtering.h_freq" in item for item in items)
    for atom_id in overrides:
        atom = next(atom for atom in draft["flow_atoms"] if atom["id"] == atom_id)
        assert "requires_review" not in atom
        assert atom["readiness_status"] == "needs_attention"
    assert set(items) <= set(generation["requires_user_confirmation"])
    report = client.post(f"{url}/ai/validate-draft").json()
    risk = next(risk for risk in report["risks"] if risk["code"] == "AI_CONFIRMATION_REQUIRED")
    assert all(item in risk["message"] for item in changed)
    with pytest.raises(ValueError, match="unconfirmed high-impact parameters"):
        compile_flow(draft, tmp_path / "unapproved")

    approval = {
        "draft_id": draft["flow_id"], "confirmed_by": "Reviewer",
        "confirmed_parameters": generation["requires_user_confirmation"],
    }
    for item in changed:
        response = client.post(f"{url}/ai/confirm-draft", json={
            **approval, "confirmed_parameters": [label for label in approval["confirmed_parameters"] if label != item],
        })
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "AI_CONFIRMATIONS_INCOMPLETE"
    assert client.get(f"{url}/ai/draft").json()["draft"]["flow_id"] == draft["flow_id"]
    assert client.post(f"{url}/ai/confirm-draft", json=approval).status_code == 200
    assert client.post(f"{url}/compile").status_code == 200


@pytest.mark.parametrize(("atom_id", "parameters"), [
    ("n_bad_channel_detection", {"sci_threshold": 1.1}),
    ("n_bad_channel_detection", {"cv_threshold": -0.1}),
    ("n_bad_channel_detection", {"snr_threshold": -1}),
    ("n_beer_lambert_law", {"ppf": -1}),
    ("n_beer_lambert_law", {"ppf": 0}),
    ("n_short_channel_regression", {"short_channel_threshold": 0}),
    ("n_short_channel_regression", {"short_channel_threshold": 1}),
    ("n_short_channel_regression", {"method": "unsupported"}),
])
def test_invalid_high_impact_override_preserves_existing_draft(provider_file, monkeypatch, atom_id, parameters):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FNIRS_FLOW_ALLOW_EXTERNAL_AI_IN_TESTS", "1")
    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    pid = client.post("/api/projects", json={"name": "Reject invalid parameters"}).json()["id"]
    url = f"/api/projects/{pid}/ai"
    first = client.post(f"{url}/draft-flow", json={"scenario": "task"})
    assert first.status_code == 200
    before = client.get(f"{url}/draft").json()["draft"]
    completion = {"overrides": {atom_id: parameters}, "assumptions": [], "review_items": []}
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = {"choices": [{"message": {"content": json.dumps(completion)}}]}
        response = client.post(f"{url}/draft-flow", json={
            "scenario": "task",
            "ai_settings": {"mode": "openai-compatible", "provider_id": "second", "model": "shared-model"},
        })
        assert chat.call_count == 2
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "AI_PROVIDER_REQUEST_FAILED"
    assert next(iter(parameters)) in response.json()["detail"]["message"]
    assert client.get(f"{url}/draft").json()["draft"] == before


def test_ai_participant_mapping_uses_headers_only(provider_file, tmp_path):
    from fastapi.testclient import TestClient

    data = tmp_path / "study"
    data.mkdir()
    (data / "participants.tsv").write_text(
        "participant_id\tcohort\tdiagnosis\tparent_email\n"
        "private_subject_value\tgroup_value\tprivate_diagnosis_value\tprivate_contact\n",
        encoding="utf-8",
    )
    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    project = client.post("/api/projects", json={"name": "AI mapping", "data_root": str(data)}).json()
    url = f"/api/projects/{project['id']}/ai/participant-mapping"
    request = {
        "provider_id": "second", "model": "shared-model", "path": "participants.tsv",
        "grouping_intent": "Use an existing cohort or diagnosis field.",
        "allow_header_sharing": True,
    }
    advice = {
        "column_map": {"id_column": "participant_id", "group_column": None, "label_column": None},
        "group_candidates": ["cohort", "diagnosis"],
        "explanation": "Choose between cohort and diagnosis.",
        "questions": ["Which field represents the study group?"],
    }
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = {"choices": [{"message": {"content": json.dumps(advice)}}]}
        response = client.post(url, json=request)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result.pop("withheld_header_count") == 1
        provenance = result.pop("provenance")
        assert provenance["model"] == "shared-model" and provenance["prompt_id"] == "participant-column-mapping-v1"
        assert result == advice
        assert client.get(f"/api/projects/{project['id']}").json()["revision"] == project["revision"]
        sent = chat.call_args.kwargs["payload"]["messages"]
        assert json.loads(sent[1]["content"]) == {
            "columns": ["participant_id", "cohort", "diagnosis"],
            "grouping_intent": request["grouping_intent"],
        }
        assert "private_diagnosis_value" not in json.dumps(sent)
        assert "parent_email" not in json.dumps(sent)
        assert client.post(url, json={**request, "allow_header_sharing": False}).status_code == 422
        assert client.post(url, json={**request, "path": "../participants.tsv"}).status_code == 422
        chat.assert_called_once()
        advice["group_candidates"] = ["invented_group"]
        chat.return_value = {"choices": [{"message": {"content": json.dumps(advice)}}]}
        assert client.post(url, json=request).status_code == 502
        advice["column_map"]["id_column"] = None
        chat.return_value = {"choices": [{"message": {"content": json.dumps(advice)}}]}
        assert client.post(url, json=request).status_code == 502

    applied = {"id_column": "participant_id", "group_column": "cohort", "label_column": None}
    record = {
        "provenance": provenance, "suggested": result["column_map"], "applied": applied,
        "accepted_by": "Fixture reviewer", "accepted_at": "2026-12-11T04:00:00Z",
    }
    imported = client.post(f"/api/projects/{project['id']}/participant-table", json={
        "path": "participants.tsv", **applied, "label_column": "", "ai_assistance": record,
    })
    assert imported.status_code == 200, imported.text
    assert imported.json()["manifest"]["ai_assistance"]["applied"] == applied
    mismatch = client.post(f"/api/projects/{project['id']}/participant-table", json={
        "path": "participants.tsv", **applied, "label_column": "", "group_column": "diagnosis", "ai_assistance": record,
    })
    assert mismatch.status_code == 422, mismatch.text


def test_ai_provider_preview_and_network_policy(provider_file, monkeypatch):
    import socket

    from fastapi.testclient import TestClient

    from fnirs_flow.ai.openai_compatible import _connect_provider

    client = TestClient(app)
    configured = _example_ai_providers()
    assert client.post("/api/ai/provider", json=configured).status_code == 200
    before = provider_file.read_bytes()
    for endpoint in ("http://example.com/v1", "https://192.0.2.1/v1", "https://169.254.169.254/v1",
                     "http://127.0.0.1/v1"):
        candidate = {"providers": [{**configured["providers"][0], "endpoint": endpoint}]}
        assert client.post("/api/ai/provider/preview", json=candidate).status_code == 422
        assert client.post("/api/ai/provider", json=candidate).status_code == 422
    monkeypatch.setenv("FNIRS_AI_ALLOW_LOOPBACK", "1")
    candidate = {"providers": [{**configured["providers"][0], "endpoint": "http://127.0.0.1/v1"}]}
    preview = client.post("/api/ai/provider/preview", json=candidate)
    assert preview.status_code == 200 and preview.json()["providers"][0]["endpoint"].startswith("http://127.0.0.1/")
    assert provider_file.read_bytes() == before

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443)),
    ])
    with pytest.raises(OSError, match="non-public"):
        _connect_provider(("provider.example", 443), 1)


def test_ai_worker_saturation_preserves_core_api(provider_file, monkeypatch):
    from threading import Barrier

    from fastapi.testclient import TestClient

    from fnirs_flow.ai import openai_compatible

    entered = Barrier(5, timeout=8)
    release = Event()

    def slow_fixture(_selection):
        entered.wait()
        assert release.wait(8)
        return {"model": "fixture", "endpoint": "https://provider.example", "latency_ms": 1}

    monkeypatch.setattr(openai_compatible, "test_openai_compatible_endpoint", slow_fixture)
    body = {"model": "fixture", "provider_id": "fixture"}
    path = "/api/ai/test-endpoint"
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = [pool.submit(TestClient(app).post, path, json=body) for _ in range(4)]
        try:
            entered.wait()
            client = TestClient(app)
            response = client.post(path, json=body)
            assert response.status_code == 429 and response.json()["detail"]["code"] == "AI_BUSY"
            assert client.get("/api/projects").status_code == 200
        finally:
            release.set()
        assert all(request.result().status_code == 200 for request in pending)


def test_ai_prompt_identity_and_repair_share_one_deadline(provider_file, monkeypatch):
    from fastapi.testclient import TestClient

    from fnirs_flow.ai import openai_compatible as provider

    def completion(value):
        return {"choices": [{"message": {"content": json.dumps(value)}}]}

    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    times = iter([0, 0, 90, 91, 91])
    monkeypatch.setattr(provider, "monotonic", lambda: next(times))
    body = {"scenario": "task", "conditions": ["Left", "Control"],
            "ai_settings": {"mode": "openai-compatible", "provider_id": "second", "model": "shared-model"}}
    valid = completion({"overrides": {}, "assumptions": [], "review_items": []})
    responses = [completion({"unexpected": 1}), valid, valid]
    with patch.object(provider, "_request_chat_completion", side_effect=responses) as chat:
        repaired = client.post("/api/ai/draft-flow", json=body)
        assert repaired.status_code == 200, repaired.text
        assert chat.call_args_list[1].kwargs["timeout"] <= 30
        first = repaired.json()["metadata"]["ai_generation"]
        monkeypatch.setattr(provider, "FLOW_PROMPT", provider.FLOW_PROMPT + "\nExplain one change.")
        revised = client.post("/api/ai/draft-flow", json=body)
        assert revised.status_code == 200, revised.text
        second = revised.json()["metadata"]["ai_generation"]
        assert first["prompt_id"] == second["prompt_id"]
        assert first["prompt_sha256"] != second["prompt_sha256"]
        assert first["generation_source"] == second["generation_source"] == "external_model"


@pytest.mark.parametrize(("template", "name", "current", "proposed", "unit"), [
    ("beer_lambert_law", "ppf", 6, -1, "dimensionless"),
    ("short_channel_regression", "short_channel_threshold", 0.01, 0.5, "m"),
    ("bad_channel_detection", "snr_threshold", 2, 15000, "power ratio"),
])
def test_ai_atom_advice_rejects_out_of_bounds_values(provider_file, template, name, current, proposed, unit):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    project = client.post("/api/projects", json={"name": "AI bounds"}).json()["id"]
    advice = {"parameters": {name: proposed}, "explanation": "Fixture", "questions": []}
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = {"choices": [{"message": {"content": json.dumps(advice)}}]}
        response = client.post(f"/api/projects/{project}/ai/atom-parameters", json={
            "provider_id": "second", "model": "shared-model", "template_id": template,
            "current_values": {name: current},
        })
        assert response.status_code == 422, response.text
        assert json.loads(chat.call_args.kwargs["payload"]["messages"][1]["content"])["fields"][name]["unit"] == unit


def test_ai_atom_suggestions_enforce_parameter_and_sampling_contract(provider_file):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    project = client.post("/api/projects", json={"name": "AI parameters"}).json()
    url = f"/api/projects/{project['id']}/ai/atom-parameters"
    request = {
        "provider_id": "second", "model": "shared-model", "template_id": "bandpass_filter",
        "current_values": {"l_freq": 0.01, "h_freq": 0.2, "backend": "private_backend"},
    }

    def completion(parameters):
        advice = {"parameters": parameters, "explanation": "Check the frequency band.", "questions": []}
        return {"choices": [{"message": {"content": json.dumps(advice)}}]}

    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.return_value = completion({"h_freq": 0.12})
        response = client.post(url, json=request)
        assert response.status_code == 422, response.text
        assert "measured sampling rate" in response.text
        assert client.get(f"/api/projects/{project['id']}").json()["revision"] == project["revision"]
        sent = chat.call_args.kwargs["payload"]["messages"]
        assert "private_backend" not in json.dumps(sent)
        assert "exactly one fnirs-flow MethodAtom" in sent[0]["content"]
        assert client.post(url, json={**request, "sampling_rate_hz": 0.24}).status_code == 422
        assert client.post(url, json={**request, "sampling_rate_hz": 2}).json()["warnings"] == []
        for invalid in ({"l_freq": 0.3}, {"data_path": "inputs"}, {"h_freq": True}, {"h_freq": -1}):
            chat.return_value = completion(invalid)
            assert client.post(url, json=request).status_code == 422


def test_ai_endpoint_missing_selection_and_provider_errors(provider_file):
    from io import BytesIO
    from urllib.error import HTTPError

    from fastapi.testclient import TestClient

    client = TestClient(app)
    selection = {"provider_id": "second", "model": "shared-model"}
    response = client.post("/api/ai/test-endpoint", json=selection)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "AI_PROVIDER_NOT_CONFIGURED"

    assert client.post("/api/ai/provider", json=_example_ai_providers()).status_code == 200
    response = client.post("/api/ai/test-endpoint", json={**selection, "model": "other-model"})
    assert response.status_code == 422
    with patch("fnirs_flow.ai.openai_compatible._request_chat_completion") as chat:
        chat.side_effect = HTTPError(
            "https://two.example/v1/chat/completions", 401, "Unauthorized", {}, BytesIO(b"second-provider-secret"),
        )
        response = client.post("/api/ai/test-endpoint", json=selection)
    assert response.status_code == 502
    assert response.json()["detail"]["code"] == "AI_ENDPOINT_TEST_FAILED"
    assert "HTTP 401" in response.text
    assert "second-provider-secret" not in response.text


def test_invalid_content_length_returns_400():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/health", headers={"content-length": "invalid"})
    assert resp.status_code == 400


def test_create_project(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.post("/api/projects", json={"name": "Test", "description": "desc", "data_root": str(tmp_path)})
    assert resp.status_code == 200
    data = resp.json()
    assert data["name"] == "Test"
    assert data["data_root"] == str(tmp_path.resolve())
    assert "id" in data
    assert data["next_request"] == {
        "action": "start_guided_task", "method": "POST", "path": f"/api/projects/{data['id']}/guided-task",
        "body": {"revision": data["revision"]}, "required_fields": ["mode"],
    }


def test_data_root_authorization_checks_directory_and_resolved_scope(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    escaped = allowed / "outside-link"
    escaped.symlink_to(outside, target_is_directory=True)
    monkeypatch.setitem(app.state._state, "settings", replace(app.state.settings, allowed_path_roots=(allowed,)))
    client = TestClient(app)
    for denied_root in (outside, escaped):
        response = client.post("/api/projects", json={"name": "Outside", "data_root": str(denied_root)})
        assert response.status_code == 403
        assert response.json()["detail"]["code"] == "DATA_ROOT_NOT_AUTHORIZED"
    missing = client.post("/api/projects", json={"name": "Missing", "data_root": str(allowed / "missing")})
    assert missing.status_code == 422
    assert client.get("/api/projects").json() == []
    response = client.post("/api/projects", json={"name": "Allowed", "data_root": str(allowed)})
    assert response.status_code == 200
    project_id = response.json()["id"]
    assert response.json()["data_root"] == str(allowed.resolve())
    for action in ("bind-dataset", "discover-data"):
        denied = client.post(f"/api/projects/{project_id}/{action}", params={
            "dataset_id": "project-local-data", "data_root": str(escaped),
        })
        assert denied.status_code == 403
    assert client.get("/api/local-folders", params={"path": str(escaped)}).status_code == 403


def test_create_project_receipt_omits_guided_action_when_disabled(monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("FNIRS_GUIDED_TASK", "0")
    response = TestClient(app).post("/api/projects", json={"name": "No guided action"})
    assert response.status_code == 200
    assert response.json()["next_request"] is None


def test_list_projects():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    client.post("/api/projects", json={"name": "P1"})
    client.post("/api/projects", json={"name": "P2"})
    resp = client.get("/api/projects")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


def test_discover_project_local_data_root(tmp_path):
    from fastapi.testclient import TestClient

    dataset_root = tmp_path / "local-study"
    nirs_dir = dataset_root / "sub-01" / "nirs"
    nirs_dir.mkdir(parents=True)
    (dataset_root / "participants.tsv").write_text("participant_id\tinclude\nsub-01\t1\n", encoding="utf-8")
    (nirs_dir / "sub-01_task-rest_nirs.snirf").write_bytes(b"snirf")
    (nirs_dir / "sub-01_task-rest_events.tsv").write_text("onset\tduration\n0\t1\n", encoding="utf-8")

    client = TestClient(app)
    project = client.post(
        "/api/projects",
        json={"name": "Local Data", "data_root": str(dataset_root)},
    ).json()
    response = client.post(
        f"/api/projects/{project['id']}/discover-data",
        params={"dataset_id": "project-local-data"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["dataset_id"] == "project-local-data"
    assert body["runs"] == 1
    assert body["local_root"] == str(dataset_root.resolve())


def test_discover_project_local_data_subdir(tmp_path):
    from fastapi.testclient import TestClient

    project_root = tmp_path / "project-data"
    dataset_root = project_root / "raw" / "study-a"
    nirs_dir = dataset_root / "sub-01" / "nirs"
    nirs_dir.mkdir(parents=True)
    (dataset_root / "participants.tsv").write_text("participant_id\tinclude\nsub-01\t1\n", encoding="utf-8")
    (nirs_dir / "sub-01_task-rest_nirs.snirf").write_bytes(b"snirf")
    (nirs_dir / "sub-01_task-rest_events.tsv").write_text("onset\tduration\n0\t1\n", encoding="utf-8")

    client = TestClient(app)
    project = client.post(
        "/api/projects",
        json={"name": "Local Data Subdir", "data_root": str(project_root)},
    ).json()
    response = client.post(
        f"/api/projects/{project['id']}/discover-data",
        params={"dataset_id": "project-local-data", "data_path": "raw/study-a"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["runs"] == 1
    assert body["local_root"] == str(dataset_root.resolve())


def test_list_project_data_folders_returns_relative_paths(tmp_path):
    from fastapi.testclient import TestClient

    project_root = tmp_path / "project-data"
    (project_root / "raw" / "study-a").mkdir(parents=True)
    (project_root / "derivatives").mkdir()

    client = TestClient(app)
    project = client.post(
        "/api/projects",
        json={"name": "Folder List", "data_root": str(project_root)},
    ).json()

    response = client.get(f"/api/projects/{project['id']}/data-folders")
    assert response.status_code == 200
    body = response.json()
    assert body["parent"] == ""
    assert {folder["path"] for folder in body["folders"]} == {"derivatives", "raw"}

    child_response = client.get(f"/api/projects/{project['id']}/data-folders", params={"parent": "raw"})
    assert child_response.status_code == 200
    assert child_response.json()["folders"][0]["path"] == "raw/study-a"


def test_data_workspace_reopens_saved_revision_before_flow_compile(tmp_path):
    from fastapi.testclient import TestClient

    root = tmp_path / "project-data"
    recordings = root / "study-a" / "sub-01" / "nirs"
    recordings.mkdir(parents=True)
    (recordings / "sub-01_task-rest_nirs.snirf").write_bytes(b"snirf")
    (root / "study-a" / "participants.tsv").write_text("participant_id\nsub-01\n", encoding="utf-8")
    (root / "metadata").mkdir()
    (root / "metadata" / "cohort.csv").write_text(
        "sid,keep,cohort,other\nsub-01,1,Control,Test\n", encoding="utf-8"
    )
    client = TestClient(app)
    created = client.post("/api/projects", json={"name": "Data workspace reopen", "data_root": str(root)}).json()
    project = f"/api/projects/{created['id']}"
    response = client.post(
        f"{project}/discover-data", params={"dataset_id": "project-local-data", "data_path": "study-a"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["participant_table_paths"] == ["study-a/participants.tsv"]
    initial = client.get(f"{project}/data-workspace").json()
    assert initial["discovery"]["dataset_path"] == "study-a"
    assert initial["participant_table"] is None

    settings = {"path": "metadata/cohort.csv", "id_column": "sid", "include_column": "keep", "group_column": "cohort"}
    imported = client.post(f"{project}/participant-table", json=settings)
    assert imported.status_code == 200, imported.text
    saved_revision = client.get(project).json()["revision"]
    assert not client.get(f"{project}/status").json()["compiled"]
    assert not client.get(f"{project}/status").json()["data_discovered"]
    opened = client.get(f"{project}/data-workspace").json()
    assert opened["participant_table"] == imported.json()
    assert opened["participant_table"]["table_path"] == settings["path"]
    assert opened["participant_table"]["validation_report"]["join_preview"]["matched_subjects"] == ["sub-01"]
    assert client.get(project).json()["revision"] == saved_revision

    second_recordings = root / "study-b" / "sub-02" / "nirs"
    second_recordings.mkdir(parents=True)
    (second_recordings / "sub-02_task-rest_nirs.snirf").write_bytes(b"snirf")
    second = client.post(
        f"{project}/discover-data", params={"dataset_id": "project-local-data", "data_path": "study-b"}
    )
    assert second.status_code == 200, second.text
    assert client.get(f"{project}/data-workspace").json()["participant_table"] is None
    newer = client.post(f"{project}/participant-table", json={**settings, "group_column": "other"})
    assert newer.status_code == 200, newer.text
    assert (
        client.get(f"{project}/data-workspace").json()["participant_table"]["column_role_map"]["group_column"]
        == "other"
    )
    restored = client.post(f"{project}/bundle/restore/{saved_revision}",
                           params={"base_revision": client.get(project).json()["revision"]})
    assert restored.status_code == 200, restored.text
    assert client.get(f"{project}/data-workspace").json() == opened
    assert client.get(f"{project}/raw-recordings").json() == ["sub-01/nirs/sub-01_task-rest_nirs.snirf"]

    initialized = client.post(f"{project}/history/initialize")
    assert initialized.status_code == 200, initialized.text
    branch = client.post(f"{project}/history/branches", json={"name": "workspace-check"})
    assert branch.status_code == 200, branch.text
    checked_out = client.post(f"{project}/history/checkout", json={"target": "workspace-check"})
    assert checked_out.status_code == 200, checked_out.text
    assert client.get(f"{project}/data-workspace").json() == opened


def test_list_local_folders_returns_server_paths(tmp_path, monkeypatch):
    from dataclasses import replace

    from fastapi.testclient import TestClient

    child = tmp_path / "BIDS-NIRS-Tapping-master"
    child.mkdir()

    client = TestClient(app)
    with monkeypatch.context() as scoped:
        scoped.setitem(app.state._state, "settings", replace(app.state.settings, allowed_path_roots=(child.resolve(),)))
        roots = client.get("/api/local-folders").json()["folders"]
        assert roots[0]["path"] == str(child.resolve())
        response = client.get("/api/local-folders", params={"path": str(tmp_path)})
        assert response.status_code == 403
    response = client.get("/api/local-folders", params={"path": str(tmp_path)})
    assert response.status_code == 200
    body = response.json()
    assert body["current"] == str(tmp_path.resolve())
    assert any(folder["path"] == str(child.resolve()) for folder in body["folders"])

    check = client.get("/api/local-folders", params={"path": str(tmp_path), "check_only": True})
    assert check.status_code == 200
    assert check.json()["current"] == str(tmp_path.resolve())
    assert check.json()["folders"] == []

    file = tmp_path / "recording.snirf"
    file.touch()
    for invalid in ("relative/path", str(tmp_path / "missing"), str(file)):
        response = client.get("/api/local-folders", params={"path": invalid, "check_only": True})
        assert response.status_code == 422


def test_update_and_get_flow():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    flow = {"flow_id": "f1", "nodes": [], "edges": []}
    resp = _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})
    assert resp.status_code == 200

    resp = client.get(f"/api/projects/{pid}/flow")
    assert resp.status_code == 200
    assert resp.json()["flow_id"] == "f1"


def test_validate_flow():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    # Set a valid flow
    demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
    flow = json.loads(demo_path.read_text())
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})

    resp = client.post(f"/api/projects/{pid}/validate")
    assert resp.status_code == 200
    data = resp.json()
    assert "is_valid" in data


def test_compile_flow():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
    flow = json.loads(demo_path.read_text())
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})

    resp = client.post(f"/api/projects/{pid}/compile")
    assert resp.status_code == 200
    data = resp.json()
    assert data["steps"] > 0
    assert data["dag_layers"]
    assert sum(len(layer) for layer in data["dag_layers"]) == data["steps"]
    assert {"id", "atom_type", "operation"} <= set(data["dag_layers"][0][0])
    assert "node_type" not in data["dag_layers"][0][0]


def test_get_compile_result_rehydrates_from_disk(tmp_path):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Compile hydrate"}).json()
    pid = proj["id"]
    flow = json.loads((Path(__file__).parent.parent / "configs" / "demo_task_flow.json").read_text())
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})
    observer = ProjectStore(tmp_path)
    assert observer.get_flow(pid) is not None
    posted = client.post(f"/api/projects/{pid}/compile").json()

    with patch.object(api_module, "_store", observer):
        response = client.get(f"/api/projects/{pid}/compile")

    assert response.status_code == 200
    hydrated = response.json()
    assert hydrated["revision"] == posted["revision"]
    assert hydrated["steps"] == posted["steps"]
    assert hydrated["dag_layers"] == posted["dag_layers"]
    assert hydrated["output_files"] == posted["output_files"]


def test_discover_data_accepts_explicit_local_bids_root(tmp_path):
    from fastapi.testclient import TestClient

    dataset_root = tmp_path / "BIDS-NIRS-Tapping-master"
    nirs_dir = dataset_root / "sub-01" / "nirs"
    nirs_dir.mkdir(parents=True)
    (dataset_root / "participants.tsv").write_text("participant_id\tinclude\nsub-01\t1\n", encoding="utf-8")
    (nirs_dir / "sub-01_task-tapping_nirs.snirf").write_bytes(b"snirf")
    (nirs_dir / "sub-01_task-tapping_events.tsv").write_text("onset\tduration\n0\t1\n", encoding="utf-8")

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "Discover explicit root"}).json()["id"]
    response = client.post(
        f"/api/projects/{pid}/discover-data",
        params={"dataset_id": "bids-nirs-tapping", "data_root": str(dataset_root)},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["files"] >= 3
    assert body["runs"] == 1
    assert body["local_root"] == str(dataset_root.resolve())
    hydrated = client.get(f"/api/projects/{pid}/discover-data")
    assert hydrated.status_code == 200
    assert hydrated.json() == body


def test_design_history_endpoint_before_initialize_returns_empty_state():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "History Empty"}).json()

    resp = client.get(f"/api/projects/{proj['id']}/history")

    assert resp.status_code == 200
    assert resp.json() == {"head": None, "branches": [], "dirty": False}


def test_import_project_participant_table(tmp_path):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.projects import import_project_participant_table

    store = api_module.get_store()
    project_id = store.create("Participant metadata").id
    data_file = tmp_path / "run.snirf"
    data_file.write_bytes(b"test")
    compiled = store.get_output_dir(project_id) / "compiled"
    compiled.mkdir(parents=True, exist_ok=True)
    (compiled / "data_manifest.json").write_text(
        json.dumps(
            {
                "dataset_id": "participant-test",
                "subject_session_runs": [
                    {
                        "subject": "01",
                        "path": "run.snirf",
                        "uri": "external-data://participant-test/run.snirf",
                        "relative_path": "run.snirf",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    store.bind_dataset("participant-test", tmp_path)
    table = tmp_path / "participants.tsv"
    table.write_text("participant_id\tinclude\tgroup\nsub-01\t1\tcontrol\n", encoding="utf-8")

    body = import_project_participant_table(
        store,
        project_id,
        str(table),
        id_column="participant_id",
    )

    assert body is not None
    assert body["rows"] == 1
    assert body["validation_report"]["join_preview"]["matched_subjects"] == ["sub-01"]
    assert (compiled / "participant_table_manifest.json").exists()


def test_import_project_participant_table_persists_role_map(tmp_path):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.projects import import_project_participant_table

    store = api_module.get_store()
    project_id = store.create("Participant metadata roles").id
    compiled = store.get_output_dir(project_id) / "compiled"
    compiled.mkdir(parents=True, exist_ok=True)
    table = tmp_path / "participants.tsv"
    table.write_text(
        "subject_id\tkeep\tcohort\toutcome\tcenter\tdevice\tage\tvisit\twave\tfamily\tpair\trole\n"
        "sub-01\t1\tcontrol\t0\tA\tNIRx\t24\tses-01\tpre\tfam-1\tdyad-1\tparent\n",
        encoding="utf-8",
    )

    body = import_project_participant_table(
        store,
        project_id,
        str(table),
        id_column="subject_id",
        include_column="keep",
        group_column="cohort",
        label_column="outcome",
        site_column="center",
        scanner_column="device",
        covariate_columns=["age"],
        session_column="visit",
        timepoint_column="wave",
        pair_id_column="family",
        dyad_id_column="pair",
        participant_role_column="role",
    )

    assert body is not None
    assert body["column_role_map"] == {
        "id_column": "subject_id",
        "include_column": "keep",
        "group_column": "cohort",
        "label_column": "outcome",
        "site_column": "center",
        "scanner_column": "device",
        "covariate_columns": ["age"],
        "session_column": "visit",
        "timepoint_column": "wave",
        "pair_id_column": "family",
        "dyad_id_column": "pair",
        "participant_role_column": "role",
    }
    persisted = json.loads((compiled / "column_role_map.json").read_text(encoding="utf-8"))
    assert persisted["group_column"] == "cohort"
    assert persisted["covariate_columns"] == ["age"]


def test_project_status_survives_store_reload_and_requires_real_data(tmp_path):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "Persistent state"}).json()["id"]
    flow = json.loads((Path(__file__).parent.parent / "configs" / "demo_task_flow.json").read_text())
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})
    assert client.post(f"/api/projects/{pid}/validate").status_code == 200
    assert client.post(f"/api/projects/{pid}/compile").status_code == 200

    before = client.get(f"/api/projects/{pid}/status").json()
    assert before["validated"]
    assert before["compiled"]
    assert not before["data_discovered"]
    execution_response = client.post(f"/api/projects/{pid}/execute")
    assert execution_response.status_code == 409
    assert execution_response.json()["detail"] == {
        "code": "DATA_NOT_READY",
        "message": "DATA_NOT_READY: discover or relink at least one existing data run before execution",
        "stage": "execute",
        "recoverable": True,
        "suggested_action": "Discover or relink at least one existing data run",
    }

    api_module._store = ProjectStore(tmp_path)
    after = client.get(f"/api/projects/{pid}/status").json()
    assert after == before

    data_file = tmp_path / "sub-01_task-test.snirf"
    data_file.write_bytes(b"test")
    compiled = api_module.get_store().get_output_dir(pid) / "compiled"
    (compiled / "data_manifest.json").write_text(
        json.dumps(
            {
                "dataset_id": "status-test",
                "subject_session_runs": [
                    {
                        "subject": "01",
                        "run": "01",
                        "path": data_file.name,
                        "uri": f"external-data://status-test/{data_file.name}",
                        "relative_path": data_file.name,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    api_module.get_store().bind_dataset("status-test", tmp_path)
    ready = client.get(f"/api/projects/{pid}/status").json()
    assert ready["data_discovered"]
    assert ready["runnable_runs"] == 1


def test_project_status_reads_quarantine_from_compiled_dag():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "Local Atom status"}).json()["id"]
    flow = json.loads((Path(__file__).parent.parent / "configs" / "demo_task_flow.json").read_text())
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})
    assert client.post(f"/api/projects/{pid}/compile").status_code == 200

    compiled = app.state.store_provider().get_output_dir(pid) / "compiled"
    dag_path = compiled / "execution_dag.json"
    dag = json.loads(dag_path.read_text(encoding="utf-8"))
    dag["atoms"][0]["security_status"] = "quarantined"
    dag_path.write_text(json.dumps(dag), encoding="utf-8")

    status = client.get(f"/api/projects/{pid}/status").json()
    assert status["quarantined_atoms"] == [dag["atoms"][0]["atom_id"]]


def test_flow_edit_invalidates_compiled_actions():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Stale plan"}).json()
    pid = proj["id"]
    demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
    flow = json.loads(demo_path.read_text())
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})
    assert client.post(f"/api/projects/{pid}/compile").status_code == 200

    edited = dict(flow)
    edited["name"] = "Changed after compile"
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": edited})

    for endpoint in ("dry-run", "execute", "export-package"):
        response = client.post(f"/api/projects/{pid}/{endpoint}")
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "STALE_COMPILED_PLAN"
        assert response.json()["detail"]["stage"] in {"dry_run", "execute", "export"}


def test_compile_without_flow():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    resp = client.post(f"/api/projects/{pid}/compile")
    assert resp.status_code == 404


def test_create_snapshot():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    flow = {"flow_id": "f1", "nodes": [], "edges": []}
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})

    resp = client.post(f"/api/projects/{pid}/snapshots")
    assert resp.status_code == 200
    data = resp.json()
    assert "snapshot_id" in data
    assert data["revision"] >= 1


def test_project_bundle_status_and_restore():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Bundle"}).json()
    project_id = project["id"]
    flow_v1 = {"flow_id": "v1", "nodes": [], "edges": []}
    flow_v2 = {"flow_id": "v2", "nodes": [], "edges": []}
    _put_flow(client, f"/api/projects/{project_id}/flow", json={"flow": flow_v1})
    _put_flow(client, f"/api/projects/{project_id}/flow", json={"flow": flow_v2})

    status = client.get(f"/api/projects/{project_id}/bundle")
    assert status.status_code == 200
    assert status.json()["integrity_status"] == "verified"
    assert status.json()["revision"] == 3
    assert status.json()["package_path"].endswith(".fnirsflow")

    endpoint = f"/api/projects/{project_id}/bundle/restore/2"
    assert client.post(endpoint).status_code == 422
    assert client.post(endpoint, params={"base_revision": 2}).status_code == 409
    assert client.get(f"/api/projects/{project_id}/flow").json()["flow_id"] == "v2"
    restored = client.post(endpoint, params={"base_revision": 3})
    assert restored.status_code == 200
    assert restored.json()["revision"] == 4
    assert client.get(f"/api/projects/{project_id}/flow").json()["flow_id"] == "v1"


def test_bundle_revision_labels_survive_save_restore_and_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    monkeypatch.setattr(api_module, "_store", ProjectStore(tmp_path))
    client = TestClient(app)
    project_id = client.post("/api/projects", json={"name": "Labeled history"}).json()["id"]
    history = f"/api/projects/{project_id}/version-history"
    label_url = f"{history}/1/label"
    assert client.put(label_url, json={"label": "  "}).status_code == 422
    assert client.put(f"{history}/99/label", json={"label": "Missing"}).status_code == 404
    label = "Baseline \u03b1"
    named = client.put(label_url, json={"label": f"  {label}  "})
    assert named.status_code == 200
    assert named.json()["label"] == label
    assert named.json()["current"] is True
    assert client.get(f"/api/projects/{project_id}").json()["revision"] == 1

    _put_flow(client, f"/api/projects/{project_id}/flow", json={"flow": {"flow_id": "v2", "nodes": [], "edges": []}})
    restored = client.post(f"/api/projects/{project_id}/bundle/restore/1", params={"base_revision": 2})
    assert restored.json()["revision"] == 3
    monkeypatch.setattr(api_module, "_store", ProjectStore(tmp_path))
    versions = client.get(history).json()
    assert [(entry["revision"], entry["label"]) for entry in versions] == [(3, None), (2, None), (1, label)]
    assert versions[0]["reason"] == "restored_revision_1"
    assert client.put(label_url, json={"label": None}).json()["label"] is None
    assert client.get(history).json()[-1]["label"] is None


def test_project_creation_key_reuses_the_saved_project_after_restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    client = TestClient(app)
    endpoint = "/api/projects/creation/receipt"
    headers = {"Idempotency-Key": "create-project-key-01"}
    payload = {"name": "Public fixture", "data_root": str(tmp_path / "dataset")}
    (tmp_path / "dataset").mkdir()
    (tmp_path / "other").mkdir()
    missing = client.get(endpoint, headers=headers)
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "PROJECT_CREATION_NOT_FOUND"
    created = client.post("/api/projects", json=payload, headers=headers)
    assert created.status_code == 200
    project_id = created.json()["id"]

    monkeypatch.setattr(api_module, "_store", ProjectStore(tmp_path))
    recovered = client.get(endpoint, headers=headers)
    assert recovered.status_code == 200
    assert recovered.json()["id"] == project_id
    assert recovered.json()["data_root"] == payload["data_root"]
    assert recovered.json()["next_request"] == created.json()["next_request"]
    replayed = client.post("/api/projects", json=payload, headers=headers)
    assert replayed.status_code == 200 and replayed.json()["id"] == project_id
    conflict = client.post("/api/projects", json={**payload, "data_root": str(tmp_path / "other")}, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "PROJECT_CREATION_CONFLICT"
    assert [row["id"] for row in client.get("/api/projects").json()] == [project_id]

    started = client.post(f"/api/projects/{project_id}/guided-task", json={"mode": "own", "revision": 1})
    assert started.status_code == 200
    current = client.get(endpoint, headers=headers).json()
    assert current["id"] == project_id and current["next_request"]["action"] == "read_task_state"


def test_project_creation_keys_are_consistent_across_two_stores(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    first, second = ProjectStore(tmp_path), ProjectStore(tmp_path)

    def create(store, key):
        return store.create(key, data_root=str(tmp_path / key), creation_key=key)

    with ThreadPoolExecutor(max_workers=4) as pool:
        one = pool.submit(create, first, "same-project-key-01")
        two = pool.submit(create, second, "same-project-key-01")
        three = pool.submit(create, second, "other-project-key-02")
        assert one.result().id == two.result().id != three.result().id
    assert first.get_created_project("other-project-key-02").data_root == str(tmp_path / "other-project-key-02")
    assert len(first.list_all()) == 2

    original_persist = first._persist

    def fail_before_publish(*args, **kwargs):
        raise OSError("interrupted before bundle publication")

    monkeypatch.setattr(first, "_persist", fail_before_publish)
    with pytest.raises(OSError, match="before bundle publication"):
        create(first, "unfinished-key-03")
    assert first.get_created_project("unfinished-key-03") is None
    assert second.get_created_project("unfinished-key-03") is None
    monkeypatch.setattr(first, "_persist", original_persist)
    resumed = create(second, "unfinished-key-03")
    assert first.get_created_project("unfinished-key-03").id == resumed.id
    assert len(first.list_all()) == 3


def test_create_project_validation():
    """Test project creation validation."""
    from fastapi.testclient import TestClient

    client = TestClient(app)

    # Empty name should fail
    resp = client.post("/api/projects", json={"name": ""})
    assert resp.status_code == 422

    # Missing name should fail
    resp = client.post("/api/projects", json={})
    assert resp.status_code == 422


def test_create_project_with_local_path_in_description_returns_a_safe_request(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    fields = {"name": "Portable task", "data_root": str(tmp_path)}
    response = client.post("/api/projects", json={**fields, "description": "Analyze /tmp/task-glm"})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "PROJECT_DESCRIPTION_NOT_PORTABLE"
    assert detail["field"] == "description"
    assert detail["next_request"] == {
        "action": "create_project", "method": "POST", "path": "/api/projects", "body": fields,
    }
    assert client.get("/api/projects").json() == []
    assert not list((tmp_path / ".workspaces").glob("*"))
    created = client.post(detail["next_request"]["path"], json=detail["next_request"]["body"])
    assert created.status_code == 200, created.text
    assert created.json()["data_root"] == str(tmp_path)


def test_get_nonexistent_project():
    """Test getting a project that doesn't exist."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/projects/nonexistent-id")
    assert resp.status_code == 404


def test_delete_project():
    """Test deleting a project."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "ToDelete"}).json()
    pid = proj["id"]

    # Note: DELETE endpoint may not be implemented
    resp = client.delete(f"/api/projects/{pid}")
    # Accept 200 (implemented) or 405 (not implemented)
    assert resp.status_code in (200, 405)


def test_update_flow_validation():
    """Test flow update validation."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    # Invalid flow format
    resp = _put_flow(client, f"/api/projects/{pid}/flow", json={"invalid": "data"})
    assert resp.status_code == 422


def test_validate_invalid_flow():
    """Test validation of invalid flow."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    # Set an invalid flow
    invalid_flow = {"flow_id": "f1", "nodes": [{"id": "n1"}], "edges": [{"source": "n1", "target": "n2"}]}
    project = f"/api/projects/{pid}"
    saved = _put_flow(client, f"{project}/flow", json={"flow": invalid_flow})
    assert saved.status_code == 200
    version = saved.json()["flow_version"]

    resp = client.post(f"{project}/validate")
    assert resp.status_code == 200
    data = resp.json()
    assert "errors" in data
    assert not data["is_valid"]
    revision = client.get(project).json()["revision"]
    assert client.get(f"{project}/validate").json() == {"flow_version": version, "result": data}
    assert client.get(project).json()["revision"] == revision

    updated = _put_flow(client, f"{project}/flow", json={"flow": {**invalid_flow, "edges": []}})
    assert updated.status_code == 200
    assert client.get(f"{project}/validate").json() == {
        "flow_version": updated.json()["flow_version"],
        "result": None,
    }


def test_validation_preview_is_read_only_and_save_records_the_current_report(minimal_flow_dict):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project_id = client.post("/api/projects", json={"name": "Live Checks"}).json()["id"]
    project = f"/api/projects/{project_id}"
    invalid = {**minimal_flow_dict, "edges": []}
    saved = _put_flow(client, f"{project}/flow", json={"flow": invalid})
    assert saved.status_code == 200
    revision = client.get(project).json()["revision"]
    before = client.get(f"{project}/validate").json()
    preview = client.post(f"{project}/validate-preview", json={"flow": minimal_flow_dict, "update_validation": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["is_valid"]
    assert client.get(f"{project}/validate").json() == before
    assert client.get(f"{project}/flow").json()["edges"] == []
    assert client.get(project).json()["revision"] == revision

    saved = _put_flow(client, f"{project}/flow", json={"flow": minimal_flow_dict, "update_validation": True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["validation"] == preview.json()
    assert client.get(f"{project}/validate").json() == {
        "flow_version": saved.json()["flow_version"], "result": preview.json(),
    }
    assert client.get(project).json()["revision"] == revision + 1


def test_backend_diagnostics():
    """Test backend diagnostics endpoint."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/backends")
    assert resp.status_code == 200
    data = resp.json()
    # §9.1: /api/backends returns list of backend descriptions
    assert isinstance(data, list)
    assert data
    assert {"backend_id", "is_available", "is_loaded"} <= set(data[0])

    openapi = client.get("/openapi.json").json()
    schema = openapi["paths"]["/api/backends"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["type"] == "array"


def test_progress_events_have_attempt_scoped_monotonic_sequence():
    import fnirs_flow.api.app as api_module

    api_module._progress_events.clear()
    api_module._progress_sequences.clear()
    api_module.push_progress("p1", {"type": "atom_started", "attempt_id": "a1"})
    api_module.push_progress("p1", {"type": "atom_completed", "attempt_id": "a1"})
    api_module.push_progress("p1", {"type": "execution_started", "attempt_id": "a2"})

    events = api_module._progress_events["p1"]
    assert [event["sequence"] for event in events] == [1, 2, 1]


def test_connected_progress_stream_keeps_receiving_events_after_buffer_wrap(monkeypatch):
    import asyncio
    import json

    from fastapi import FastAPI, Request

    from fnirs_flow.api.routers.progress import ProgressBuffer, progress_stream

    monkeypatch.setattr("fnirs_flow.api.routers.progress._MAX_PROJECTS", 2)

    async def read_progress():
        app = FastAPI()
        buffer = ProgressBuffer(limit=2)
        app.state.progress_buffer = buffer
        request = Request({"type": "http", "app": app})
        for event_type in ("started", "processing"):
            buffer.push("p1", {"type": event_type, "attempt_id": "a1"})
        response = await progress_stream("p1", request)
        iterator = response.body_iterator

        async def next_batch():
            chunk = await asyncio.wait_for(anext(iterator), timeout=2)
            return [json.loads(frame.removeprefix("data: ")) for frame in chunk.split("\n\n") if frame]

        try:
            assert [event["type"] for event in await next_batch()] == ["started", "processing"]
            buffer.push("p2", {"type": "unrelated", "attempt_id": "a3"})
            buffer.push("p1", {"type": "completed", "attempt_id": "a1"})
            buffer.push("p1", {"type": "started", "attempt_id": "a2"})
            assert [event["sequence"] for event in await next_batch()] == [3, 1]
            buffer.push("p3", {"type": "unrelated", "attempt_id": "a4"})
            buffer.push("p1", {"type": "resumed", "attempt_id": "a2"})
            assert [event["type"] for event in await next_batch()] == ["resumed"]
        finally:
            await iterator.aclose()

    asyncio.run(read_progress())


def test_atom_templates():
    """Test atom templates endpoint."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/atom-templates")
    assert resp.status_code == 200
    templates = resp.json()
    assert isinstance(templates, (dict, list))
    assert isinstance(templates, list)
    assert all(template["input_ports"] or template["output_ports"] for template in templates)
    non_user_keys = {
        "source_kind",
        "readiness_status",
        "execution_scope",
        "source_atom_id",
        "source_study_id",
        "target_flow_slot",
        "scenario",
        "execution_readiness",
        "missing_for_execution",
        "confidence",
        "review_required",
        "verification_status",
        "method_note",
        "accuracy_caveat",
    }
    assert all(not (set(template["default_config"]) & non_user_keys) for template in templates)
    assert all(template["default_readiness_status"] for template in templates)
    assert all(template["default_execution_scope"] for template in templates)
    study_design = next(template for template in templates if template["id"] == "study_design")
    assert study_design["default_config"]["design_type"] == "block"
    assert set(study_design["default_config"]) >= {"design_type", "conditions", "contrasts"}
    assert study_design["output_ports"] == [{"name": "design_spec", "schema": "DesignSpec", "required": True}]
    assert study_design["parameter_options"]["design_type"] == [
        "block",
        "event",
        "mixed",
        "two_sample_t",
        "paired_t",
        "one_sample_t",
        "anova",
        "regression",
    ]
    assert study_design["parameter_specs"]["design_type"]["control"] == "select"
    bandpass = next(template for template in templates if template["id"] == "bandpass_filter")
    assert bandpass["parameter_specs"]["l_freq"] == {"type": "number", "control": "number", "minimum": 0}
    assert set(bandpass["operation_contract"]["handler_backends"]) == {"mne_nirs"}
    assert bandpass["operation_contract"]["execution_scope"] == "run"
    bids_import = next(template for template in templates if template["id"] == "bids_import")
    assert bids_import["parameter_specs"]["bids_dir"]["control"] == "path"
    assert bids_import["parameter_specs"]["bids_dir"].get("required") is not False
    reader = next(template for template in templates if template["id"] == "omm_reader")
    assert reader["parameter_specs"]["inf_path"]["required"] is False
    assert reader["parameter_specs"]["path"].get("required") is not False
    channels = next(template for template in templates if template["id"] == "select_channels")
    assert channels["parameter_specs"]["include_channels"]["required"] is False


def test_atom_registry_status_exposes_local_composition_state():
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/api/atom-registry-status")
    assert response.status_code == 200
    state = response.json()
    assert state["total_templates"] >= state["handwritten_templates"]
    assert "local_atoms_dir" in state
    assert "local_errors" in state


def test_empty_marker_specs():
    """Test empty marker specs endpoint."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/empty-marker-specs")
    assert resp.status_code == 200
    specs = resp.json()
    assert isinstance(specs, list)
    assert any(spec["atom_id"] == "empty_preprocessing" for spec in specs)
    assert all(spec["input_schema"] and spec["output_schema"] for spec in specs)


def test_flow_checklists():
    """Test guided flow checklist endpoints."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/flow-checklists")
    assert resp.status_code == 200
    summaries = resp.json()
    assert any(item["scenario_id"] == "task_glm" for item in summaries)
    assert any(item["scenario_id"] == "ml_classification" for item in summaries)

    detail = client.get("/api/flow-checklists/task_glm")
    assert detail.status_code == 200
    payload = detail.json()
    assert payload["scenario_id"] == "task_glm"
    assert payload["version"]
    assert payload["steps"][0]["slot_id"] == "data_input"
    assert payload["steps"][1]["input_requirements"] == ["DataManifest"]
    assert payload["steps"][-1]["default_template_id"]

    missing = client.get("/api/flow-checklists/unknown")
    assert missing.status_code == 404


def test_cors_headers():
    """Test CORS headers are present."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    # CORS should be handled
    assert resp.status_code in (200, 405)
    assert "access-control-allow-origin" in resp.headers


def test_request_size_limit():
    """Test request size limit."""
    from fastapi.testclient import TestClient

    client = TestClient(app)

    # Create a large payload (under 1MB FlowUpdate limit)
    large_flow = {"flow_id": "f1", "nodes": [{"id": f"n{i}"} for i in range(10000)], "edges": []}

    resp = client.post("/api/projects", json={"name": "Test"})
    pid = resp.json()["id"]

    # This should work (under 1MB)
    resp = _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": large_flow})
    assert resp.status_code == 200


def test_remote_api_without_key_is_rejected():
    from fastapi.testclient import TestClient

    client = TestClient(app, client=("203.0.113.10", 50000))
    assert client.get("/api/health").status_code == 200
    resp = client.get("/api/projects")
    assert resp.status_code == 403
    assert "FNIRS_API_KEY" in resp.json()["detail"]


def test_participant_table_api_rejects_path_outside_allowed_roots(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project_root = tmp_path / "project-data"
    project_root.mkdir()
    pid = client.post(
        "/api/projects",
        json={"name": "Path Guard", "data_root": str(project_root)},
    ).json()["id"]
    outside_root = tmp_path.parent / f"{tmp_path.name}_outside_allowed_roots"
    table = outside_root / "participants.tsv"
    table.parent.mkdir()
    table.write_text("participant_id\tinclude\nsub-01\t1\n", encoding="utf-8")
    resp = client.post(
        f"/api/projects/{pid}/participant-table",
        json={"path": str(table), "id_column": "participant_id"},
    )
    assert resp.status_code == 422
    assert "project-relative" in resp.json()["detail"]["message"]


@pytest.mark.parametrize(("suffix", "delimiter"), [("tsv", "\t"), ("csv", ",")])
def test_participant_table_api_accepts_project_relative_path(tmp_path, suffix, delimiter):
    from fastapi.testclient import TestClient

    project_root = tmp_path / "project-data"
    project_root.mkdir()
    path = f"participants.{suffix}"
    (project_root / path).write_text(
        f"participant_id{delimiter}include{delimiter}group\nsub-01{delimiter}1{delimiter}control\n",
        encoding="utf-8",
    )

    client = TestClient(app)
    pid = client.post(
        "/api/projects",
        json={"name": "Relative Participant Table", "data_root": str(project_root)},
    ).json()["id"]
    resp = client.post(
        f"/api/projects/{pid}/participant-table",
        json={"path": path, "id_column": "participant_id"},
    )

    assert resp.status_code == 200
    assert resp.json()["rows"] == 1


def test_raw_timeline_only_reads_snirf_in_the_project_discovery(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    dataset = tmp_path / "raw-data"
    nirs = dataset / "sub-01" / "nirs"
    nirs.mkdir(parents=True)
    recording = nirs / "sub-01_task-test_nirs.snirf"
    recording.touch()
    outside = tmp_path / "other.snirf"
    outside.touch()
    (nirs / "sub-01_task-other_nirs.snirf").symlink_to(outside)
    project = client.post("/api/projects", json={"name": "Raw inspection", "data_root": str(dataset)}).json()
    scope = f"/api/projects/{project['id']}"
    assert client.post(f"{scope}/discover-data", params={"dataset_id": "project-local-data"}).status_code == 200
    relative = recording.relative_to(dataset).as_posix()
    assert relative in client.get(f"{scope}/raw-recordings").json()
    route = f"{scope}/raw-recordings/timeline"
    for path in (str(recording), "../other.snirf", "sub-01/nirs/sub-01_task-other_nirs.snirf"):
        assert client.get(route, params={"recording": path}).status_code == 404


def test_flow_api_rejects_absolute_import_atom_path():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = client.post("/api/projects", json={"name": "Flow Path Guard"}).json()["id"]
    flow = {
        "flow_id": "guard",
        "nodes": [
            {
                "id": "n1",
                "atom_type": "data_import",
                "operation": "snirf_reader",
                "config": {"file_path": "C:/data/run.snirf"},
            }
        ],
        "edges": [],
    }

    resp = _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})

    assert resp.status_code == 422
    assert "project-relative" in resp.json()["detail"]["message"]


def test_sequential_project_creation():
    """Test creating multiple projects sequentially."""
    from fastapi.testclient import TestClient

    client = TestClient(app)

    # Create multiple projects
    project_ids = []
    for i in range(5):
        resp = client.post("/api/projects", json={"name": f"Project {i}"})
        assert resp.status_code == 200
        project_ids.append(resp.json()["id"])

    # List all projects
    resp = client.get("/api/projects")
    assert resp.status_code == 200
    assert len(resp.json()) == 5


def test_flow_snapshot_and_restore():
    """Test flow snapshot and restore functionality."""
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "Test"}).json()
    pid = proj["id"]

    # Set initial flow
    flow1 = {"flow_id": "v1", "nodes": [], "edges": []}
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow1})

    # Create snapshot
    resp = client.post(f"/api/projects/{pid}/snapshots")
    assert resp.json()["snapshot_id"]

    # Update flow
    flow2 = {"flow_id": "v2", "nodes": [{"id": "n1"}], "edges": []}
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow2})

    # Verify flow was updated
    resp = client.get(f"/api/projects/{pid}/flow")
    assert resp.json()["flow_id"] == "v2"


class TestAIDraftWorkflow:
    def test_generate_draft_does_not_overwrite_flow(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Draft Test"})
        pid = resp.json()["id"]

        # Set initial flow
        flow1 = {"flow_id": "original", "nodes": [], "edges": []}
        _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow1})

        # Generate AI draft
        resp = client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "draft_pending"

        # Original flow should be unchanged
        resp = client.get(f"/api/projects/{pid}/flow")
        assert resp.json()["flow_id"] == "original"

    def test_confirm_draft_applies_flow(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Confirm Test"})
        pid = resp.json()["id"]

        # Generate and confirm draft
        client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})
        rejected = client.post(f"/api/projects/{pid}/ai/confirm-draft")
        assert rejected.status_code == 422
        draft = client.get(f"/api/projects/{pid}/ai/draft").json()["draft"]
        resp = client.post(f"/api/projects/{pid}/ai/confirm-draft", json={
            "draft_id": draft["flow_id"],
            "confirmed_parameters": draft["metadata"]["ai_generation"]["requires_user_confirmation"],
            "confirmed_by": "Reviewer",
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "draft_confirmed"

        # Flow should now be the draft
        resp = client.get(f"/api/projects/{pid}/flow")
        assert "ai_generation" in resp.json().get("metadata", {})

    def test_stale_review_cannot_replace_a_newer_flow(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        pid = client.post("/api/projects", json={"name": "Stale Draft"}).json()["id"]
        url = f"/api/projects/{pid}"
        assert client.post(f"{url}/ai/draft-flow", json={"scenario": "task"}).status_code == 200
        draft = client.get(f"{url}/ai/draft").json()["draft"]
        saved = _put_flow(client, f"{url}/flow", json={"flow": {"flow_id": "newer", "nodes": [], "edges": []}})
        assert saved.status_code == 200
        rejected = client.post(f"{url}/ai/confirm-draft", json={
            "draft_id": draft["flow_id"],
            "confirmed_parameters": draft["metadata"]["ai_generation"]["requires_user_confirmation"],
            "confirmed_by": "Reviewer",
        })
        assert rejected.status_code == 409
        assert client.get(f"{url}/flow").json()["flow_id"] == "newer"

    def test_processed_hb_draft_keeps_processed_input_branch(self):
        from fastapi.testclient import TestClient

        from fnirs_flow.application.flow_use_cases import load_example_flow

        client = TestClient(app)
        pid = client.post("/api/projects", json={"name": "Processed Draft"}).json()["id"]
        url = f"/api/projects/{pid}"
        original = load_example_flow("vendor_processed_hb_flow.json")
        assert _put_flow(client, f"{url}/flow", json={"flow": original}).status_code == 200
        assert client.post(f"{url}/ai/draft-flow", json={"scenario": "task"}).status_code == 200
        draft = client.get(f"{url}/ai/draft").json()["draft"]
        assert draft["data_semantics"] == original["data_semantics"]
        expected_operations = [item["operation"] for item in original["flow_atoms"]]
        assert [item["operation"] for item in draft["flow_atoms"]] == expected_operations
        assert client.post(f"{url}/ai/validate-draft").json()["valid"] is True

    def test_reviewed_confirmation_records_human_audit_metadata(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Reviewed Draft Test"})
        pid = resp.json()["id"]

        client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})
        draft = client.get(f"/api/projects/{pid}/ai/draft").json()["draft"]
        required = draft["metadata"]["ai_generation"]["requires_user_confirmation"]
        resp = client.post(
            f"/api/projects/{pid}/ai/confirm-draft",
            json={"draft_id": draft["flow_id"], "confirmed_parameters": required, "confirmed_by": "Reviewer"},
        )

        assert resp.status_code == 200
        assert resp.json()["confirmed_count"] == len(required)
        flow = client.get(f"/api/projects/{pid}/flow").json()
        ai = flow["metadata"]["ai_generation"]
        assert ai["confirmed_parameters"] == required
        assert ai["confirmed_by"] == "Reviewer"
        assert ai["confirmed_at"]
        assert len(ai["confirmed_flow_sha256"]) == 64
        assert ai["not_used_for_execution"] is True
        assert resp.json()["flow"]["flow_id"] == flow["flow_id"]

    @pytest.mark.parametrize(
        ("items", "code"),
        [("missing", "AI_CONFIRMATIONS_INCOMPLETE"), ("unexpected", "AI_CONFIRMATIONS_UNEXPECTED")],
    )
    def test_reviewed_confirmation_requires_exact_items(self, items, code):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Incomplete Review Test"})
        pid = resp.json()["id"]
        client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})
        draft = client.get(f"/api/projects/{pid}/ai/draft").json()["draft"]
        required = draft["metadata"]["ai_generation"]["requires_user_confirmation"]
        submitted = [] if items == "missing" else required + ["unlisted item"]

        resp = client.post(
            f"/api/projects/{pid}/ai/confirm-draft",
            json={"draft_id": draft["flow_id"], "confirmed_parameters": submitted, "confirmed_by": "Reviewer"},
        )

        assert resp.status_code == 422
        assert resp.json()["detail"]["code"] == code
        assert client.get(f"/api/projects/{pid}/ai/draft").status_code == 200

    def test_confirmation_cannot_apply_a_replacement_draft_from_another_worker(self, tmp_path):
        from fastapi.testclient import TestClient

        import fnirs_flow.api.app as api_module

        client = TestClient(app)
        project_id = client.post("/api/projects", json={"name": "Review current draft"}).json()["id"]
        api_module.get_store().save_draft(project_id, {"flow_id": "first", "name": "First draft"})
        url = f"/api/projects/{project_id}/ai"
        assert client.get(f"{url}/draft").json()["draft"]["flow_id"] == "first"
        from fnirs_flow.ai.draft_generator import generate_draft_flow

        latest = generate_draft_flow("task")
        latest["flow_id"] = "latest"
        latest["metadata"]["ai_generation"]["requires_user_confirmation"] = ["dataset"]
        del latest["metadata"]["ai_generation"]["parameter_review_items"]
        ProjectStore(tmp_path).save_draft(project_id, latest)

        review = {"confirmed_by": "reviewer@example.org", "confirmed_parameters": ["dataset"]}
        for body in (review, {**review, "draft_id": ""}):
            rejected = client.post(f"{url}/confirm-draft", json=body)
            assert rejected.status_code == 422
        rejected = client.post(f"{url}/confirm-draft", json={**review, "draft_id": "first"})
        assert rejected.status_code == 409
        assert rejected.json()["detail"]["code"] == "AI_DRAFT_STALE"
        assert client.get(f"{url}/draft").json()["draft"]["flow_id"] == "latest"
        latest = client.get(f"{url}/draft").json()["draft"]
        required = latest["metadata"]["ai_generation"]["requires_user_confirmation"]
        assert "Confirm n_beer_lambert_law.ppf = 6.0" in required
        assert client.post(f"{url}/confirm-draft", json={**review, "draft_id": "latest"}).status_code == 422
        confirmed = client.post(f"{url}/confirm-draft", json={
            **review, "draft_id": "latest", "confirmed_parameters": required,
        })
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["flow_id"] == "latest"
        assert confirmed.json()["confirmed_count"] == len(required)

    @pytest.mark.parametrize("intervening_write", ["replace_draft", "discard_new_draft", "edit_flow"])
    def test_slow_generation_cannot_overwrite_a_newer_project_revision(self, monkeypatch, intervening_write):
        from fastapi.testclient import TestClient

        from fnirs_flow.api.routers import ai

        started = Event()
        release = Event()
        generation_inputs = ai._draft_generation_inputs

        def delay_first_request(body, settings):
            if body["study_name"] == "Slow draft":
                started.set()
                assert release.wait(10)
            return generation_inputs(body, settings)

        monkeypatch.setattr(ai, "_draft_generation_inputs", delay_first_request)
        client = TestClient(app)
        project_id = client.post("/api/projects", json={"name": "Concurrent review"}).json()["id"]
        url = f"/api/projects/{project_id}"
        generation_url = f"{url}/ai/draft-flow"

        with ThreadPoolExecutor(max_workers=1) as executor:
            older = executor.submit(
                TestClient(app).post, generation_url, json={"scenario": "task", "study_name": "Slow draft"},
            )
            try:
                assert started.wait(10)
                if intervening_write == "edit_flow":
                    assert _put_flow(client, f"{url}/flow", json={"flow": {"flow_id": "edited"}}).status_code == 200
                else:
                    newer = client.post(generation_url, json={"scenario": "task", "study_name": "Fast draft"})
                    assert newer.status_code == 200, newer.text
                    newest_id = newer.json()["flow_id"]
                    if intervening_write == "discard_new_draft":
                        assert client.delete(f"{url}/ai/draft", params={"draft_id": newest_id}).status_code == 200
            finally:
                release.set()
            rejected = older.result(timeout=10)

        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["detail"]["code"] == "AI_DRAFT_STALE"
        pending = client.get(f"{url}/ai/draft")
        if intervening_write == "replace_draft":
            assert pending.json()["draft"]["flow_id"] == newest_id
        else:
            assert pending.status_code == 404

    def test_confirmed_parameters_block_compile_after_edit_and_can_be_reviewed_again(self, tmp_path):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        project_id = client.post("/api/projects", json={"name": "Review parameter values"}).json()["id"]
        url = f"/api/projects/{project_id}"
        generation = client.post(f"{url}/ai/draft-flow", json={"scenario": "task"})
        assert generation.status_code == 200, generation.text
        ai_generation = generation.json()["ai_generation"]
        body = {
            "draft_id": generation.json()["flow_id"],
            "confirmed_parameters": ai_generation["requires_user_confirmation"],
            "confirmed_by": "Reviewer",
        }
        assert client.post(f"{url}/ai/confirm-draft", json=body).status_code == 200

        flow = client.get(f"{url}/flow").json()
        approval = flow["metadata"]["ai_generation"]
        fingerprint = approval["confirmed_flow_sha256"]
        atom = next(atom for atom in flow["flow_atoms"] if atom["id"] == "n_filtering")
        atom["position"] = {"x": 424, "y": 129}
        flow["metadata"]["checklist"] = {
            "scenario_id": "task_glm", "updated_at": "2026-12-11T10:22:41Z", "recommendation_source": "flow_atoms",
        }
        mbll = next(atom for atom in flow["flow_atoms"] if atom["id"] == "n_beer_lambert_law")
        # JavaScript encodes an integral float such as 6.0 as 6 on a no-op save.
        mbll["config"]["ppf"] = int(mbll["config"]["ppf"])
        defaults = mbll["template_snapshot"]["default_config"]
        defaults["ppf"] = int(defaults["ppf"])
        assert _put_flow(client, f"{url}/flow", json={"flow": flow}).status_code == 200
        assert client.post(f"{url}/validate").json()["is_valid"]
        assert client.post(f"{url}/compile").status_code == 200
        record = ProjectStore(tmp_path).read_output_json(
            project_id, Path("compiled/parameter_confirmation_record.json"),
        )
        assert record["confirmed_flow_sha256"] == fingerprint

        atom["config"]["h_freq"] = 0.12
        mbll["config"]["ppf"] = 5.5
        del flow["metadata"]["ai_generation"]
        assert _put_flow(client, f"{url}/flow", json={"flow": flow}).status_code == 200
        saved = client.get(f"{url}/flow")
        assert saved.json()["metadata"]["ai_generation"]["confirmed_flow_sha256"] == fingerprint
        validation = client.post(f"{url}/validate").json()
        assert not validation["is_valid"]
        assert "AI_CONFIRMATION_STALE" in {risk["code"] for risk in validation["risks"]}
        blocked = client.post(f"{url}/compile")
        assert blocked.status_code == 422, blocked.text
        assert "recorded AI draft approval" in blocked.json()["detail"]["message"]

        stale = client.post(f"{url}/ai/review-saved-flow", headers={"If-Match": '"old"'})
        assert stale.status_code == 409
        rereview = client.post(f"{url}/ai/review-saved-flow", headers={"If-Match": saved.headers["etag"]})
        assert rereview.status_code == 200, rereview.text
        new_id = rereview.json()["flow_id"]
        assert new_id != flow["flow_id"]
        candidate = client.get(f"{url}/ai/draft").json()["draft"]
        assert candidate["metadata"]["ai_generation"]["confirmed_parameters"] == []
        assert next(atom for atom in candidate["flow_atoms"] if atom["id"] == "n_filtering")["config"]["h_freq"] == 0.12
        assert client.post(f"{url}/ai/confirm-draft", json=body).status_code == 409
        required = candidate["metadata"]["ai_generation"]["requires_user_confirmation"]
        assert "Confirm n_beer_lambert_law.ppf = 5.5" in required
        assert not any("ppf = 6" in item for item in required)
        assert client.post(f"{url}/ai/confirm-draft", json={
            **body, "draft_id": new_id, "confirmed_parameters": required,
        }).status_code == 200
        new_approval = client.get(f"{url}/flow").json()["metadata"]["ai_generation"]
        assert new_approval["confirmed_flow_sha256"] != fingerprint
        assert client.post(f"{url}/compile").status_code == 200

    def test_draft_validation_and_confirmation_both_block_non_ai_fatal_risks(self, tmp_path):
        from fastapi.testclient import TestClient

        from fnirs_flow.ai.draft_generator import generate_draft_flow

        client = TestClient(app)
        project_id = client.post("/api/projects", json={"name": "Risky candidate"}).json()["id"]
        url = f"/api/projects/{project_id}/ai"
        draft = generate_draft_flow("task")
        edge = draft["edges"][0]
        atoms = {atom["id"]: atom for atom in draft["flow_atoms"]}
        atoms[edge["source"]]["backend_binding"] = {"backend_id": "mne"}
        atoms[edge["target"]]["backend_binding"] = {"backend_id": "homer3"}
        assert ProjectStore(tmp_path).save_draft(project_id, draft)
        validated = client.post(f"{url}/validate-draft").json()
        assert not validated["valid"]
        assert not validated["errors"]
        assert any(risk["severity"] == "fatal" and risk["code"] == "BACKEND_BRIDGE_REQUIRED"
                   for risk in validated["risks"])
        rejected = client.post(f"{url}/confirm-draft", json={
            "draft_id": draft["flow_id"],
            "confirmed_parameters": draft["metadata"]["ai_generation"]["requires_user_confirmation"],
            "confirmed_by": "Reviewer",
        })
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["detail"]["code"] == "AI_DRAFT_INVALID"
        assert client.get(f"{url}/draft").json()["draft"] == draft

    def test_discard_draft_removes_draft(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Discard Test"})
        pid = resp.json()["id"]

        receipt = client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})
        assert receipt.status_code == 200
        draft_id = receipt.json()["flow_id"]
        url = f"/api/projects/{pid}/ai/draft"

        assert client.delete(url).status_code == 422
        assert client.get(url).json()["draft"]["flow_id"] == draft_id
        resp = client.delete(url, params={"draft_id": draft_id})
        assert resp.status_code == 200
        assert resp.json()["status"] == "draft_discarded"
        assert client.get(url).status_code == 404

    def test_discard_draft_rejects_a_newer_candidate_from_another_worker(self, tmp_path):
        from fastapi.testclient import TestClient

        from fnirs_flow.ai.draft_generator import generate_draft_flow

        client = TestClient(app)
        pid = client.post("/api/projects", json={"name": "Stale Discard"}).json()["id"]
        url = f"/api/projects/{pid}/ai/draft"
        first = client.post(f"{url}-flow", json={"scenario": "task"})
        assert first.status_code == 200
        old_id = client.get(url).json()["draft"]["flow_id"]

        latest = generate_draft_flow("task")
        assert ProjectStore(tmp_path).save_draft(pid, latest)
        conflict = client.delete(url, params={"draft_id": old_id})

        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "AI_DRAFT_STALE"
        assert client.get(url).json()["draft"]["flow_id"] == latest["flow_id"]

    def test_get_draft_returns_pending(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Get Draft Test"})
        pid = resp.json()["id"]

        # No draft initially
        resp = client.get(f"/api/projects/{pid}/ai/draft")
        assert resp.status_code == 404

        # Generate draft
        client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})

        # Get draft
        resp = client.get(f"/api/projects/{pid}/ai/draft")
        assert resp.status_code == 200
        assert resp.json()["status"] == "draft_exists"

    def test_confirm_without_draft_returns_404(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "No Draft Test"})
        pid = resp.json()["id"]

        resp = client.post(f"/api/projects/{pid}/ai/confirm-draft", json={"draft_id": "missing"})
        assert resp.status_code == 404

    def test_validate_draft_returns_risks_and_readiness(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "Validate Draft Test"})
        pid = resp.json()["id"]

        # Generate draft
        client.post(f"/api/projects/{pid}/ai/draft-flow", json={"scenario": "task"})

        # Validate draft
        resp = client.post(f"/api/projects/{pid}/ai/validate-draft")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "draft_validated"
        assert "valid" in body
        assert "errors" in body
        assert "risks" in body
        assert "readiness" in body
        # Draft should have AI confirmation risk
        assert any(r["code"] == "AI_CONFIRMATION_REQUIRED" for r in body["risks"])

    def test_validate_draft_without_draft_returns_404(self):
        from fastapi.testclient import TestClient

        client = TestClient(app)
        resp = client.post("/api/projects", json={"name": "No Draft Validate Test"})
        pid = resp.json()["id"]

        resp = client.post(f"/api/projects/{pid}/ai/validate-draft")
        assert resp.status_code == 404


def test_raw_api_resolves_native_recordings_only_inside_bound_dataset(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from fnirs_flow.api.routers import discovery

    root = tmp_path / "native-data"
    root.mkdir()
    for name in ("a.nirs", "b.hdr", "b.wl1", "b.wl2", "incomplete.hdr", "notes.txt"):
        (root / name).touch()
    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Native recordings", "data_root": str(root)}).json()
    scope = f"/api/projects/{project['id']}"
    assert client.post(f"{scope}/discover-data", params={"dataset_id": "project-local-data"}).status_code == 200
    assert client.get(f"{scope}/raw-recordings").json() == ["a.nirs", "b.hdr"]
    resolved = []

    def timeline(path, *args):
        resolved.append(path)
        raise ValueError("synthetic recording")

    monkeypatch.setattr(discovery, "read_recording_timeline", timeline)
    route = f"{scope}/raw-recordings/timeline"
    for name in ("a.nirs", "b.hdr"):
        assert client.get(route, params={"recording": name}).status_code == 422
    assert resolved == [root.resolve() / "a.nirs", root.resolve() / "b.hdr"]
    for invalid in ("../a.nirs", "incomplete.hdr", "notes.txt", str(root / "a.nirs")):
        assert client.get(route, params={"recording": invalid}).status_code == 404
    assert len(resolved) == 2
