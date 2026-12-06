"""Provider timeout clamping regression."""

from __future__ import annotations

from fnirs_flow.ai.openai_compatible import _provider_config


def test_provider_timeout_is_clamped(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    *_, timeout, _provider = _provider_config({"timeout_seconds": 100_000})

    assert timeout == 120


def test_provider_timeout_has_a_lower_bound(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "test-model")

    *_, timeout, _provider = _provider_config({"timeout_seconds": 0})

    assert timeout == 1
