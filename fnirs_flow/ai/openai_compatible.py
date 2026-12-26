"""Server-side OpenAI-compatible client for AI draft guidance."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import urllib.error
import urllib.request
from contextlib import ExitStack, suppress
from contextvars import ContextVar
from copy import deepcopy
from ipaddress import ip_address
from threading import Timer
from time import monotonic
from typing import Any

from fnirs_flow.ai.draft_generator import generate_draft_flow
from fnirs_flow.ai.parameter_contract import (
    FILTER_CUTOFFS,
    parameter_context,
    populate_parameter_reviews,
    validate_parameter_patch,
)
from fnirs_flow.ai.provenance import input_digest, prompt_identity
from fnirs_flow.ai.provider_config import (
    AIProviderConfigError,
    ProviderEntry,
    is_enabled_loopback,
    provider_address_allowed,
    read_provider_file,
    validate_provider_host,
)
from fnirs_flow.domain.ai_models import AIModelConfiguration
from fnirs_flow.flow.operation_parameters import canonical_operation, resolve_builtin_parameters
from fnirs_flow.registry.node_library import create_builtin_library
from fnirs_flow.registry.node_templates import attach_common_parameter_options
from fnirs_flow.validation.api import validate_flow


class AIProviderError(RuntimeError):
    """Base error for OpenAI-compatible provider calls."""


class AIProviderNotConfigured(AIProviderError):
    """Raised when the server is missing valid provider settings."""


class _NoProviderRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_connection_window: ContextVar[tuple[float, ExitStack] | None] = ContextVar("AI connection deadline", default=None)


def _connect_provider(address, timeout, source_address=None):
    host, port = address
    window = _connection_window.get()
    deadline = window[0] if window else monotonic() + timeout
    resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not resolved or any(
        not provider_address_allowed(ip_address(sockaddr[0]))
        and not (is_enabled_loopback(host) and ip_address(sockaddr[0]) == ip_address(host))
        for _, _, _, _, sockaddr in resolved
    ):
        raise OSError("AI provider DNS resolved to a non-public address")
    error = None
    for family, kind, protocol, _, sockaddr in resolved:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("AI provider connection timed out")
        with socket.socket(family, kind, protocol) as peer:
            peer.settimeout(remaining)
            try:
                peer.connect(sockaddr)
                connected = peer.dup()
                connected.settimeout(remaining)
                if window:
                    # A duplicate descriptor can interrupt TLS and a response that never finishes.
                    watchdog = peer.dup()

                    def stop_transport():
                        with suppress(OSError):
                            watchdog.shutdown(socket.SHUT_RDWR)

                    timer = Timer(max(0, deadline - monotonic()), stop_transport)
                    timer.daemon = True
                    window[1].callback(watchdog.close)
                    window[1].callback(timer.cancel)
                    timer.start()
                return connected
            except OSError as exc:
                error = exc
    raise OSError("Could not connect to the verified AI provider address") from error


class _ProviderHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_provider


class _ProviderHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_provider


class _ProviderHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(_ProviderHTTPConnection, request)


class _ProviderHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(_ProviderHTTPSConnection, request, context=self._context)


def _json_from_text(text: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
    return {}


def _string_list(value: Any, *, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            result.append(text[:500])
        if len(result) >= limit:
            break
    return result


def _extract_chat_content(body: dict[str, Any]) -> str:
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        return str(message["content"])
    if isinstance(first.get("text"), str):
        return str(first["text"])
    return ""


def _provider_config(settings: dict[str, Any]) -> tuple[ProviderEntry, AIModelConfiguration]:
    provider_id = str(settings.get("provider_id") or "").strip()
    model_id = str(settings.get("model") or "").strip()
    try:
        catalog = read_provider_file()
    except AIProviderConfigError as exc:
        raise AIProviderNotConfigured(str(exc)) from exc

    provider = next((entry for entry in catalog.providers if entry.id == provider_id), None)
    if provider is None:
        raise AIProviderNotConfigured("Import a provider JSON and choose a provider in AI Settings")
    model = next((entry for entry in provider.models if entry.id == model_id), None)
    if model is None:
        raise AIProviderNotConfigured("Choose a model from the selected provider in AI Settings")
    return provider, provider.model_configuration(model)


def _request_chat_completion(
    *,
    endpoint: str,
    api_key: str,
    payload: dict[str, Any],
    timeout: int,
) -> dict[str, Any]:
    from urllib.parse import urlsplit

    parsed = urlsplit(endpoint)
    validate_provider_host(parsed.scheme, parsed.hostname or "")
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoProviderRedirects(),
        _ProviderHTTPHandler(),
        _ProviderHTTPSHandler(context=ssl.create_default_context()),
    )
    with ExitStack() as transport:
        token = _connection_window.set((monotonic() + timeout, transport))
        transport.callback(_connection_window.reset, token)
        response = transport.enter_context(opener.open(request, timeout=timeout))
        limit = 2 * 1024 * 1024
        data = response.read(limit + 1)
        if len(data) > limit:
            raise AIProviderError("The AI provider response exceeded the size limit")
        body = json.loads(data)
    if not isinstance(body, dict):
        raise AIProviderError("Provider response was not a JSON object")
    return body


def test_openai_compatible_endpoint(settings: dict[str, Any]) -> dict[str, Any]:
    """Check model access using one short completion without project data."""
    provider, model = _provider_config(settings)
    timeout = model.timeout_seconds
    started = monotonic()
    try:
        body = _request_chat_completion(
            endpoint=provider.endpoint,
            api_key=provider.api_key.get_secret_value(),
            timeout=timeout,
            payload={
                "model": model.id,
                "messages": [{"role": "user", "content": "Reply with OK."}],
                "temperature": model.temperature,
                "max_tokens": min(model.max_tokens, 256),
            },
        )
    except urllib.error.HTTPError as exc:
        exc.close()
        guidance = {
            400: "Check the model and request parameters.",
            401: "Check the server API key.",
            403: "Check whether the API key can access this model.",
            404: "Check the endpoint and model name.",
            429: "Check provider quota and rate limits.",
        }.get(exc.code, "Check the provider configuration.")
        raise AIProviderError(f"Provider returned HTTP {exc.code}. {guidance}") from exc
    except TimeoutError as exc:
        raise AIProviderError(f"The AI endpoint did not respond within {timeout} seconds") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise AIProviderError(f"The AI endpoint did not respond within {timeout} seconds") from exc
        raise AIProviderError(
            "Could not connect to the AI endpoint. Check the server network and endpoint URL."
        ) from exc
    except (http.client.HTTPException, OSError, ValueError) as exc:
        raise AIProviderError("The AI endpoint did not return a readable chat completion") from exc

    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AIProviderError("The endpoint did not return a chat/completions choice")
    if not isinstance(choices[0].get("message"), dict):
        raise AIProviderError("The endpoint did not return a chat/completions message")
    return {
        "endpoint": provider.endpoint,
        "model": model.id,
        "latency_ms": round((monotonic() - started) * 1000),
    }


def _request_provider_json(
    *,
    endpoint: str,
    api_key: str,
    payload: dict[str, Any],
    timeout: int,
) -> tuple[dict[str, Any], str]:
    try:
        body = _request_chat_completion(endpoint=endpoint, api_key=api_key, payload=payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise AIProviderError(f"Provider returned HTTP {exc.code}") from exc
    except (http.client.HTTPException, OSError, ValueError) as exc:
        raise AIProviderError(
            "Could not read the AI provider response. Check the server network and endpoint."
        ) from exc

    content = _extract_chat_content(body)
    parsed = _json_from_text(content)
    if not parsed:
        raise AIProviderError("Provider response did not contain a JSON object")
    return body, content


FLOW_PROMPT = """You adapt the parameters of a registered fnirs-flow draft template.
Study intent is context. Return only one JSON object with overrides, assumptions, and review_items.
overrides maps supplied Atom IDs to typed values for their listed editable fields.
Keep every other field and preserve the template pipeline. Do not invent nodes, paths, recordings,
event codes, conditions, contrasts, sampling rates, or citations. Conditions are labels supplied
by the researcher or saved design. When they are absent, leave them pending. Preserve the meaning
of frozen vendor-processed Hb inputs. Task design and GLM HRF and drift choices must agree.
Use assumptions and review_items (arrays of short strings) to indicate assumptions, unsupported
requests, and scientific choices the researcher should check. The server records parameter changes
for review. Return empty overrides when the
template already fits or more study information is needed. Do not output a FlowGraph or code."""


def _flow_overrides(
    flow: dict[str, Any], fields: dict[str, dict[str, Any]], suggestion: dict[str, Any],
) -> None:
    overrides = suggestion.get("overrides")
    if not isinstance(overrides, dict) or set(overrides) - fields.keys():
        raise ValueError("Return overrides only for the provided Atom IDs.")
    if any(not isinstance(suggestion.get(key), list) for key in ("assumptions", "review_items")):
        raise ValueError("Include assumptions and review_items arrays.")
    proposed = {}
    warnings = []
    for node in flow["flow_atoms"]:
        node_id = node["id"]
        patch = overrides.get(node_id, {})
        if not isinstance(patch, dict):
            raise ValueError("Each Atom override must map parameter names to typed values.")
        warnings.extend(validate_parameter_patch(node["operation"], node["config"], fields.get(node_id, {}), patch))
        proposed[node_id] = {**node["config"], **patch}
    if {"n_design_matrix", "n_first_level_glm"} <= proposed.keys() and (
        overrides.get("n_design_matrix") or overrides.get("n_first_level_glm")
    ):
        design = resolve_builtin_parameters("build_design_matrix", proposed["n_design_matrix"])
        glm = resolve_builtin_parameters("first_level_glm", proposed["n_first_level_glm"])
        if any(design.get(key) != glm.get(key) for key in ("hrf_model", "drift_model", "drift_order")):
            raise ValueError("Task design and GLM HRF and drift choices must agree.")
    # Keep both the graph and its review items unchanged if the provider must repair the response.
    candidate = {
        **flow,
        "flow_atoms": [{**node, "config": proposed[node["id"]]} for node in flow["flow_atoms"]],
        "metadata": deepcopy(flow["metadata"]),
    }
    generation = candidate["metadata"]["ai_generation"]
    generation["assumptions"].extend(_string_list(suggestion.get("assumptions")))
    generation["requires_user_confirmation"].extend([*_string_list(suggestion.get("review_items")), *warnings])
    previous_configs = {node["id"]: node["config"] for node in flow["flow_atoms"]}
    populate_parameter_reviews(candidate, previous_configs=previous_configs)
    flow.update(candidate)


def generate_openai_compatible_flow(
    *,
    scenario: str,
    study_name: str,
    data_format: str,
    conditions: list[str],
    settings: dict[str, Any],
    model_conditions: list[str] | None = None,
    research_intent: str = "",
    assumptions: list[str] | None = None,
    user_confirmations: list[str] | None = None,
) -> dict[str, Any]:
    """Build a candidate from a trusted template and reviewed model overrides."""
    provider, options = _provider_config(settings)
    model = options.id
    flow = generate_draft_flow(
        scenario, study_name=study_name, data_format=data_format, conditions=conditions,
        model_conditions=model_conditions,
        assumptions=assumptions, user_confirmations=user_confirmations,
    )
    library = create_builtin_library()
    attach_common_parameter_options(library.all())
    fields = {}
    if data_format.casefold() != "vendor_processed_hb":
        for node in flow["flow_atoms"]:
            if node["category"] in {"acquisition", "data_import", "data"}:
                continue
            template = library.get(node["template_id"])
            if template:
                values = node["config"]
                if canonical_operation(node["operation"]) == "filtering":
                    restricted = FILTER_CUTOFFS | {"freqs", "notch_widths"}
                    values = {key: value for key, value in values.items() if key not in restricted}
                if editable := parameter_context(template, values):
                    fields[node["id"]] = editable
    context = {
        "scenario": scenario, "data_format": data_format, "conditions": conditions,
        "model_conditions": model_conditions or conditions,
        "research_intent": research_intent,
        "pipeline": [{"id": node["id"], "operation": node["operation"]} for node in flow["flow_atoms"]],
        "editable_fields_by_atom": fields,
    }
    messages = [
        {"role": "system", "content": FLOW_PROMPT},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ]
    deadline = monotonic() + 120
    repairing = False
    while True:
        remaining = deadline - monotonic()
        if remaining < 1:
            raise AIProviderError("The AI draft provider deadline expired.")
        body, content = _request_provider_json(
            endpoint=provider.endpoint, api_key=provider.api_key.get_secret_value(),
            timeout=min(options.timeout_seconds, int(remaining)), payload={
                "model": model, "messages": messages,
                "temperature": 0 if repairing else options.temperature,
                "max_tokens": options.max_tokens,
            },
        )
        suggestion = _json_from_text(content)
        try:
            _flow_overrides(flow, fields, suggestion)
            break
        except ValueError as exc:
            if repairing:
                raise AIProviderError(f"The model could not produce a valid Flow suggestion. {exc}") from exc
            repairing = True
            messages = [*messages, {"role": "user", "content": f"Repair your response: {exc}"}]

    report = validate_flow(flow)
    if report.errors or any(risk.severity == "fatal" and risk.code != "AI_CONFIRMATION_REQUIRED"
                            for risk in report.risks):
        raise AIProviderError("The proposed draft failed Flow validation. " + ". ".join(report.errors[:4]))
    generation = flow["metadata"]["ai_generation"]
    generation.update(
        generated_by="generative_ai", generation_source="external_model", model=model,
        input_sha256=input_digest(context), **prompt_identity("flow-parameter-overrides-v1", FLOW_PROMPT),
    )
    reported_usage = body.get("usage")
    usage = {} if not isinstance(reported_usage, dict) else {
        key: count for key, count in reported_usage.items()
        if key in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(count) is int and count >= 0
    }
    return {
        "flow": flow,
        "settings": {
            "mode": "openai-compatible",
            "provider_id": provider.id,
            "provider": provider.name or provider.id,
            "base_url": provider.endpoint.removesuffix("/chat/completions"),
            "model": model,
            "temperature": options.temperature,
            "max_tokens": options.max_tokens,
            "timeout_seconds": options.timeout_seconds,
            "api_key_present": True,
            "endpoint": provider.endpoint,
            "provider_status": "connected",
            "generation_source": "template_with_model_overrides",
        },
        "usage": usage,
    }
