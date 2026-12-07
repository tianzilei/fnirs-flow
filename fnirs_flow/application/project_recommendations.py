"""Validation of recommendation decisions at the project boundary."""

from __future__ import annotations

from typing import Any

from fnirs_flow.recommendation.contracts import RecommendationDecision


def parse_recommendation_decision(value: object) -> RecommendationDecision:
    """Accept a validated decision or validate a serialized record."""
    if isinstance(value, RecommendationDecision):
        return value
    return RecommendationDecision.model_validate(value)


def read_recommendation_decision(
    store: Any,
    project_id: str,
    decision_id: str | None = None,
) -> RecommendationDecision | None:
    """Read a stored JSON decision record and validate it into the contract."""
    record = store.get_recommendation_decision(project_id, decision_id)
    return None if record is None else RecommendationDecision.model_validate(record)


__all__ = ["parse_recommendation_decision", "read_recommendation_decision"]
