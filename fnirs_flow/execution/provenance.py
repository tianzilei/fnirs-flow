"""Provenance re-exports.

The record contract lives in :mod:`fnirs_flow.domain.artifacts` so adapters can
emit provenance without importing the execution package.
"""

from __future__ import annotations

from fnirs_flow.domain.artifacts import ProvenanceRecord as ProvenanceRecord

__all__ = ["ProvenanceRecord"]
