"""Compatibility re-exports.

The content-addressed preprocessing cache now lives in
:mod:`fnirs_flow.infrastructure.preprocessing_cache` so adapters can reuse it
without importing the execution package.
"""

from __future__ import annotations

from fnirs_flow.infrastructure.preprocessing_cache import OPERATIONS as OPERATIONS
from fnirs_flow.infrastructure.preprocessing_cache import CacheStep as CacheStep
from fnirs_flow.infrastructure.preprocessing_cache import SourceFingerprint as SourceFingerprint
from fnirs_flow.infrastructure.preprocessing_cache import cached_signal as cached_signal

__all__ = ["CacheStep", "OPERATIONS", "SourceFingerprint", "cached_signal"]
