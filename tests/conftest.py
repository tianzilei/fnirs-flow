"""Shared fixtures for fnirs-flow tests."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    """Only a bare invocation at the project root selects the complete suite."""
    if config.invocation_params.args or Path.cwd().resolve() != Path(__file__).resolve().parents[1]:
        return None
    from tests.full_suite import run_complete

    return run_complete(config)


def pytest_configure(config):
    """Isolate test runtime files and register custom markers."""
    basetemp = config.getoption("basetemp")
    temp_parent = Path(basetemp).resolve().parent if basetemp else None
    workspace = tempfile.TemporaryDirectory(prefix="fnirs-flow-tests-", dir=temp_parent)
    config.add_cleanup(workspace.cleanup)
    root = Path(workspace.name)
    mne_home = root / "mne"
    mne_home.mkdir()

    environment = pytest.MonkeyPatch()
    config.add_cleanup(environment.undo)
    for name in ("TMP", "TEMP", "TMPDIR", "PYTEST_DEBUG_TEMPROOT"):
        environment.setenv(name, str(root))
    environment.setattr(tempfile, "tempdir", str(root))
    for name, value in {
        "MPLCONFIGDIR": str(root / "matplotlib"),
        "_MNE_FAKE_HOME_DIR": str(mne_home),
        "MNE_HOME": str(mne_home),
        "MNE_DONTWRITE_HOME": "true",
    }.items():
        if name not in os.environ:
            environment.setenv(name, value)

    config.addinivalue_line("markers", "core: marks tests as core (no MNE/Cedalion required)")
    config.addinivalue_line("markers", "full: marks tests as full (requires MNE)")
    config.addinivalue_line("markers", "cedalion: marks tests as cedalion (requires Cedalion)")
    config.addinivalue_line("markers", "adapter: marks tests as adapter (requires MNE or Cedalion)")
    config.addinivalue_line("markers", "real_data: marks tests that use real local datasets")


@pytest.fixture
def mne_motor_recording(monkeypatch, tmp_path):
    datasets = pytest.importorskip("mne.datasets.fnirs_motor")
    dataset = tmp_path / "motor"
    dataset.mkdir()
    recording = dataset / "sub-01_task-motor_run-01.snirf"
    recording.touch()
    monkeypatch.setattr(datasets, "data_path", lambda: dataset)
    return recording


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


@pytest.fixture
def legacy_guided_cli_reads(monkeypatch):
    """Select catalog-based reads for mocks that implement the older server routes."""
    from fnirs_flow import cli_task

    monkeypatch.setattr(cli_task, "_read_v1", lambda *_: None)
