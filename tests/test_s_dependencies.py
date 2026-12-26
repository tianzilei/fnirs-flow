"""Workflow plans must remain blocked on failed detection or partial installs."""

import importlib.metadata as metadata
import json
import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import fnirs_flow
from fnirs_flow.adapters.backend_worker_profiles import BackendWorkerProfile
from fnirs_flow.dependencies import installer, probes
from fnirs_flow.dependencies.models import PlanStatus
from fnirs_flow.dependencies.module_probe import module_exists
from fnirs_flow.dependencies.provenance import ProvenanceTracker
from fnirs_flow.dependencies.resolver import DependencyResolver
from tests.test_installation_publication import state  # noqa: F401


def test_unavailable_distribution_or_missing_module_spec(monkeypatch):
    monkeypatch.setitem(sys.modules, "unknown_plugin", ModuleType("unknown_plugin"))
    assert not module_exists("unknown_plugin")
    absent = metadata.PackageNotFoundError
    monkeypatch.setattr(metadata, "version", Mock(side_effect=[absent, absent, absent, "1.5", absent]))
    source = Path(fnirs_flow.__file__)
    fallback = runpy.run_path(str(source))["__version__"]
    assert f'version = "{fallback}"' in (source.parents[1] / "pyproject.toml").read_text()
    for call, label in (
        (probes.probe_cedalion_capabilities, "Cedalion"),
        (probes.probe_mne_nirs_capabilities, "MNE"),
        (probes.probe_mne_nirs_capabilities, "MNE-NIRS"),
    ):
        result = call()
        assert (
            not result["installed"]
            and not result["capabilities"]
            and result["errors"] == [label + " package not installed"]
        )


def test_missing_interpreter_is_not_an_empty_success(tmp_path):
    resolver = DependencyResolver()
    resolver._workers = {"mne_nirs": BackendWorkerProfile("mne_nirs", tmp_path / "gone")}
    plan = resolver.resolve({"atoms": [dict(atom_id="filter", backend_id="mne_nirs")]})
    assert plan.status == PlanStatus.BLOCKED and not plan.is_satisfied()
    assert "BACKEND_WORKER_UNAVAILABLE" in str(plan.warnings)
    assert not plan.environment_actions and not plan.network_required


def test_os_error_is_a_recorded_install_failure(state, monkeypatch, tmp_path):  # noqa: F811
    failure = Mock(side_effect=OSError("token=private"))
    monkeypatch.setattr(
        installer, "subprocess", SimpleNamespace(run=failure, TimeoutExpired=installer.subprocess.TimeoutExpired)
    )
    task = installer.InstallationOrchestrator(state.manager, state.installer).install_from_plan(
        state.plan, state.approval
    )
    assert task.status == "failed" and failure.called
    assert state.installer.get_task(task.task_id) == task
    tracker = ProvenanceTracker(tmp_path)
    receipt = tracker.write_installation_record(task).read_text()
    assert "private" not in receipt and json.loads(receipt)["status"] == "failed"
    doc = json.loads(tracker.write_probe_results("demo", {"installed": False}).read_text())
    assert doc["backend_id"] == "demo" and doc["probe_results"] == {"installed": False}


def test_failed_rename_cannot_publish_or_discard_staging(state, monkeypatch):  # noqa: F811
    manager = state.manager
    manager.create_environment("worker", "1")
    monkeypatch.setattr(Path, "rename", Mock(side_effect=OSError("busy")))
    assert not manager.publish_environment("worker", "1")
    assert not manager.quarantine_environment("worker", "1")
    assert manager.staging_path("worker", "1").is_dir()
    assert not manager.environment_exists("worker", "1")
