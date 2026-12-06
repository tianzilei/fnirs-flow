"""Shared fixtures for fnirs-flow tests."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_TMP = PROJECT_ROOT / ".tmp" / "pytest"
MNE_HOME = PROJECT_ROOT / ".tmp" / "mne"
TEST_TMP.mkdir(parents=True, exist_ok=True)
MNE_HOME.mkdir(parents=True, exist_ok=True)

os.environ["TMP"] = str(TEST_TMP)
os.environ["TEMP"] = str(TEST_TMP)
os.environ["TMPDIR"] = str(TEST_TMP)
os.environ["PYTEST_DEBUG_TEMPROOT"] = str(TEST_TMP)
tempfile.tempdir = str(TEST_TMP)
os.environ.setdefault("_MNE_FAKE_HOME_DIR", str(MNE_HOME))
os.environ.setdefault("MNE_HOME", str(MNE_HOME))
os.environ.setdefault("MNE_DONTWRITE_HOME", "true")


_sample_data_root = os.environ.get("FNIRS_SAMPLE_DATA_ROOT", "").strip()
SAMPLE_DATA_ROOT = Path(_sample_data_root) if _sample_data_root else None


def _bids_sample_root() -> Path | None:
    if SAMPLE_DATA_ROOT is None:
        return None
    candidate = SAMPLE_DATA_ROOT / "BIDS-NIRS-Tapping-master"
    return candidate if (candidate / "participants.tsv").is_file() else None


@pytest.fixture
def bids_sample_root() -> Path:
    """Local BIDS-NIRS-Tapping sample bundled outside the repository."""
    root = _bids_sample_root()
    if root is None:
        pytest.skip(
            "BIDS-NIRS-Tapping sample dataset not found; set FNIRS_SAMPLE_DATA_ROOT "
            "to the directory that contains BIDS-NIRS-Tapping-master"
        )
    return root


def pytest_configure(config):
    """Register custom markers."""
    config.addinivalue_line("markers", "core: marks tests as core (no MNE/Cedalion required)")
    config.addinivalue_line("markers", "full: marks tests as full (requires MNE)")
    config.addinivalue_line("markers", "cedalion: marks tests as cedalion (requires Cedalion)")
    config.addinivalue_line("markers", "adapter: marks tests as adapter (requires MNE or Cedalion)")
    config.addinivalue_line("markers", "real_data: marks tests that use real local datasets")


def _minimal_flow_dict() -> dict[str, Any]:
    """Build a fresh minimal legacy flow for each test."""
    return {
        "schema_version": "0.1.0",
        "flow_id": "test-flow-001",
        "name": "Test Flow",
        "description": "A minimal test flow",
        "nodes": [
            {
                "id": "node-1",
                "type": "dataset_discovery",
                "category": "data",
                "position": {"x": 0, "y": 0},
                "config": {"dataset_id": "test-dataset"},
                "status": "ready",
                "ports": [{"name": "output", "direction": "out", "schema": "TestData", "required": True}],
            },
            {
                "id": "node-2",
                "type": "optical_density",
                "category": "preprocessing",
                "position": {"x": 200, "y": 0},
                "config": {},
                "status": "ready",
                "ports": [
                    {"name": "input", "direction": "in", "schema": "TestData", "required": True},
                    {
                        "name": "output",
                        "direction": "out",
                        "schema": "OpticalDensityData",
                        "required": True,
                    },
                ],
            },
        ],
        "edges": [
            {
                "id": "edge-1",
                "source": "node-1",
                "target": "node-2",
                "source_handle": "output",
                "target_handle": "input",
            }
        ],
        "adapter_registry": [],
        "metadata": {
            "created_at": "2026-01-01T00:00:00Z",
            "modified_at": "2026-01-01T00:00:00Z",
        },
    }


@pytest.fixture
def minimal_flow_factory() -> Callable[..., dict[str, Any]]:
    """Return isolated minimal flows with optional top-level overrides."""

    def build(**overrides: Any) -> dict[str, Any]:
        flow = _minimal_flow_dict()
        flow.update(deepcopy(overrides))
        return flow

    return build


@pytest.fixture
def minimal_flow_dict(minimal_flow_factory: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    """Minimal valid flow dict kept for tests that do not need customization."""
    return minimal_flow_factory()
