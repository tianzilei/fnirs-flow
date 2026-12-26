"""Old archives must not substitute for missing, changed, or unverifiable evidence."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from fnirs_flow.application import flow_use_cases as flows
from fnirs_flow.application import package_use_cases as packages
from fnirs_flow.application import run_exports as runs
from fnirs_flow.application.errors import StaleCompiledPlanError
from fnirs_flow.domain.errors import ProjectBundleError
from fnirs_flow.exporters import package_exporter as exp
from fnirs_flow.infrastructure.project_store import ProjectStore
from tests.test_project_integrity import _flow


def test_failed_archives_are_preserved_but_not_accepted(tmp_path):
    root = tmp_path / "attempts" / "run"
    archive = root / "results" / "run_archive.json"
    archive.parent.mkdir(parents=True)
    for path in (archive, root / "archive_reference.json", root / "job.json"):
        path.write_text("{")
    assert not packages._read_export_attempts(tmp_path, "project")
    runs.compact_inline_run_archives(tmp_path)
    assert archive.read_text() == "{"
    assert runs.run_archive_status(tmp_path, "project", "run") == (True, None)


def test_unreadable_committed_evidence_blocks_lookup_and_reexport(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    pid = store.create("sample").id
    for name in ("read_committed_output_json", "extract_committed_project"):
        monkeypatch.setattr(store, name, Mock(side_effect=ProjectBundleError("corrupt")))
    with pytest.raises(runs.RunExportError) as lookup:
        runs.read_formal_run_package(store, pid, "run")
    assert lookup.value.code == "RUN_PACKAGE_INVALID"
    with pytest.raises(runs.RunExportError) as export:
        packages._export_formal_run_package(store, pid, "run", None, False)
    assert export.value.code == "RUN_EVIDENCE_INCOMPLETE"


def test_project_package_disappears_during_verification(tmp_path, monkeypatch):
    path = tmp_path / "project-run.fnirsflow.zip"
    path.write_bytes(b"run")
    before = path.lstat()
    monkeypatch.setattr(runs, "verify_formal_run_package", Mock())
    monkeypatch.setattr(exp, "read_single_run_content", Mock(side_effect=ValueError("invalid receipt")))
    assert runs.reuse_published_run_package(tmp_path, "project", "run", lambda: ({}, {})) is None
    path.unlink()
    with pytest.raises(runs.RunExportError) as changed:
        runs._check_package_unchanged(path, before)
    assert changed.value.code == "RUN_PACKAGE_CHANGED"
    monkeypatch.setattr(Path, "lstat", Mock(side_effect=OSError("busy")))
    with pytest.raises(runs.RunExportError, match="checked again"):
        runs._check_package_unchanged(path, before)
    with pytest.raises(runs.RunExportError, match="opened"):
        runs._locate_published_run_package(tmp_path, "project", "run", include_history=False)


def test_corrupted_compiled_flow_must_not_supply_export_metadata(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    pid = store.create("project").id
    store.update_flow(pid, _flow("trial"))
    flows.compile_project_flow(store, pid)
    target = store.get_output_dir(pid) / "compiled" / "flow.json"
    original = target.read_bytes()
    target.write_text("{")
    with pytest.raises(StaleCompiledPlanError):
        flows.assert_compiled_plan_current(store, pid)
    # Simulate a change between the initial check and selecting the export snapshot.
    target.write_bytes(original)
    flows.assert_compiled_plan_current(store, pid)

    def change(*args):
        flows.assert_compiled_plan_current(*args)
        target.write_text("{")

    monkeypatch.setattr(packages, "assert_compiled_plan_current", change)
    with pytest.raises(StaleCompiledPlanError, match="Compiled Flow is unreadable") as error:
        packages._export_workspace_package(store, store.get(pid), None, None, False, None)
    assert isinstance(error.value.__cause__, json.JSONDecodeError)
    assert target.read_text() == "{"
