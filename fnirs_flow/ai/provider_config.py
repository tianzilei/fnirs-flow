"""Load and persist the server's OpenAI-compatible provider catalog."""

from __future__ import annotations

import json
import os
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

from fnirs_flow.domain.ai_models import AIModelConfiguration, AIProviderCatalog, AIProviderConfiguration

_CHAT_PATH = "/chat/completions"


class AIProviderConfigError(ValueError):
    """Report a configuration problem without echoing submitted values."""


def provider_address_allowed(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast and not address.is_reserved


def is_enabled_loopback(host: str) -> bool:
    return host in {"127.0.0.1", "::1"} and os.environ.get("FNIRS_AI_ALLOW_LOOPBACK") == "1"


def validate_provider_host(scheme: str, host: str) -> None:
    if is_enabled_loopback(host):
        return
    if scheme != "https":
        raise ValueError("AI providers require HTTPS. Enable explicit loopback access separately.")
    try:
        address = ip_address(host)
    except ValueError:
        if "%" in host or "." not in host.rstrip(".") or host.rstrip(".").endswith((".localhost", ".local")):
            raise ValueError("Use a public HTTPS provider hostname.") from None
    else:
        if not provider_address_allowed(address):
            raise ValueError("AI provider addresses must be public.")


class ModelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=256)
    name: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    timeout_seconds: int | None = Field(default=None, ge=1, le=120)


class ProviderEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=128)
    name: str | None = None
    endpoint: str
    api_key: SecretStr = Field(min_length=1)
    models: list[ModelEntry] = Field(min_length=1)
    temperature: float = Field(default=0.1, ge=0, le=2)
    max_tokens: int = Field(default=12000, ge=1)
    timeout_seconds: int = Field(default=120, ge=1, le=120)

    @field_validator("endpoint")
    @classmethod
    def normalize_endpoint(cls, value: str) -> str:
        endpoint = value.rstrip("/")
        try:
            parsed = urlsplit(endpoint)
            valid = (
                parsed.scheme in {"http", "https"}
                and parsed.hostname
                and parsed.username is None
                and not parsed.query
                and not parsed.fragment
                and not any(char.isspace() or ord(char) < 32 or char == "\\" for char in endpoint)
            )
            if valid:
                # Accessing port also validates its syntax and range.
                _ = parsed.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Use a provider endpoint without credentials, query parameters, or fragments")
        validate_provider_host(parsed.scheme, parsed.hostname or "")
        return endpoint if endpoint.endswith(_CHAT_PATH) else endpoint + _CHAT_PATH

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        key = value.get_secret_value().strip()
        if not key or not key.isascii() or any(ord(char) < 33 or ord(char) == 127 for char in key):
            raise ValueError("Use a non-empty API key without spaces or control characters")
        return SecretStr(key)

    @field_validator("models", mode="before")
    @classmethod
    def expand_model_names(cls, value: object) -> object:
        if isinstance(value, list):
            return [{"id": item} if isinstance(item, str) else item for item in value]
        return value

    @field_validator("models")
    @classmethod
    def require_unique_models(cls, models: list[ModelEntry]) -> list[ModelEntry]:
        if len({model.id for model in models}) != len(models):
            raise ValueError("Model IDs must be unique within a provider")
        return models

    def model_configuration(self, model: ModelEntry) -> AIModelConfiguration:
        return AIModelConfiguration(
            id=model.id,
            name=model.name or model.id,
            temperature=self.temperature if model.temperature is None else model.temperature,
            max_tokens=self.max_tokens if model.max_tokens is None else model.max_tokens,
            timeout_seconds=self.timeout_seconds if model.timeout_seconds is None else model.timeout_seconds,
        )


class ProviderFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[ProviderEntry]

    @model_validator(mode="after")
    def require_unique_providers(self) -> ProviderFile:
        if len({provider.id for provider in self.providers}) != len(self.providers):
            raise ValueError("Provider IDs must be unique")
        return self

    def catalog(self) -> AIProviderCatalog:
        return AIProviderCatalog(providers=[
            AIProviderConfiguration(
                id=provider.id,
                name=provider.name or provider.id,
                endpoint=provider.endpoint,
                models=[provider.model_configuration(model) for model in provider.models],
            )
            for provider in self.providers
        ])


def provider_config_path() -> Path:
    configured = os.environ.get("FNIRS_AI_CONFIG_PATH", "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".config" / "fnirs-flow" / "providers.json"


def _parse_provider_file(raw: bytes) -> ProviderFile:
    try:
        document = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise AIProviderConfigError("Choose a valid UTF-8 JSON file") from exc

    try:
        return ProviderFile.model_validate(document)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        known_fields = {
            "providers", "id", "name", "endpoint", "api_key", "models",
            "temperature", "max_tokens", "timeout_seconds",
        }
        messages = []
        for error in errors[:4]:
            location = ".".join(str(part) for part in error["loc"] if isinstance(part, int) or part in known_fields)
            messages.append(f"{location or 'Provider file'} ({error['msg']})")
        raise AIProviderConfigError(". ".join(messages)) from exc


def read_provider_file() -> ProviderFile:
    try:
        raw = provider_config_path().read_bytes()
    except FileNotFoundError:
        return ProviderFile(providers=[])
    except OSError as exc:
        raise AIProviderConfigError("The server could not read its AI provider file") from exc
    return _parse_provider_file(raw)


def validate_provider_import(raw: bytes) -> ProviderFile:
    config = _parse_provider_file(raw)
    if not config.providers:
        raise AIProviderConfigError("Include at least one provider in the JSON file")
    return config


def provider_import_schema() -> dict[str, Any]:
    schema = ProviderFile.model_json_schema()
    definitions = schema.pop("$defs")
    models = definitions["ProviderEntry"]["properties"]["models"]
    models["items"] = {"anyOf": [models["items"], {"type": "string", "minLength": 1, "maxLength": 256}]}

    def inline(node):
        if isinstance(node, list):
            return [inline(item) for item in node]
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(definitions[node["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(value) for key, value in node.items()}
        return node

    return cast(dict[str, Any], inline(schema))


def save_provider_file(raw: bytes) -> AIProviderCatalog:
    config = validate_provider_import(raw)

    path = provider_config_path()
    document = config.model_dump(mode="json", exclude_none=True)
    for entry, provider in zip(document["providers"], config.providers, strict=True):
        entry["api_key"] = provider.api_key.get_secret_value()

    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                json.dump(document, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise AIProviderConfigError("The server could not save its AI provider file") from exc
    return config.catalog()
