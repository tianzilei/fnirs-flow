"""Public model and provider catalog records."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AIModelConfiguration(BaseModel):
    id: str
    name: str
    temperature: float
    max_tokens: int
    timeout_seconds: int


class AIProviderConfiguration(BaseModel):
    id: str
    name: str
    endpoint: str
    models: list[AIModelConfiguration]


class AIProviderCatalog(BaseModel):
    providers: list[AIProviderConfiguration]


class AIAdviceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provider_id: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=256)
    prompt_id: str = Field(min_length=1, max_length=128)
    prompt_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    suggested_at: datetime


class AIAcceptedAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    provenance: AIAdviceProvenance
    accepted_by: str = Field(min_length=1, max_length=256)
    accepted_at: datetime
    suggested: dict[str, Any] = Field(max_length=128)
    applied: dict[str, Any] = Field(min_length=1, max_length=128)
