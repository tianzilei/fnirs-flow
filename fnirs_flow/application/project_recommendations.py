"""Validation of recommendation decisions at the project boundary."""

from fnirs_flow.recommendation.contracts import RecommendationDecision


def parse_recommendation_decision(value: object) -> RecommendationDecision:
    """Accept a validated decision or validate a serialized record."""
    if isinstance(value, RecommendationDecision):
        return value
    return RecommendationDecision.model_validate(value)
