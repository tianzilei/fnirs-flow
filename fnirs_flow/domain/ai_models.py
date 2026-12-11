"""Public model and provider catalog records."""

from pydantic import BaseModel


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
