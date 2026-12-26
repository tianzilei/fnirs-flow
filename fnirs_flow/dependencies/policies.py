"""Installation policies and source allowlists for dependency management.

This module enforces the security policies described in the design document:
  - Default install policy is "never"
  - Sources must be pre-allowlisted
  - Git dependencies must be pinned to specific commits/tags
  - No arbitrary PyPI or Git sources allowed
"""

from __future__ import annotations

import re
from enum import Enum

from pydantic import BaseModel, Field


class SourceType(str, Enum):
    """Type of package source."""

    PYPI = "pypi"
    GIT_TAG = "git_tag"
    GIT_COMMIT = "git_commit"
    LOCAL_WHEEL = "local_wheel"


class AllowedSource(BaseModel):
    """An allowlisted package source."""

    source_type: SourceType
    url_pattern: str  # e.g., "github.com/ibs-lab/cedalion"
    allowed_tags: list[str] = Field(default_factory=list)
    allowed_commits: list[str] = Field(default_factory=list)
    notes: str = ""


class SourceAllowlist(BaseModel):
    """Registry of allowed package sources.

    Only sources in this list can be used for installation.
    This prevents arbitrary package injection.
    """

    sources: list[AllowedSource] = Field(default_factory=list)

    def is_allowed(self, source: str) -> bool:
        """Check if a source string is in the allowlist."""
        for allowed in self.sources:
            if allowed.source_type == SourceType.PYPI:
                if (source.startswith(allowed.url_pattern)
                        and re.fullmatch(r"pypi://[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", source)):
                    return True
            elif allowed.source_type in (SourceType.GIT_TAG, SourceType.GIT_COMMIT):
                repository, _, ref = source.partition("@")
                expected = allowed.url_pattern.removeprefix("git+https://").removesuffix(".git")
                if repository.removesuffix(".git") != f"git+https://{expected}":
                    continue
                if ref and (ref in allowed.allowed_tags or ref in allowed.allowed_commits):
                    return True
        return False


# Default allowlist for known backends
DEFAULT_ALLOWLIST = SourceAllowlist(
    sources=[
        AllowedSource(
            source_type=SourceType.GIT_TAG,
            url_pattern="github.com/ibs-lab/cedalion",
            allowed_tags=["v26.5.1"],
            allowed_commits=["c463978a799e843dfde0631500336948cbdd63ee"],
            notes="Cedalion backend releases",
        ),
        AllowedSource(
            source_type=SourceType.PYPI,
            url_pattern="pypi://",
            notes="Standard PyPI packages",
        ),
    ]
)


class InstallPolicyManager(BaseModel):
    """Manages installation policies.

    Enforces:
    - Default policy is "never"
    - Approval is per explicit plan ID and revision
    - No silent auto-installation
    """

    default_policy: str = "never"
    approved_plans: dict[str, str] = Field(default_factory=dict)

    def get_policy(self, plan_key: str) -> str:
        """Get the installation policy for a plan.

        Returns:
            "never" if not approved, "approved_once" if approved
        """
        return self.approved_plans.get(plan_key, self.default_policy)

    def approve_plan(self, plan_key: str) -> None:
        """Approve a plan for one-time installation."""
        self.approved_plans[plan_key] = "approved_once"

    def reject_plan(self, plan_key: str) -> None:
        """Reject a plan (explicit rejection)."""
        self.approved_plans[plan_key] = "rejected"

    def consume_approval(self, plan_key: str) -> bool:
        """Atomically take an explicit one-shot decision when creating a task."""
        return self.approved_plans.pop(plan_key, None) == "approved_once"

    def is_approved(self, plan_key: str) -> bool:
        """Check if a plan is approved for installation."""
        return self.get_policy(plan_key) == "approved_once"


# Global policy manager
_policy_manager = InstallPolicyManager()


def get_policy_manager() -> InstallPolicyManager:
    """Get the global installation policy manager."""
    return _policy_manager


def get_allowlist() -> SourceAllowlist:
    """Get the global source allowlist."""
    return DEFAULT_ALLOWLIST
