"""Offline transport and compatibility checks for draft review requests."""

from io import BytesIO
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from fnirs_flow.ai import (
    openai_compatible as ai,
)
from fnirs_flow.ai import (
    parameter_contract as rules,
)
from fnirs_flow.ai import (
    provider_config as cfg,
)
from fnirs_flow.ai import (
    task_events,
    webui_assistance,
)
from fnirs_flow.ai.draft_generator import generate_draft_flow
from fnirs_flow.api import portability
from fnirs_flow.application import ai_assistance
from fnirs_flow.application import task_events as events
from tests.test_draft_provider_integrity import ENTRY, REQUEST, SETTINGS, configured, encoded  # noqa: F401


@pytest.mark.parametrize("protocol", ["http", "https"])
def test_offline_transports_preserve_connection_policy(protocol, monkeypatch):
    request = Request(protocol + "://provider.example/completions")
    handler = ai._ProviderHTTPSHandler() if protocol == "https" else ai._ProviderHTTPHandler()

    def intercept(cls, req, **options):
        assert req is request
        return cls(req.host, **options)

    monkeypatch.setattr(handler, "do_open", intercept)
    connection = getattr(handler, protocol + "_open")(request)
    assert connection._create_connection is ai._connect_provider
    connection.close()
    assert ai._NoProviderRedirects().redirect_request(request, None, 302, "", {}, "https://other.example") is None


def test_malformed_endpoint_and_unreadable_settings(tmp_path, monkeypatch):
    with pytest.raises(cfg.AIProviderConfigError):
        cfg.validate_provider_import(encoded(dict(ENTRY, endpoint="https://provider.example:99999")))
    monkeypatch.setattr(cfg, "provider_config_path", lambda: tmp_path)
    with pytest.raises(ai.AIProviderNotConfigured, match="could not read"):
        ai._provider_config(SETTINGS)


def test_unreadable_response_must_not_be_a_success(configured, monkeypatch):  # noqa: F811
    stream = BytesIO(b"unavailable")
    fail = Mock(
        side_effect=[
            TimeoutError(),
            ValueError(),
            HTTPError(ENTRY["endpoint"], 503, "unavailable", {}, stream),
            OSError(),
        ]
    )
    monkeypatch.setattr(ai, "_request_chat_completion", fail)
    for pattern in ("within", "readable"):
        with pytest.raises(ai.AIProviderError, match=pattern):
            ai.test_openai_compatible_endpoint(SETTINGS)
    for pattern in ("503", "Could not read"):
        with pytest.raises(ai.AIProviderError, match=pattern):
            ai._request_provider_json(**REQUEST)
    assert stream.closed


def test_invalid_qc_setting_is_visible_for_correction():
    draft = generate_draft_flow("task")
    atom = next(a for a in draft["flow_atoms"] if a["id"] == "n_bad_channel_detection")
    atom["config"]["sci_threshold"] = -1
    rules.populate_parameter_reviews(draft, refresh=True)
    assert (
        "Confirm n_bad_channel_detection.sci_threshold = -1"
        in draft["metadata"]["ai_generation"]["parameter_review_items"]
    )
    assert atom["readiness_status"] != "ready"


def test_legacy_exports_preserve_domain_contracts():
    assert webui_assistance.suggest_atom_parameters is ai_assistance.suggest_atom_parameters
    assert webui_assistance.suggest_participant_mapping is ai_assistance.suggest_participant_mapping
    assert task_events.read_task_event_coverage is events.read_task_event_coverage
    assert portability.is_absolute_local_path("/tmp/local")


def test_failed_worker_and_timeout_release_only_their_own_capacity(monkeypatch):
    import asyncio
    from concurrent.futures import Future
    from threading import BoundedSemaphore

    from fnirs_flow.api.routers import ai as route
    from tests.test_s_routes import reject

    waiting = Future()
    slots = BoundedSemaphore(1)
    workers = Mock()
    workers.submit.side_effect = [RuntimeError("closed"), waiting]
    monkeypatch.setattr(route, "_AI_WORKERS", workers)
    monkeypatch.setattr(route, "_AI_SLOTS", slots)
    monkeypatch.setattr(route, "_AI_REQUEST_DEADLINE_SECONDS", 0.001)
    with pytest.raises(RuntimeError, match="closed"):
        asyncio.run(route._run_ai(str, 2))
    reject(route._run_ai(str, 3), 504, "AI_PROVIDER_TIMEOUT")
    assert waiting.cancelled() and slots.acquire(blocking=False)
    slots.release()


def test_rejected_advice_and_invalid_drafts(monkeypatch):
    from fastapi import HTTPException

    from fnirs_flow.api.routers import ai as route
    from tests.test_s_routes import reject

    monkeypatch.setattr(route, "read_provider_file", Mock(side_effect=cfg.AIProviderConfigError("invalid file")))
    reject(route.get_ai_provider_configuration(), 422, "AI_PROVIDER_NOT_CONFIGURED")
    reject(
        route._request_advice(Mock(side_effect=ai.AIProviderNotConfigured("missing")), stage="draft"),
        422,
        "AI_PROVIDER_NOT_CONFIGURED",
    )
    monkeypatch.setattr(ai, "generate_openai_compatible_flow", Mock(side_effect=ValueError("scenario")))
    with pytest.raises(HTTPException) as exc:
        route._draft_generation_inputs({}, {"mode": "openai-compatible"})
    assert exc.value.detail["code"] == "AI_FLOW_TEMPLATE_UNSUPPORTED"
    with pytest.raises(HTTPException) as exc:
        route._generate_template_flow({"scenario": "unknown"}, route._draft_generation_inputs({}, {}))
    assert exc.value.detail["code"] == "INVALID_SCENARIO"
    oversized = {"metadata": {"ai_generation": {"requires_user_confirmation": ["a" * 10000]}}}
    with pytest.raises(HTTPException) as exc:
        route._prepare_draft_review(oversized)
    assert exc.value.detail["code"] == "AI_DRAFT_INVALID"


def test_unhashable_draft_does_not_receive_confirmation(monkeypatch):
    from fnirs_flow.api.routers import ai as route
    from tests.test_s_routes import reject

    flow = generate_draft_flow("task")
    store = Mock()

    def apply(pid, review):
        review(flow)
        pytest.fail("invalid draft must not be saved")

    store.confirm_draft.side_effect = apply
    monkeypatch.setattr(route, "_store", lambda: store)
    monkeypatch.setattr(route, "load_canonical_flow", Mock(side_effect=ValueError("digest unavailable")))
    body = route.ConfirmAIDraftRequest(
        draft_id=flow["flow_id"],
        confirmed_parameters=flow["metadata"]["ai_generation"]["requires_user_confirmation"],
        confirmed_by="Reviewer",
    )
    reject(route.confirm_ai_draft_endpoint("p", body), 422, "AI_DRAFT_INVALID")
