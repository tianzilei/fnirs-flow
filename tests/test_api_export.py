"""Tests for the export-package API endpoint."""

from __future__ import annotations

import json
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore
from fnirs_flow.infrastructure.filesystem import is_visible_data_file, remove_macos_metadata_paths


def _put_flow(client, url, **kwargs):
    """Ordinary test saves carry the version read by that editor."""
    current = client.get(url)
    headers = {"If-Match": current.headers["etag"]} if "etag" in current.headers else {}
    return client.put(url, headers=headers, **kwargs)


@pytest.fixture(autouse=True)
def setup_store(tmp_path):
    """Use a temporary store for each test."""
    import fnirs_flow.api.app as api_module

    store = ProjectStore(tmp_path)
    with patch.object(api_module, "_store", store):
        yield


def _create_and_compile_flow(client, tmp_path):
    """Helper: create project, set demo flow, compile."""
    demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
    flow = json.loads(demo_path.read_text())

    proj = client.post("/api/projects", json={"name": "Export Test"}).json()
    pid = proj["id"]
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": flow})
    client.post(f"/api/projects/{pid}/compile")
    return pid


def test_formal_package_verification_classifies_a_failed_read_during_replacement(tmp_path, monkeypatch):
    from fnirs_flow.application.run_exports import RunExportError, verify_formal_run_package
    from fnirs_flow.exporters import package_verifier

    package = tmp_path / "formal.zip"
    package.write_bytes(b"earlier publication")
    before = package.lstat()
    replacement = tmp_path / "replacement.zip"
    replacement.write_bytes(b"replacement publication")

    def replace_during_read(path, *, expected_profile):
        assert path == package
        replacement.replace(path)
        raise zipfile.BadZipFile("The verified version changed during the read")

    monkeypatch.setattr(package_verifier, "verify_package", replace_during_read)
    with pytest.raises(RunExportError) as error:
        verify_formal_run_package(package, before, "project", "run", include_history=False)
    assert error.value.code == "RUN_PACKAGE_CHANGED"


def test_export_package_success(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)

    resp = client.post(f"/api/projects/{pid}/export-package")
    assert resp.status_code == 200
    data = resp.json()
    assert "package_path" in data
    assert data["size_bytes"] > 0
    assert data["run_evidence"] is None

    # Verify the zip is valid and contains expected files
    pkg = Path(data["package_path"])
    assert pkg.exists()
    downloaded = client.get(data["download_url"])
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "application/zip"
    assert downloaded.headers["content-disposition"].startswith("attachment;")
    assert downloaded.content == pkg.read_bytes()
    download_path = f"/api/projects/{pid}/export-package/download"
    unrelated = tmp_path / "unrelated.fnirsflow.zip"
    unrelated.write_bytes(pkg.read_bytes())
    assert client.get(download_path, params={"file": str(unrelated)}).status_code == 404
    unrelated_link = pkg.parent / "external.fnirsflow.zip"
    unrelated_link.symlink_to(unrelated)
    download_url = data["download_url"].replace(pkg.name, unrelated_link.name)
    assert client.get(download_url).status_code == 404
    with zipfile.ZipFile(pkg) as zf:
        names = zf.namelist()
        assert "plan.json" in names
        assert "flow_snapshot.json" in names
        assert "history/snapshots.jsonl" not in names
        assert "RELINK_INSTRUCTIONS.json" in names
        assert "manifest.json" in names


def test_legacy_export_keeps_a_single_flow_revision_while_another_worker_writes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application import package_use_cases
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    project_id = _create_and_compile_flow(client, tmp_path)
    original = client.get(f"/api/projects/{project_id}/flow").json()["flow_id"]
    store = api_module.get_store()
    observer = ProjectStore(tmp_path)
    exporting = Event()
    writing = Event()
    save_package = package_use_cases._write_project_package

    def check_then_package(*args, **kwargs):
        exporting.set()
        assert not writing.wait(0.25)
        return save_package(*args, **kwargs)

    def update_flow():
        assert exporting.wait(5)
        with ProjectTransaction(observer, project_id, "new_flow") as transaction:
            writing.set()
            observer.update_flow(project_id, {"flow_id": "next"})
            transaction.commit()

    monkeypatch.setattr(package_use_cases, "_write_project_package", check_then_package)
    with ThreadPoolExecutor(max_workers=2) as pool:
        edit = pool.submit(update_flow)
        output = pool.submit(package_use_cases.export_project_package, store, project_id).result(timeout=15)
        edit.result(timeout=15)

    with zipfile.ZipFile(output.package_path) as package:
        assert json.loads(package.read("plan.json"))["flow_id"] == original
        assert json.loads(package.read("flow_snapshot.json"))["flow"]["flow_id"] == original
    assert observer.get_flow(project_id)["flow_id"] == "next"


def test_export_honors_snapshot_attempt_and_history_options(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)
    first_snapshot = client.post(f"/api/projects/{pid}/snapshots").json()

    import fnirs_flow.api.app as api_module

    attempts_dir = api_module.get_store().get_output_dir(pid) / "attempts"
    for attempt_id in ("attempt-one", "attempt-two"):
        attempt_dir = attempts_dir / attempt_id
        attempt_dir.mkdir(parents=True)
        (attempt_dir / "job.json").write_text(
            json.dumps(
                {
                    "project_id": pid,
                    "attempt_id": attempt_id,
                    "snapshot_id": first_snapshot["snapshot_id"],
                    "status": "completed",
                }
            ),
            encoding="utf-8",
        )

    response = client.post(
        f"/api/projects/{pid}/export-package",
        json={
            "snapshot_id": first_snapshot["snapshot_id"],
            "attempt_id": "attempt-one",
            "include_history": True,
        },
    )

    assert response.status_code == 200
    with zipfile.ZipFile(response.json()["package_path"]) as archive:
        assert json.loads(archive.read("flow_snapshot.json"))["snapshot_id"] == first_snapshot["snapshot_id"]
        assert json.loads(archive.read("action_attempt.json"))["attempt_id"] == "attempt-one"
        snapshot_history = archive.read("history/snapshots.jsonl").decode().splitlines()
        attempt_history = archive.read("history/attempts.jsonl").decode().splitlines()
        assert len(snapshot_history) == 1
        assert {json.loads(line)["attempt_id"] for line in attempt_history} == {
            "attempt-one",
            "attempt-two",
        }


def test_export_rejects_unknown_snapshot_or_attempt(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)

    unknown_snapshot = client.post(
        f"/api/projects/{pid}/export-package",
        json={"snapshot_id": "snap-missing"},
    )
    unknown_attempt = client.post(
        f"/api/projects/{pid}/export-package",
        json={"attempt_id": "attempt-missing"},
    )

    assert unknown_snapshot.status_code == 422
    assert unknown_attempt.status_code == 422
    assert unknown_snapshot.json()["detail"]["code"] == "EXPORT_REQUEST_INVALID"


def test_export_method_evidence_uses_observed_steps_and_bound_approval():
    from fnirs_flow.application.run_exports import _export_method_evidence

    approval_id, plan_hash = "a" * 64, "b" * 64
    attempt = {
        "project_id": "project",
        "confirmation_id": approval_id,
        "approval_status": "confirmed",
        "confirmation": {
            "project_id": "project", "confirmation_id": approval_id,
            "plan": {"execution_plan_sha256": plan_hash, "formal_record_ids": ["one", "two"],
                     "short_channel": "apply"},
        },
        "result": {"runs": [
            {"run_id": "one", "status": "completed", "atom_results": [
                {"atom_id": "guided_short_channel", "status": "skipped"},
            ]},
            {"run_id": "two", "status": "completed"},
        ]},
    }
    evidence = _export_method_evidence(attempt, {"one", "two"}, 4096)
    assert evidence.model_dump() == {
        "confirmation_id": approval_id, "execution_plan_sha256": plan_hash,
        "recordings": [{"record_id": "one", "short_channel_status": "skipped"},
                       {"record_id": "two", "short_channel_status": None}],
    }
    unbound = _export_method_evidence({**attempt, "confirmation_id": "c" * 64}, {"one", "two"}, 4096)
    assert unbound.confirmation_id is None and unbound.execution_plan_sha256 is None
    assert unbound.recordings == evidence.recordings


@pytest.mark.parametrize("group_evidence", ["legacy", "verified", "missing", "wrong_checksum"])
@pytest.mark.parametrize("archive_format", ["revision", "inline", "shared"])
def test_run_id_uses_original_execution_revision(tmp_path, monkeypatch, group_evidence, archive_format):
    import shutil

    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.execution_receipts import compact_run_receipt
    from fnirs_flow.application.run_exports import archive_guided_run, compact_inline_run_archives
    from fnirs_flow.exporters import package_exporter
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    project_id = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project_id}"
    store = api_module.get_store()
    snapshot_id = client.post(f"{prefix}/snapshots").json()["snapshot_id"]
    run_id = "attempt-original"
    archived = archive_format != "revision"
    record_id = "sub-01_task-test"
    channel = f"derivatives/channel/{record_id}_channel_results.csv"
    group = "derivatives/group/channel_group_summary.csv"
    table = b"channel,estimate\n1,2\n"
    artifact = {"artifact_id": "channel", "type": "table", "relative_path": channel}
    recording = {"run_id": record_id, "status": "completed", "artifacts": [artifact],
                 "atom_results": [{"atom_id": "model", "status": "completed", "artifacts": [artifact]}]}
    artifacts = [{"uri": f"project://outputs/{channel}", "sha256": sha256(table).hexdigest()}]
    if group_evidence in {"verified", "wrong_checksum"}:
        recorded_group = table if group_evidence == "verified" else b"channel,estimate\n1,10\n"
        artifacts.append({"uri": f"project://outputs/{group}", "sha256": sha256(recorded_group).hexdigest()})
    with ProjectTransaction(store, project_id, reason=f"execute_{run_id}") as tx:
        payloads = {
            "plan.json": {"description": "Unrelated root-level plan"},
            "execution_summary.json": {"attempt_id": "attempt-unrelated"},
            "provenance_log.json": [{"snapshot_id": "snap-unrelated"}],
            "compiled/data_manifest.json": {"dataset_id": "historical-fixture", "subject_session_runs": []},
            "logs/execution_summary.json": {"attempt_id": run_id, "successful_runs": 1, "run_results": [recording]},
            "logs/artifact_manifest.json": {
                "run_id": run_id,
                "artifacts": artifacts,
            },
            "logs/provenance_log.json": [{"snapshot_id": snapshot_id}],
            "logs/failure_manifest.json": {"failures": []},
            f"attempts/{run_id}/job.json": {
                "project_id": project_id, "attempt_id": run_id, "status": "completed", "snapshot_id": "",
                "created_at": "2026-01-01T00:00:00Z",
                "result": {"attempt_id": run_id, "snapshot_id": snapshot_id, "total_runs": 1,
                           "successful": 1, "failed": 0, "runs": [recording]},
            },
        }
        for name, payload in payloads.items():
            destination = tx.output_dir / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith("/job.json") and archive_format == "shared":
                compact_run_receipt(payload)
            destination.write_text(json.dumps(payload), encoding="utf-8")
        for relative in (channel,) if group_evidence == "missing" else (channel, group):
            destination = tx.output_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(table)
        if archived:
            results = tx.output_dir / "attempts" / run_id / "results"
            for name in ("compiled", "logs", "derivatives"):
                shutil.copytree(tx.output_dir / name, results / name)
            (results / "scratch.bin").write_bytes(b"disposable artifact")
            if archive_format == "shared":
                archive_guided_run(results, tx.output_dir, snapshot_id)
                assert not (results / "compiled" / "data_manifest.json").exists()
            else:
                (results / "compiled" / "._legacy-sidecar.json").write_bytes(b"legacy AppleDouble sidecar")
                (results / "run_archive.json").write_text(json.dumps({
                    "run_id": run_id,
                    "snapshot_id": snapshot_id,
                    "files": {p.relative_to(results).as_posix(): sha256(p.read_bytes()).hexdigest()
                              for p in results.rglob("*") if p.is_file()},
                }), encoding="utf-8")
        tx.commit()

    original_package_sha256 = None
    if not archived and group_evidence == "verified":
        original = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert original.status_code == 200, original.text
        assert original.json()["verified"] is True
        assert original.json()["snapshot_id"] == snapshot_id
        original_package_sha256 = sha256(Path(original.json()["package_path"]).read_bytes()).hexdigest()

    flow = store.get_flow(project_id)
    flow["description"] = "Newer Flow"
    _put_flow(client, f"{prefix}/flow", json={"flow": flow})
    newer_snapshot = client.post(f"{prefix}/snapshots").json()["snapshot_id"]
    current_group = store.get_output_dir(project_id) / group
    current_group.parent.mkdir(parents=True, exist_ok=True)
    current_group.write_bytes(b"channel,estimate\n1,999\n")

    def no_package_rebuild(*args, **kwargs):
        pytest.fail("An equivalent published package should be reused without rebuilding its ZIP.")

    with monkeypatch.context() as replay, ProjectTransaction(store, project_id, reason="concurrent_edit") as tx:
        if original_package_sha256 is not None:
            replay.setattr(package_exporter, "export_package", no_package_rebuild)
        if archived:
            (tx.output_dir / "attempts" / run_id / "results" / channel).unlink()
        response = client.post(f"{prefix}/export-package", json={"run_id": run_id})
    if group_evidence in {"missing", "wrong_checksum"}:
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "RUN_RESULTS_INCOMPLETE"
        return
    assert response.status_code == 200, response.text
    exported = response.json()
    if original_package_sha256 is not None:
        assert sha256(Path(exported["package_path"]).read_bytes()).hexdigest() == original_package_sha256
    assert exported["verified"] is True and exported["project_id"] == project_id
    assert exported["run_evidence"] == {
        "include_history": False, "result_table_count": 2,
        "result_tables_sha256": {channel: sha256(table).hexdigest(), group: sha256(table).hexdigest()},
        "method_evidence": {"confirmation_id": None, "execution_plan_sha256": None,
                            "recordings": [{"record_id": record_id, "short_channel_status": None}]},
    }
    with ProjectTransaction(store, project_id, reason="another_save") as tx:
        if archive_format == "inline":
            compact_inline_run_archives(tx.output_dir)
        tx.commit()
    with zipfile.ZipFile(response.json()["package_path"]) as archive:
        assert archive.read(channel) == archive.read(group) == table
        assert "scratch.bin" not in archive.namelist()
        attempt = json.loads(archive.read("action_attempt.json"))
        assert attempt["snapshot_id"] == snapshot_id
        assert attempt["approval_status"] == "unknown"
        assert attempt["run_evidence_source"] == ("run_archive" if archived else "verified_execution_revision")
        assert attempt["result"]["runs"][0]["artifacts"] == [artifact]
        original_plan = archive.read("plan.json")
        assert json.loads(original_plan).get("description") != "Unrelated root-level plan"
        assert json.loads(archive.read("execution_summary.json"))["attempt_id"] == run_id
    wrong = client.post(f"{prefix}/export-package", json={"run_id": run_id, "snapshot_id": newer_snapshot})
    assert wrong.json()["detail"]["code"] == "RUN_SNAPSHOT_MISMATCH"
    lookup = client.get(f"{prefix}/export-package", params={"run_id": run_id})
    assert lookup.status_code == 200, lookup.text
    assert lookup.json() == exported
    if archive_format == "revision" and group_evidence == "verified":
        from fnirs_flow.application import run_exports
        from fnirs_flow.exporters.package_verifier import verify_package

        package_path = Path(exported["package_path"])
        with zipfile.ZipFile(package_path) as archive:
            original_members = {name: archive.read(name) for name in archive.namelist()}
        for change_snapshot in (False, True):
            members = dict(original_members)
            if change_snapshot:
                selected = json.loads(members["action_attempt.json"])
                selected["snapshot_id"] = selected["result"]["snapshot_id"] = newer_snapshot
                snapshot = json.loads(members["flow_snapshot.json"])
                snapshot["snapshot_id"] = newer_snapshot
                members["action_attempt.json"] = json.dumps(selected).encode()
                members["flow_snapshot.json"] = json.dumps(snapshot).encode()
                members["provenance_log.json"] = json.dumps([{"snapshot_id": newer_snapshot}]).encode()
            else:
                summary = json.loads(members["execution_summary.json"])
                summary["attempt_id"] = "attempt-unrelated"
                members["execution_summary.json"] = json.dumps(summary).encode()
            manifest = json.loads(members["manifest.json"])
            for name, content in members.items():
                if name != "manifest.json":
                    manifest["files"][name]["sha256"] = sha256(content).hexdigest()
            members["manifest.json"] = json.dumps(manifest).encode()
            with zipfile.ZipFile(package_path, "w") as archive:
                for name, content in members.items():
                    archive.writestr(name, content)
            assert verify_package(package_path).valid
            invalid = client.get(f"{prefix}/export-package", params={"run_id": run_id})
            assert invalid.status_code == 409
            assert invalid.json()["detail"]["code"] == "RUN_PACKAGE_INVALID"
        repaired = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert repaired.status_code == 200, repaired.text
        assert repaired.json() == {**exported, "size_bytes": package_path.stat().st_size}

        with monkeypatch.context() as limited_receipt:
            limited_receipt.setattr(run_exports, "_MAX_RECEIPT_DETAIL_BYTES", 1)
            bounded = client.get(f"{prefix}/export-package", params={"run_id": run_id})
            assert bounded.status_code == 200
            assert bounded.json()["run_evidence"] == {
                "include_history": False, "result_table_count": 2, "result_tables_sha256": None,
                "method_evidence": {"confirmation_id": None, "execution_plan_sha256": None, "recordings": None},
            }
        Path(exported["package_path"]).write_bytes(b"unreadable package")
        invalid = client.get(f"{prefix}/export-package", params={"run_id": run_id})
        assert invalid.status_code == 409
        assert invalid.json()["detail"]["code"] == "RUN_PACKAGE_INVALID"
        assert "run_evidence" not in invalid.json()
        repaired = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert repaired.status_code == 200 and repaired.json()["run_evidence"] == exported["run_evidence"]
        assert client.get(f"{prefix}/export-package", params={"run_id": run_id}).json() == repaired.json()
        scoped = Path(repaired.json()["package_path"])
        legacy = scoped.replace(scoped.parent.parent / scoped.name)
        saved = legacy.read_bytes()
        legacy_receipt = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert legacy_receipt.status_code == 200 and Path(legacy_receipt.json()["package_path"]) == legacy
        assert legacy.read_bytes() == saved and not scoped.exists()

    if archive_format == "inline":
        migrated = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert migrated.status_code == 200, migrated.text
        assert migrated.json()["snapshot_id"] == snapshot_id
        with zipfile.ZipFile(migrated.json()["package_path"]) as archive:
            assert archive.read(channel) == archive.read(group) == table
            assert archive.read("plan.json") == original_plan

        if group_evidence == "verified":
            from fnirs_flow.api.jobs import ExecutionJobManager
            from fnirs_flow.application import run_exports
            from fnirs_flow.application.project_use_cases import export_project_package

            archive_url = f"{prefix}/attempts/{run_id}/archive"
            canonical = store._bundles.bundle_path(project_id)
            before = canonical.read_bytes()
            with monkeypatch.context() as unavailable_archive:
                def fail_publish(*_args):
                    raise OSError("archive storage is unavailable")

                unavailable_archive.setattr(run_exports, "publish_run_archive", fail_publish)
                failed = client.post(archive_url)
                assert failed.status_code == 409
                assert failed.json()["detail"]["code"] == "RUN_ARCHIVE_WRITE_FAILED"
                assert canonical.read_bytes() == before

            detached = client.post(archive_url)
            assert detached.status_code == 200, detached.text
            receipt = detached.json()
            external = Path(receipt["archive_path"])
            assert receipt["archive_sha256"] == sha256(external.read_bytes()).hexdigest()
            assert receipt["snapshot_id"] == snapshot_id
            after = canonical.read_bytes()
            assert client.post(archive_url).json() == receipt
            assert canonical.read_bytes() == after
            with zipfile.ZipFile(canonical) as project_bundle:
                attempt_prefix = f"outputs/attempts/{run_id}/"
                assert attempt_prefix + "job.json" in project_bundle.namelist()
                reference = json.loads(project_bundle.read(attempt_prefix + "archive_reference.json"))
                assert reference["sha256"] == receipt["archive_sha256"]
                assert not any(name.startswith(attempt_prefix + "results/") for name in project_bundle.namelist())
                assert not any("/compiled_objects/" in name for name in project_bundle.namelist())

            copied_dir = tmp_path / "transferred"
            copied_dir.mkdir()
            shutil.copyfile(canonical, copied_dir / canonical.name)
            copied = ProjectStore(copied_dir)
            jobs = ExecutionJobManager(copied, recover=False)
            try:
                status = jobs.get(project_id, run_id)
                assert status and status.result and status.result.run_archive_sha256 == receipt["archive_sha256"]
                [archived_artifact] = status.result.runs[0].artifacts
                assert not archived_artifact.exists and not archived_artifact.resolved_path
            finally:
                jobs.shutdown()
            with pytest.raises(run_exports.RunExportError) as missing:
                export_project_package(copied, project_id, run_id=run_id)
            assert missing.value.code == "RUN_ARCHIVE_UNAVAILABLE"
            archive_copy = copied.get_run_archive_dir() / external.name
            archive_copy.parent.mkdir()
            archive_copy.write_bytes(b"invalid archive")
            with pytest.raises(run_exports.RunExportError) as invalid:
                export_project_package(copied, project_id, run_id=run_id)
            assert invalid.value.code == "RUN_ARCHIVE_INVALID"
            shutil.copyfile(external, archive_copy)
            with ThreadPoolExecutor(max_workers=3) as pool:
                history_future = pool.submit(export_project_package, copied, project_id, run_id=run_id,
                                             include_history=True)
                run_future = pool.submit(export_project_package, copied, project_id, run_id=run_id)
                repeat_future = pool.submit(export_project_package, copied, project_id, run_id=run_id)
                history = history_future.result(timeout=10)
                run_only = run_future.result(timeout=10)
                repeated = repeat_future.result(timeout=10)
            assert history and history.verified and run_only and run_only.verified
            assert repeated == run_only
            assert history.package_path != run_only.package_path
            assert history.run_evidence and history.run_evidence.include_history is True
            assert run_only.run_evidence and run_only.run_evidence.include_history is False
            assert history.run_evidence.result_tables_sha256 == run_only.run_evidence.result_tables_sha256
            with zipfile.ZipFile(history.package_path) as archive:
                assert archive.read(channel) == archive.read(group) == table
                assert archive.read("plan.json") == original_plan
                assert "history/snapshots.jsonl" in archive.namelist()
            archive_copy.unlink()
            saved = run_exports.read_formal_run_package(copied, project_id, run_id)
            assert saved and saved == run_only
            history_read = run_exports.read_formal_run_package(copied, project_id, run_id, include_history=True)
            assert history_read and history_read == history

            run_file = Path(run_only.package_path)
            history_file = Path(history.package_path)
            legacy_path = copied.get_run_package_dir(project_id) / run_file.name
            run_file.replace(legacy_path)
            legacy_run = run_exports.read_formal_run_package(copied, project_id, run_id)
            assert legacy_run and Path(legacy_run.package_path) == legacy_path
            history_file.replace(legacy_path)
            with pytest.raises(run_exports.RunExportError) as wrong_scope:
                run_exports.read_formal_run_package(copied, project_id, run_id)
            assert wrong_scope.value.code == "RUN_EXPORT_NOT_FOUND"
            legacy_history = run_exports.read_formal_run_package(copied, project_id, run_id, include_history=True)
            assert legacy_history and Path(legacy_history.package_path) == legacy_path

    if archive_format == "shared" and group_evidence == "verified":
        with ProjectTransaction(store, project_id, reason="corrupt_compiled_object") as tx:
            object_store = tx.output_dir / "attempts" / "compiled_objects"
            member = next(path for path in object_store.rglob("*.json") if is_visible_data_file(path))
            member.write_text('{"tampered":true}', encoding="utf-8")
            tx.commit()
        tampered = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert tampered.status_code == 422
        assert tampered.json()["detail"]["code"] == "RUN_EVIDENCE_INCOMPLETE"


def test_archives_reuse_identical_compiled_inputs_without_merging_different_plans(tmp_path):
    from fnirs_flow.application.run_exports import archive_guided_run

    outputs = tmp_path / "outputs"
    manifest = b'{"dataset_id":"shared"}'
    for plan in ("first", "second"):
        results = outputs / "attempts" / plan / "results"
        compiled = results / "compiled"
        compiled.mkdir(parents=True)
        (compiled / "data_manifest.json").write_bytes(manifest)
        (compiled / "plan.json").write_text(json.dumps({"plan_id": plan}), encoding="utf-8")
        if plan == "first":
            (results / "run_archive.json").write_text(json.dumps({
                "run_id": plan,
                "snapshot_id": "snapshot-first",
                "files": {f"compiled/{path.name}": sha256(path.read_bytes()).hexdigest()
                          for path in compiled.iterdir()},
            }), encoding="utf-8")
        else:
            archive_guided_run(results, outputs, snapshot_id="snapshot-second")

    objects = [path for path in (outputs / "attempts" / "compiled_objects").rglob("*.json")
               if is_visible_data_file(path)]
    assert len(objects) == 3
    assert sum(path.read_bytes() == manifest for path in objects) == 1
    first = outputs / "attempts" / "first" / "results"
    assert not (first / "compiled" / "data_manifest.json").exists()
    seal = json.loads((first / "run_archive.json").read_text(encoding="utf-8"))
    assert seal["snapshot_id"] == "snapshot-first"
    assert seal["files"]["compiled/data_manifest.json"] == sha256(manifest).hexdigest()


def test_export_rejects_snapshot_or_attempt_that_does_not_match_compiled_flow(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)
    old_snapshot = client.post(f"/api/projects/{pid}/snapshots").json()

    demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
    updated_flow = json.loads(demo_path.read_text(encoding="utf-8"))
    updated_flow["description"] = "Updated flow for export consistency test"
    _put_flow(client, f"/api/projects/{pid}/flow", json={"flow": updated_flow})
    client.post(f"/api/projects/{pid}/compile")
    current_snapshot = client.post(f"/api/projects/{pid}/snapshots").json()

    import fnirs_flow.api.app as api_module

    attempt_id = "attempt-for-old-snapshot"
    attempt_dir = api_module.get_store().get_output_dir(pid) / "attempts" / attempt_id
    attempt_dir.mkdir(parents=True)
    (attempt_dir / "job.json").write_text(
        json.dumps(
            {
                "project_id": pid,
                "attempt_id": attempt_id,
                "snapshot_id": old_snapshot["snapshot_id"],
                "status": "completed",
            }
        ),
        encoding="utf-8",
    )

    stale_snapshot = client.post(
        f"/api/projects/{pid}/export-package",
        json={"snapshot_id": old_snapshot["snapshot_id"]},
    )
    mismatched_attempt = client.post(
        f"/api/projects/{pid}/export-package",
        json={
            "snapshot_id": current_snapshot["snapshot_id"],
            "attempt_id": attempt_id,
        },
    )

    assert stale_snapshot.status_code == 422
    assert mismatched_attempt.status_code == 422
    assert "does not match the compiled Flow" in stale_snapshot.json()["detail"]["message"]
    assert "references snapshot" in mismatched_attempt.json()["detail"]["message"]


def test_export_removes_macos_appledouble_sidecar(tmp_path, monkeypatch):
    import shutil

    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)
    real_copy2 = shutil.copy2

    def copy2_with_sidecar(src, dst, *args, **kwargs):
        result = real_copy2(src, dst, *args, **kwargs)
        Path(dst).with_name(f"._{Path(dst).name}").write_bytes(b"appledouble")
        Path(dst).parent.with_name(f"._{Path(dst).parent.name}").write_bytes(b"appledouble")
        outputs_dir = Path(dst).parent.parent
        outputs_dir.with_name(f"._{outputs_dir.name}").write_bytes(b"appledouble")
        (outputs_dir.parent / "._project.json").write_bytes(b"appledouble")
        return result

    monkeypatch.setattr(shutil, "copy2", copy2_with_sidecar)

    resp = client.post(f"/api/projects/{pid}/export-package")

    assert resp.status_code == 200
    package_path = Path(resp.json()["package_path"])
    workspace = package_path.parent.parent.parent
    assert package_path.exists()
    assert not package_path.with_name(f"._{package_path.name}").exists()
    assert not package_path.parent.with_name(f"._{package_path.parent.name}").exists()
    assert not list(workspace.rglob("._*"))


@pytest.mark.parametrize(
    ("profile", "expected", "unexpected"),
    [
        ("submission_package", "risk_register.json", "execution_dag.json"),
        ("reviewer_package", "execution_dag.json", None),
        ("reproducibility_package", "reproducibility_manifest.json", None),
    ],
)
def test_export_profile_controls_archive_contents(tmp_path, profile, expected, unexpected):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)
    response = client.post(
        f"/api/projects/{pid}/export-package",
        json={"profile": profile},
    )

    assert response.status_code == 200
    assert response.json()["profile"] == profile
    with zipfile.ZipFile(response.json()["package_path"]) as archive:
        names = archive.namelist()
        assert expected in names
        if unexpected:
            assert unexpected not in names
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["profile"] == profile


def test_package_profiles_endpoint_is_authoritative():
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/api/package-profiles")
    assert response.status_code == 200
    assert {item["profile_id"] for item in response.json()} == {
        "reproducibility_package",
        "submission_package",
        "reviewer_package",
    }


def test_export_package_no_compile():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    proj = client.post("/api/projects", json={"name": "No Compile"}).json()
    pid = proj["id"]

    resp = client.post(f"/api/projects/{pid}/export-package")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "PLAN_NOT_COMPILED"


def test_export_package_not_found():
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.post("/api/projects/nonexistent/export-package")
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "PROJECT_NOT_FOUND"


def test_imported_project_is_read_only_and_fork_owns_package(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    source_id = _create_and_compile_flow(client, tmp_path)
    package_response = client.post(f"/api/projects/{source_id}/export-package")
    package_path = package_response.json()["package_path"]

    target = client.post("/api/projects", json={"name": "Imported"}).json()
    target_id = target["id"]
    imported = client.post(
        f"/api/projects/{target_id}/import-package",
        params={"package_path": package_path},
    )
    assert imported.status_code == 200
    assert client.get(f"/api/projects/{target_id}/flow").json()["flow_id"]
    import fnirs_flow.api.app as api_module

    original_store = api_module.get_store()
    workspace = original_store._bundles.workspace_path(target_id)
    remove_macos_metadata_paths(workspace)
    shutil.rmtree(workspace)
    assert client.get(f"/api/projects/{target_id}/import-status").json()["read_only"]
    assert (
        _put_flow(client,
            f"/api/projects/{target_id}/flow",
            json={"flow": {"flow_id": "forbidden"}},
        ).status_code
        == 409
    )
    assert client.post(f"/api/projects/{target_id}/compile").status_code == 409

    forked = client.post(
        f"/api/projects/{target_id}/fork",
        params={"fork_name": "Editable Copy"},
    )
    assert forked.status_code == 200
    fork_id = forked.json()["fork_project_id"]
    fork_flow = client.get(f"/api/projects/{fork_id}/flow").json()
    assert fork_flow["flow_id"]
    fork_output = api_module.get_store().get_output_dir(fork_id)
    assert (fork_output / "compiled" / "plan.json").exists()
    fork_status = client.get(f"/api/projects/{fork_id}/import-status").json()
    assert not fork_status["read_only"]


def test_incomplete_import_cannot_mix_with_existing_compilation(tmp_path):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    client = TestClient(app)
    project_id = _create_and_compile_flow(client, tmp_path)
    url = f"/api/projects/{project_id}"
    store = api_module.get_store()
    bundle = store.get_package_path(project_id)
    original = bundle.read_bytes()
    compiled = client.get(f"{url}/compile").json()
    package = tmp_path / "missing-dag.fnirsflow.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("plan.json", json.dumps({"flow_id": "incomplete"}))

    refused = client.post(f"{url}/import-package", params={"package_path": str(package)})

    assert refused.status_code == 400
    assert bundle.read_bytes() == original
    assert client.get(f"{url}/compile").json() == compiled
    assert not client.get(f"{url}/import-status").json()["imported"]


def test_relink_imported_data_updates_manifest(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    source_id = _create_and_compile_flow(client, tmp_path)
    import fnirs_flow.api.app as api_module

    compiled = api_module.get_store().get_output_dir(source_id) / "compiled"
    (compiled / "data_manifest.json").write_text(
        json.dumps(
            {
                "local_root": "/source/machine",
                "subject_session_runs": [
                    {"relative_path": "sub-01/run.snirf", "path": "/source/machine/sub-01/run.snirf"}
                ],
            }
        ),
        encoding="utf-8",
    )
    package_response = client.post(f"/api/projects/{source_id}/export-package")
    assert package_response.status_code == 200, package_response.text
    package_path = package_response.json()["package_path"]
    target_id = client.post("/api/projects", json={"name": "Relink"}).json()["id"]
    assert (
        client.post(
            f"/api/projects/{target_id}/import-package",
            params={"package_path": package_path},
        ).status_code
        == 200
    )

    data_root = tmp_path / "local-data"
    data_root.mkdir()
    response = client.post(
        f"/api/projects/{target_id}/relink-data",
        params={"data_root": str(data_root)},
    )
    assert response.status_code == 200
    manifest = json.loads(
        (api_module.get_store().get_output_dir(target_id) / "compiled" / "data_manifest.json").read_text()
    )
    assert manifest["local_root"] == ""
    assert manifest["subject_session_runs"][0]["path"] == "external-data://dataset/sub-01/run.snirf"
    assert manifest["subject_session_runs"][0]["uri"] == "external-data://dataset/sub-01/run.snirf"
    assert response.json()["data_uri"] == "external-data://dataset/"
    import_status = client.get(f"/api/projects/{target_id}/import-status")
    assert import_status.status_code == 200
    assert import_status.json()["data_root"] == str(data_root.resolve())


def test_results_endpoint_reads_imported_group_results(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Results"}).json()
    import fnirs_flow.api.app as api_module

    outdir = api_module.get_store().get_output_dir(project["id"])
    group_dir = outdir / "compiled" / "derivatives" / "group"
    group_dir.mkdir(parents=True)
    (group_dir / "group_summary.json").write_text(
        json.dumps({"summaries": [{"roi": "motor", "mean_beta": 1.25}]}),
        encoding="utf-8",
    )
    (group_dir / "contrast_effects.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><text>contrast</text></svg>',
        encoding="utf-8",
    )

    response = client.get(f"/api/projects/{project['id']}/results/group")

    assert response.status_code == 200
    assert response.json()["file_count"] == 1
    assert response.json()["files"][0]["data"]["summaries"][0]["roi"] == "motor"
    assert response.json()["figures"][0]["path"] == "derivatives/group/contrast_effects.svg"
    assert "contrast" in response.json()["figures"][0]["svg"]


def test_results_endpoint_sanitizes_svg_figures(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Sanitize Results"}).json()
    import fnirs_flow.api.app as api_module

    outdir = api_module.get_store().get_output_dir(project["id"])
    group_dir = outdir / "compiled" / "derivatives" / "group"
    group_dir.mkdir(parents=True)
    (group_dir / "contrast_effects.svg").write_text(
        (
            '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
            '<script>alert(1)</script><a href="javascript:alert(2)"><text>bad</text></a>'
            '<text onclick="alert(3)">contrast</text></svg>'
        ),
        encoding="utf-8",
    )

    response = client.get(f"/api/projects/{project['id']}/results/group")

    assert response.status_code == 200
    svg = response.json()["figures"][0]["svg"]
    assert "contrast" in svg
    assert "script" not in svg.lower()
    assert "javascript:" not in svg.lower()
    assert "onload" not in svg.lower()
    assert "onclick" not in svg.lower()


def test_results_endpoint_bounds_csv_preview(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Bounded Results"}).json()
    import fnirs_flow.api.app as api_module

    table_dir = (
        api_module.get_store().get_output_dir(project["id"])
        / "derivatives"
        / "processed_hb_first_level"
    )
    table_dir.mkdir(parents=True)
    rows = ["metric,value", *(f"m{index},{index}" for index in range(12))]
    (table_dir / "residual_qc.csv").write_text("\n".join(rows), encoding="utf-8")

    response = client.get(
        f"/api/projects/{project['id']}/results/qc",
        params={"row_limit": 5},
    )

    assert response.status_code == 200
    result_file = response.json()["files"][0]
    assert len(result_file["data"]) == 5
    assert result_file["returned_rows"] == 5
    assert result_file["rows_truncated"] is True


# ============================================================================
# rerun_package tests
# ============================================================================


class TestRerunPackage:
    def test_relink_package_rewrites_run_and_event_paths(self, tmp_path):
        from fnirs_flow.exporters.package_importer import relink_package_data

        old_root = tmp_path / "old"
        new_root = tmp_path / "new"
        relative = Path("sub-01/nirs/sub-01_task-test_run-01_nirs.snirf")
        run_path = new_root / relative
        run_path.parent.mkdir(parents=True)
        run_path.write_text("snirf", encoding="utf-8")
        events_path = run_path.with_name("sub-01_task-test_run-01_events.tsv")
        events_path.write_text("onset\n", encoding="utf-8")
        (tmp_path / "data_manifest.json").write_text(
            json.dumps(
                {
                    "local_root": str(old_root),
                    "subject_session_runs": [
                        {
                            "relative_path": relative.as_posix(),
                            "path": str(old_root / relative),
                            "events_path": str(old_root / events_path.relative_to(new_root)),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        result = relink_package_data(tmp_path, new_root)
        manifest = json.loads((tmp_path / "data_manifest.json").read_text())
        bindings = json.loads((tmp_path / "uri_bindings.json").read_text())

        assert result["missing_paths"] == []
        assert bindings["bindings"]["dataset"] == str(new_root.resolve())
        assert manifest["subject_session_runs"][0]["path"] == (
            "external-data://dataset/sub-01/nirs/sub-01_task-test_run-01_nirs.snirf"
        )
        assert manifest["subject_session_runs"][0]["events_path"] == (
            "external-data://dataset/sub-01/nirs/sub-01_task-test_run-01_events.tsv"
        )

    def test_rerun_missing_plan(self, tmp_path):
        from fnirs_flow.exporters.package_importer import rerun_package

        with pytest.raises(FileNotFoundError, match="plan.json not found"):
            rerun_package(tmp_path)

    def test_rerun_missing_manifest(self, tmp_path):
        from fnirs_flow.exporters.package_importer import rerun_package

        (tmp_path / "plan.json").write_text("{}", encoding="utf-8")
        with pytest.raises(FileNotFoundError, match="data_manifest.json not found"):
            rerun_package(tmp_path)

    def test_rerun_invalid_local_root(self, tmp_path):
        from fnirs_flow.exporters.package_importer import rerun_package

        (tmp_path / "plan.json").write_text("{}", encoding="utf-8")
        (tmp_path / "data_manifest.json").write_text(
            json.dumps({"local_root": "/nonexistent/path"}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="no valid local_root or external-data binding"):
            rerun_package(tmp_path)

    def test_rerun_uses_external_data_binding_when_local_root_is_empty(self, tmp_path, monkeypatch):
        from fnirs_flow.api.uri import URIBindingStore
        from fnirs_flow.exporters.package_importer import rerun_package

        data_root = tmp_path / "data"
        data_root.mkdir()
        (tmp_path / "plan.json").write_text("{}", encoding="utf-8")
        (tmp_path / "data_manifest.json").write_text(
            json.dumps({"dataset_id": "dataset", "local_root": ""}),
            encoding="utf-8",
        )
        URIBindingStore(tmp_path).bind("dataset", data_root)

        class FakeResult:
            attempt_id = "attempt-1"
            total_runs = 1
            successful_runs = 1
            failed_runs = 0
            skipped_runs = 0
            reports = {}
            failure_ids = []

        class FakeExecutionService:
            def execute(self, request):
                assert request.data_root == str(data_root.resolve())
                return FakeResult()

        monkeypatch.setattr("fnirs_flow.execution.service.ExecutionService", FakeExecutionService)

        result = rerun_package(tmp_path)

        assert result["successful_runs"] == 1

    def test_rerun_quarantined_atoms(self, tmp_path):
        from fnirs_flow.exporters.package_importer import rerun_package

        (tmp_path / "plan.json").write_text("{}", encoding="utf-8")
        (tmp_path / "data_manifest.json").write_text(
            json.dumps({"local_root": str(tmp_path)}),
            encoding="utf-8",
        )
        (tmp_path / "import_metadata.json").write_text(
            json.dumps({"quarantined_atoms": ["custom_op"]}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="quarantined atoms"):
            rerun_package(tmp_path)

    def test_trust_atom_updates_quarantine_ledger(self, tmp_path):
        from fnirs_flow.exporters.package_importer import trust_atom

        (tmp_path / "plan.json").write_text(
            json.dumps({"preprocessing_atoms": [{"atom_id": "custom-1", "operation": "custom-operation"}]}),
            encoding="utf-8",
        )
        (tmp_path / "import_metadata.json").write_text(
            json.dumps({"read_only": True, "quarantined_atoms": ["custom-1"]}),
            encoding="utf-8",
        )
        (tmp_path / "execution_dag.json").write_text(
            json.dumps({"atoms": [{"atom_id": "custom-1", "security_status": "quarantined"}]}),
            encoding="utf-8",
        )
        (tmp_path / "method_atom_manifest.json").write_text(
            json.dumps({"atoms": [{"atom_id": "custom-1", "security_status": "quarantined"}]}),
            encoding="utf-8",
        )
        (tmp_path / "flow.json").write_text(
            json.dumps({"flow_atoms": [{"id": "custom-1", "security_status": "quarantined"}]}),
            encoding="utf-8",
        )

        result = trust_atom(tmp_path, "custom-1")
        metadata = json.loads((tmp_path / "import_metadata.json").read_text())

        assert result["status"] == "trusted"
        assert metadata["quarantined_atoms"] == []
        assert metadata["trust_decisions"][-1]["atom_id"] == "custom-1"
        dag = json.loads((tmp_path / "execution_dag.json").read_text())
        atom_manifest = json.loads((tmp_path / "method_atom_manifest.json").read_text())
        flow = json.loads((tmp_path / "flow.json").read_text())
        assert dag["atoms"][0]["security_status"] == "trusted"
        assert atom_manifest["atoms"][0]["security_status"] == "trusted"
        assert flow["flow_atoms"][0]["security_status"] == "trusted"
