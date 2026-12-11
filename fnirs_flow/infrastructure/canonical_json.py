"""Compatibility re-exports; canonical JSON lives in :mod:`fnirs_flow.domain.canonical_json`."""

from __future__ import annotations

from fnirs_flow.domain.canonical_json import canonical_json_bytes as canonical_json_bytes
from fnirs_flow.domain.canonical_json import canonical_json_sha256 as canonical_json_sha256

__all__ = ["canonical_json_bytes", "canonical_json_sha256"]
