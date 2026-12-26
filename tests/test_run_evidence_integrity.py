"""Run acceptance requires exact counts, file identity and snapshot provenance."""

import json
import shutil
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api import app as api
from fnirs_flow.application import package_use_cases as packages
from fnirs_flow.application import run_exports as runs
from fnirs_flow.exporters import package_exporter, package_verifier
from tests.test_api_export import _create_and_compile_flow, _save_export_run
from tests.test_api_export import setup_store as setup_store


@pytest.fixture
def saved(tmp_path):
    store = api.get_store()
    client = TestClient(api.app)
    pid = _create_and_compile_flow(client, tmp_path)
    snapshot, run, record, channel, *_ = _save_export_run(client, store, pid, archive_format="inline")
    committed = tmp_path / "committed"
    store.extract_committed_project(pid, committed)
    directory = committed / "outputs" / "attempts" / run
    return store, pid, run, snapshot, committed, runs._json(directory / "job.json"), directory / "results", channel


@pytest.mark.parametrize("key,number", [("failed", False), ("successful", True), ("successful", 1.0)])
def test_only_integer_counters_can_certify_success(key, number):
    result = dict(attempt_id="run", successful=1, failed=0, total_runs=1)
    result[key] = number
    with pytest.raises(runs.RunExportError):
        runs._require_completed_run(dict(attempt_id="run", status="completed", result=result), "run")


def test_counted_success_cannot_hide_failed_recording():
    completed = dict(run_id="a", status="completed")
    failed = dict(run_id="b", status="failed")
    result = dict(attempt_id="run", successful=1, failed=0, total_runs=1, runs=[completed])
    attempt = dict(attempt_id="run", status="completed", result=result)
    summary = dict(attempt_id="run", successful_runs=1, run_results=[completed])

    def read():
        return runs._run_identity("run", attempt, summary, dict(run_id="run"), [dict(snapshot_id="s")])

    assert read() == ("s", {"a"})
    for key, value in [
        ("successful_runs", True),
        ("failed_runs", False),
        ("total_runs", 2),
        ("run_results", [completed, failed]),
    ]:
        before = summary.copy()
        summary[key] = value
        with pytest.raises(runs.RunExportError):
            read()
        summary.clear()
        summary.update(before)
    result["runs"].append(failed)
    evidence = runs._export_method_evidence(attempt, {"a"}, 1024)
    assert [r.record_id for r in evidence.recordings] == ["a"]
    with pytest.raises(runs.RunExportError):
        read()


def test_saved_output_hashes_and_legacy_copy(saved, tmp_path):
    store, pid, run, snap, committed, job, root, channel = saved
    path = root / channel
    path.write_bytes(b"stale")
    with pytest.raises(ValueError, match="checksum"):
        runs._copy_legacy_results(root, tmp_path / "copy")
    for message in ["belong", "Missing"]:
        with pytest.raises(runs.RunExportError, match=message):
            runs._assert_original_results(root, run, job, methods_only=False)
        path.unlink(missing_ok=True)


def test_incomplete_seals_do_not_get_compacted_or_opened(saved):
    store, pid, run, snap, committed, job, root, channel = saved
    outputs = committed / "outputs"
    path = root / "run_archive.json"
    seal = runs._json(path)
    for change in [dict(files=[]), dict(files={}), dict(run_id="other"), dict(confirmation=dict(confirmation_id="s"))]:
        path.write_text(json.dumps(dict(seal, **change)))
        with pytest.raises(ValueError):
            runs._verified_run_seal(root, outputs, run, job)
        if "files" in change:
            runs.compact_inline_run_archives(outputs)
            assert (root / "compiled/plan.json").is_file()


def test_ordinary_result_view_requires_original_snapshot(saved):
    store, pid, run, snap, committed, job, root, channel = saved

    def view():
        return runs.open_run_results(store, pid, run, job, committed=committed, committed_reason="")

    with view() as result:
        assert (result / channel).is_file()
    job["project_id"] = "other"
    with pytest.raises(runs.RunExportError), view():
        pytest.fail("foreign result")
    job["project_id"] = pid
    job["snapshot_id"] = "other"
    with pytest.raises(runs.RunExportError), view():
        pytest.fail("wrong anchor")
    job["snapshot_id"] = snap
    metadata = committed / "project.json"
    saved_project = runs._json(metadata)
    for snapshots in [[], [dict(snapshot_id=snap, flow={"flow_id": "other", "flow_atoms": []})]]:
        metadata.write_text(json.dumps(dict(saved_project, snapshots=snapshots)))
        with pytest.raises(runs.RunExportError), view():
            pytest.fail("missing or mismatched snapshot")


def test_formal_publication_requires_exact_project_and_contents(saved, tmp_path, monkeypatch):
    store, pid, run, snap, committed, job, root, channel = saved
    receipt = packages.export_project_package(store, pid, run_id=run)
    path = Path(receipt.package_path)

    def verify(item, project=pid, **kw):
        return runs.verify_formal_run_package(item, item.lstat(), project, run, **kw)

    link = tmp_path / "link"
    link.symlink_to(path.parent)
    with pytest.raises(runs.RunExportError, match="symbolic"):
        runs.check_formal_package_directory(link, path.parent)
    with pytest.raises(runs.RunExportError):
        verify(link, include_history=False)
    with pytest.raises(runs.RunExportError):
        verify(path, "other", include_history=False)
    with pytest.raises(runs.RunExportError) as wrong_history:
        verify(path, include_history=True)
    assert wrong_history.value.code == "RUN_PACKAGE_INVALID"
    partial = tmp_path / "partial.zip"
    with zipfile.ZipFile(partial, "w") as archive:
        archive.writestr("manifest.json", '{"files":{}}')
    monkeypatch.setattr(
        package_verifier, "verify_package", Mock(return_value=Mock(valid=True, profile=runs.EXPORT_PROFILE))
    )
    with pytest.raises(runs.RunExportError) as invalid:
        verify(partial, include_history=False)
    assert "manifest" in str(invalid.value.__cause__)
    monkeypatch.setattr(
        runs, "verify_formal_run_package", Mock(side_effect=runs.RunExportError("RUN_PACKAGE_CHANGED", "changed"))
    )
    with pytest.raises(runs.RunExportError, match="changed"):
        runs.reuse_published_run_package(store.get_run_package_dir(pid), pid, run, lambda: ({}, {}))


def test_published_package_comparison_is_type_sensitive(tmp_path, monkeypatch):
    path = tmp_path / "p-run.fnirsflow.zip"
    path.touch()
    monkeypatch.setattr(runs, "verify_formal_run_package", lambda *a, **k: object())
    monkeypatch.setattr(package_exporter, "read_single_run_content", lambda _: (dict(flag=True), {}))
    assert runs.reuse_published_run_package(tmp_path, "p", "run", lambda: (dict(flag=1), {})) is None


def test_legacy_selection_requires_a_unique_original_revision(saved, monkeypatch):
    store, pid, run, snap, committed, job, root, channel = saved

    def read():
        return runs.open_run_export(store, pid, run, None, job, committed=committed, committed_reason="changed")

    (committed / "project.json").write_text('{"snapshots":[]}')
    with pytest.raises(runs.RunExportError, match="compiled Flow"), read():
        pytest.fail("missing snapshot")
    shutil.rmtree(root)
    monkeypatch.setattr(store, "get_version_history", lambda _: [])
    with pytest.raises(runs.RunExportError, match="unique retained"), read():
        pytest.fail("ambiguous revision")


def test_preserve_only_committed_finished_jobs(tmp_path):
    store = Mock()
    job = tmp_path / "attempts" / "run" / "job.json"
    job.parent.mkdir(parents=True)
    job.touch()
    store.get_version_history.return_value = []
    assert runs.preserve_legacy_run_results(store, "p", tmp_path) == []
    store.get_version_history.return_value = [dict(reason="execute_run")]
    for record in [None, dict(project_id="p", status="completed", confirmation_id="x")]:

        def extract(project, root):
            target = root / "outputs" / "attempts" / "run" / "job.json"
            if record:
                target.parent.mkdir(parents=True)
                target.write_text(json.dumps(record))
            return {}

        store.extract_committed_project.side_effect = extract
        assert runs.preserve_legacy_run_results(store, "p", tmp_path) == []


def test_hidden_files_do_not_propagate_to_unscoped_results(tmp_path):
    root = tmp_path / "attempts" / "attempt" / "results"
    root.mkdir(parents=True)
    (root / "._info").write_text("metadata")
    runs.archive_run_results(root, tmp_path, "snapshot")
    assert not (tmp_path / "._info").exists()


def test_archive_rejects_changed_or_missing_jobs_without_retiring_results(saved, monkeypatch):
    store, pid, run, snap, committed, job, root, channel = saved
    with pytest.raises(runs.RunExportError) as absent:
        runs.archive_formal_run(store, pid, "absent", archived_by="Me")
    assert absent.value.code == "RUN_ARCHIVE_NOT_APPLICABLE"
    extract = store.extract_committed_project

    def wrong(project, destination):
        result = extract(project, destination)
        target = destination / "outputs" / "attempts" / run / "job.json"
        target.write_text(json.dumps(dict(job, project_id="other")))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(store, "extract_committed_project", wrong)
        with pytest.raises(runs.RunExportError, match="identity"):
            runs.archive_formal_run(store, pid, run, archived_by="Me")
    with pytest.raises(runs.RunExportError) as changed:
        runs.archive_formal_run(store, pid, run, archived_by="Me", expected_review_id="0" * 64)
    assert changed.value.code == "RUN_PACKAGE_CHANGED"
    before = store.get(pid).revision
    original = shutil.rmtree

    def fail_on_retirement(folder, *args, **kw):
        if Path(folder).name != "results" or not kw.get("ignore_errors"):
            return original(folder, *args, **kw)

    monkeypatch.setattr(runs.shutil, "rmtree", fail_on_retirement)
    with pytest.raises(OSError, match="removed"):
        runs.archive_formal_run(store, pid, run, archived_by="Me")
    assert store.get(pid).revision == before
    assert (store.get_output_dir(pid) / "attempts" / run / "results" / channel).is_file()


def test_verified_capsule_must_match_project_and_signed_reference(saved, tmp_path, monkeypatch):
    store, pid, run, snap, _, job, _, _ = saved
    receipt = runs.archive_formal_run(store, pid, run, archived_by="Me")
    assert receipt.snapshot_id == snap
    project = tmp_path / "second"
    store.extract_committed_project(pid, project)
    results = project / "outputs" / "attempts" / run / "results"

    def view():
        return runs.open_run_export(store, pid, run, snap, job, committed=project, committed_reason="")

    results.mkdir()
    with pytest.raises(runs.RunExportError), view():
        pytest.fail("two sources")
    results.rmdir()
    original = runs.extract_run_archive

    def tamper(archive, project_id, digest, capsule):
        original(archive, project_id, digest, capsule)
        path = capsule / "project.json"
        info = runs._json(path)
        if damage == "run":
            info["archive_run_id"] = "different"
        if damage == "snapshot":
            info["snapshots"] = [False]
        if damage == "metadata":
            info["snapshots"][0]["description"] = "changed"
        if damage == "signature":
            seal = capsule / "outputs" / "run_archive.json"
            seal.write_text(json.dumps(dict(runs._json(seal), archived_by="Other")))
        path.write_text(json.dumps(info))

    monkeypatch.setattr(runs, "extract_run_archive", tamper)
    for damage in ("run", "snapshot", "signature", "metadata"):
        with pytest.raises(runs.RunExportError) as invalid, view():
            pytest.fail("capsule mismatch")
        assert invalid.value.code == "RUN_EVIDENCE_INCOMPLETE"
    damage = "run"
    with pytest.raises(ValueError, match="different run"):
        runs.read_archived_run_approval(project, store.get_run_archive_dir(), pid, run, snap)
