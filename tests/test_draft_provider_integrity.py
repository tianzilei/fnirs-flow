"""Offline tests for endpoint, timeout and draft response handling."""

import json
from contextlib import ExitStack
from io import BytesIO
from ipaddress import ip_address
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.error import URLError

import pytest

from fnirs_flow.ai import openai_compatible as ai
from fnirs_flow.ai import provider_config as cfg

ENTRY = dict(id="fixture", models=["model"], endpoint="https://provider.example/v1", api_key="fixture-key")
SETTINGS = dict(provider_id="fixture", model="model")
REQUEST = dict(endpoint=ENTRY["endpoint"], api_key=ENTRY["api_key"], payload={}, timeout=5)
SUGGESTION = dict(overrides={}, assumptions=[], review_items=["review conditions"])


def encoded(*items):
    return json.dumps(dict(providers=items)).encode()


@pytest.fixture
def configured(tmp_path, monkeypatch):
    path = tmp_path / "sandbox/providers.json"
    monkeypatch.setenv("FNIRS_AI_CONFIG_PATH", str(path))
    catalog = cfg.save_provider_file(encoded(ENTRY))
    assert ENTRY["api_key"] not in catalog.model_dump_json()
    assert cfg.read_provider_file().catalog() == catalog
    return path


def test_provider_import_and_failed_persistence(configured, monkeypatch, tmp_path):
    for items in [
        [],
        [ENTRY, ENTRY],
        [dict(ENTRY, models=["m", "m"])],
        [dict(ENTRY, models=1)],
        [dict(ENTRY, api_key="bad key")],
        [dict(ENTRY, endpoint="https://instance.local")],
    ]:
        with pytest.raises(cfg.AIProviderConfigError):
            cfg.validate_provider_import(encoded(*items))
    cfg.validate_provider_host("https", "8.8.8.8")
    assert not cfg.provider_address_allowed(ip_address("::ffff:127.0.0.1"))
    before = configured.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(cfg.os, "replace", Mock(side_effect=OSError("full")))
        with pytest.raises(cfg.AIProviderConfigError):
            cfg.save_provider_file(encoded(dict(ENTRY, id="replacement")))
    assert list(configured.parent.iterdir()) == [configured]
    assert configured.read_bytes() == before
    monkeypatch.setenv("FNIRS_AI_CONFIG_PATH", str(configured / "bad"))
    with pytest.raises(cfg.AIProviderConfigError):
        cfg.save_provider_file(encoded(ENTRY))
    assert configured.read_bytes() == before


@pytest.mark.parametrize("window", [True, False])
def test_verified_connection_timeout_and_cleanup(monkeypatch, window):
    peer = MagicMock()
    peer.__enter__.return_value = peer
    connected = Mock()
    watchdog = Mock()
    peer.dup.side_effect = [connected, watchdog]
    timer = Mock()

    def schedule(after, callback):
        assert after == 5
        timer.start.side_effect = callback
        return timer

    monkeypatch.setattr(ai, "Timer", schedule)
    monkeypatch.setattr(ai, "monotonic", lambda: 10)
    monkeypatch.setattr(ai.socket, "getaddrinfo", lambda *a, **kw: [(1, 2, 3, "", ("8.8.8.8", 443))])
    monkeypatch.setattr(ai.socket, "socket", lambda *a: peer)
    with ExitStack() as stack:
        if window:
            token = ai._connection_window.set((15, stack))
            stack.callback(ai._connection_window.reset, token)
        assert ai._connect_provider(("provider.example", 443), 5) is connected
        peer.connect.assert_called_once_with(("8.8.8.8", 443))
        connected.settimeout.assert_called_once_with(5)
    assert timer.cancel.call_count == watchdog.close.call_count == watchdog.shutdown.call_count == int(window)
    peer.connect.side_effect = OSError("unavailable")
    with pytest.raises(OSError, match="Could not connect"):
        ai._connect_provider(("provider.example", 443), 1)
    with pytest.raises(TimeoutError):
        ai._connect_provider(("provider.example", 443), 0)


def test_response_shape_and_size_are_validated(monkeypatch):
    opened = Mock()
    monkeypatch.setattr(ai.urllib.request, "build_opener", lambda *a: opened)
    for payload in [b" " * (2 * 1024**2 + 1), b"[]"]:
        opened.open.return_value = BytesIO(payload)
        with pytest.raises(ai.AIProviderError):
            ai._request_chat_completion(**REQUEST)
        assert ai._connection_window.get() is None
    opened.open.return_value = BytesIO(b'{"choices":[]}')
    assert ai._request_chat_completion(**REQUEST) == {"choices": []}
    for choices in [None, [], [1], [{"message": {}}]]:
        assert ai._extract_chat_content({"choices": choices}) == ""
    assert ai._extract_chat_content({"choices": [{"text": "answer"}]}) == "answer"
    assert ai._json_from_text('response {"value": 2}') == {"value": 2}
    assert ai._json_from_text("not json") == ai._json_from_text("{bad}") == {}
    assert ai._string_list(12) == [] and ai._string_list(["", "x", "y", "z"], limit=2) == ["x", "y"]
    monkeypatch.setattr(ai, "_request_chat_completion", Mock(return_value={"choices": [{"text": "not JSON"}]}))
    with pytest.raises(ai.AIProviderError, match="JSON object"):
        ai._request_provider_json(**REQUEST)


@pytest.mark.parametrize(
    "reply,reason",
    [
        (URLError(TimeoutError()), "within"),
        (URLError("offline"), "connect"),
        ({}, "choice"),
        ({"choices": [{}]}, "message"),
    ],
)
def test_unusable_response_cannot_be_reported_as_connected(configured, monkeypatch, reply, reason):
    monkeypatch.setattr(ai, "_request_chat_completion", Mock(side_effect=[reply]))
    with pytest.raises(ai.AIProviderError, match=reason):
        ai.test_openai_compatible_endpoint(SETTINGS)


def generate(data="snirf"):
    return ai.generate_openai_compatible_flow(
        scenario="task", study_name="case", data_format=data, conditions=["tap", "rest"], settings=SETTINGS
    )


@pytest.mark.parametrize("data", ["snirf", "VENDOR_PROCESSED_HB"])
def test_provider_gets_only_editable_parameters(configured, monkeypatch, data):
    calls = []

    def reply(**kw):
        calls.append(kw["payload"])
        body = dict(usage=dict(total_tokens=14, prompt_tokens=True, completion_tokens=-1))
        return body, json.dumps(SUGGESTION)

    monkeypatch.setattr(ai, "_request_provider_json", reply)
    if data == "snirf":
        original = ai.create_builtin_library

        def partial():
            lib = original()
            lookup = lib.get
            lib.get = lambda key: None if key == "study_design" else lookup(key)
            return lib

        monkeypatch.setattr(ai, "create_builtin_library", partial)
    result = generate(data)
    fields = json.loads(calls[0]["messages"][1]["content"])["editable_fields_by_atom"]
    if data == "snirf":
        assert fields and "n_study_design" not in fields
        assert "n_read_run" not in fields and "n_filtering" in fields
        assert not set(fields.get("n_filtering", {})) & ai.FILTER_CUTOFFS
    else:
        assert not fields
    assert result["usage"] == {"total_tokens": 14}
    assert "review conditions" in result["flow"]["metadata"]["ai_generation"]["requires_user_confirmation"]


def test_invalid_draft_and_deadline_are_reported(configured, monkeypatch):
    request = Mock(return_value=({}, json.dumps(SUGGESTION)))
    monkeypatch.setattr(ai, "_request_provider_json", request)
    monkeypatch.setattr(ai, "validate_flow", lambda flow: SimpleNamespace(errors=["bad design"], risks=[]))
    with pytest.raises(ai.AIProviderError, match="bad design"):
        generate()
    with monkeypatch.context() as patch:
        patch.setattr(ai, "monotonic", Mock(side_effect=[0, 120]))
        with pytest.raises(ai.AIProviderError, match="deadline"):
            generate()
    assert request.call_count == 1
