"""Load and persist the server's OpenAI-compatible provider catalog."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

from fnirs_flow.domain.ai_models import AIModelConfiguration, AIProviderCatalog, AIProviderConfiguration

_CHAT_PATH = "/chat/completions"


class AIProviderConfigError(ValueError):
    """Report a configuration problem without echoing submitted values."""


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
                and not any(char.isspace() or ord(char) < 32 for char in endpoint)
            )
            if valid:
                # Accessing port also validates its syntax and range.
                _ = parsed.port
                return endpoint if endpoint.endswith(_CHAT_PATH) else endpoint + _CHAT_PATH
        except ValueError:
            pass
        raise ValueError("Use an HTTP(S) endpoint without credentials, query parameters, or fragments")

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


def save_provider_file(raw: bytes) -> AIProviderCatalog:
    config = _parse_provider_file(raw)
    if not config.providers:
        raise AIProviderConfigError("Include at least one provider in the JSON file")

    path = provider_config_path()
    document = config.model_dump(mode="json", exclude_none=True)
    for entry, provider in zip(document["providers"], config.providers, strict=True):
        entry["api_key"] = provider.api_key.get_secret_value()

    temporary: Path | None = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        raise AIProviderConfigError("The server could not save its AI provider file") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return config.catalog()
