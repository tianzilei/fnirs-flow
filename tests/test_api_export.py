"""Tests for the export-package API endpoint."""

from __future__ import annotations

import json
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from fnirs_flow.api.app import app
from fnirs_flow.api.projects import ProjectStore
from fnirs_flow.infrastructure.filesystem import is_visible_data_file, remove_macos_metadata_paths

_ARCHIVIST = "\u5f52\u6863\u5458"
_ARCHIVE_SIGNATURE = {"archived_by": f"  {_ARCHIVIST}  "}


def _put_flow(client, url, **kwargs):
    """Ordinary test saves carry the version read by that editor."""
    current = client.get(url)
    headers = {"If-Match": current.headers["etag"]} if "etag" in current.headers else {}
    return client.put(url, headers=headers, **kwargs)


@pytest.fixture(autouse=True)
def setup_store(tmp_path, monkeypatch):
    """Use a temporary store for each test."""
    import fnirs_flow.api.app as api_module
    from fnirs_flow.settings import settings

    store = ProjectStore(tmp_path)
    monkeypatch.setitem(app.state._state, "settings", replace(
        settings, allowed_path_roots=(tmp_path.resolve(),), guided_operator_name="", guided_operator_token="",
    ))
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


def test_review_project_files_before_zip_and_reject_changed_contents(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.exporters import package_exporter

    client = TestClient(app)
    project = _create_and_compile_flow(client, tmp_path)
    store = api_module.get_store()
    url = f"/api/projects/{project}/export-package"
    revision = store.get(project).revision
    report = store.get_output_dir(project) / "compiled" / "review.md"
    report.write_text("original", encoding="utf-8")
    with patch.object(package_exporter, "export_package", side_effect=AssertionError("premature ZIP")):
        preview = client.post(f"{url}/preview", json={}).json()
        assert preview["archive_action"] == "none"
        required = {"review.md", "manifest.json", "RELINK_INSTRUCTIONS.json", "flow_snapshot.json"}
        assert required <= set(preview["contents"])
        assert client.post(f"{url}/preview", json={}).json() == preview
        assert client.post(f"{url}/confirm", json={}).status_code == 422
        report.write_text("modified", encoding="utf-8")
        stale = client.post(f"{url}/confirm", json={"review_id": preview["review_id"]})
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "EXPORT_REVIEW_CHANGED"
    assert not store.get_run_package_dir(project).exists()
    assert store.get(project).revision == revision
    refreshed = client.post(f"{url}/preview", json={}).json()
    assert refreshed["review_id"] != preview["review_id"]
    assert refreshed["contents"] == preview["contents"]
    confirmed = client.post(f"{url}/confirm", json={"review_id": refreshed["review_id"]})
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert result["archive"] is None and result["archive_error"] is None
    assert result["contents"] == refreshed["contents"]
    path = Path(result["package_path"])
    original = path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == refreshed["contents"]
        assert archive.read("review.md") == b"modified"
    write = package_exporter.export_package

    def change_during_write(*args, **kwargs):
        report.write_text("changed during export", encoding="utf-8")
        return write(*args, **kwargs)

    monkeypatch.setattr(package_exporter, "export_package", change_during_write)
    assert client.post(f"{url}/confirm", json={"review_id": refreshed["review_id"]}).status_code == 409
    assert path.read_bytes() == original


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
        methods = client.get(f"/api/projects/{pid}/results/methods").json()["files"][0]
        assert methods["data"].startswith("Planned fNIRS analysis")
        assert zf.read("methods.txt").decode() == methods["data"]
        assert "RELINK_INSTRUCTIONS.json" in names
        assert "manifest.json" in names


def test_export_distinguishes_local_template_and_accepted_advice(tmp_path):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    client = TestClient(app)
    project = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project}"
    store = api_module.get_store()
    flow = client.get(f"{prefix}/flow").json()
    flow.setdefault("metadata", {})["ai_generation"] = {
        "model": "template_based", "generated_by": "template_based", "generation_source": "template",
    }
    atom = next(atom for atom in flow["flow_atoms"] if atom.get("operation") == "filtering")
    provenance = {
        "model": "fixture-provider-model", "provider_id": "fixture", "prompt_id": "atom-parameter-advice-v1",
        "prompt_sha256": "a" * 64, "input_sha256": "b" * 64, "suggested_at": "2026-12-11T00:00:00Z",
    }
    cutoff = atom["config"]["h_freq"]
    record = {
        "provenance": provenance, "applied": {"h_freq": cutoff}, "suggested": {"h_freq": cutoff},
        "accepted_by": "Fixture reviewer", "accepted_at": "2026-12-11T00:01:00Z",
    }
    atom.setdefault("metadata", {})["ai_parameter_sources"] = {
        "h_freq": record, "l_freq": {**record, "applied": {"l_freq": 0.123}},
    }
    assert _put_flow(client, f"{prefix}/flow", json={"flow": flow}).status_code == 200
    compiled = client.post(f"{prefix}/compile")
    assert compiled.status_code == 200, compiled.text
    mapping = {"id_column": "participant_id", "group_column": "cohort", "label_column": None}
    table_record = {
        **record, "provenance": {**provenance, "prompt_id": "participant-column-mapping-v1"},
        "applied": mapping, "suggested": mapping,
    }
    with store.write_transaction(project, "participant_metadata_imported") as transaction:
        manifest = transaction.output_dir / "compiled" / "participant_table_manifest.json"
        manifest.write_text(json.dumps({"ai_assistance": table_record}), encoding="utf-8")
        transaction.commit()
    exported = client.post(f"{prefix}/export-package")
    assert exported.status_code == 200, exported.text
    with zipfile.ZipFile(exported.json()["package_path"]) as package:
        relink = json.loads(package.read("RELINK_INSTRUCTIONS.json"))
    assert relink["ai_generated_flow"] is False
    assert relink["ai_assisted_parameters"] is True
    assert [record["parameter"] for record in relink["ai_parameter_sources"]] == ["h_freq"]
    assert relink["ai_participant_mapping"]["applied"] == mapping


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


def test_ordinary_results_survive_reruns_and_revision_pruning(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.jobs import ExecutionJobManager
    from fnirs_flow.application import execution_use_cases
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    project = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project}"
    store = api_module.get_store()
    store._bundles.retained_versions = 0
    monkeypatch.setattr(execution_use_cases, "validate_project_execution", lambda *_: True)
    estimates = iter([1.25, -3.5])

    def execute(_service, request):
        value = next(estimates)
        output = Path(request.outdir)
        assert output == store.get_output_dir(project) / "attempts" / request.attempt_id / "results"
        assert (output / "compiled/flow.json").is_file()
        assert not (output / "derivatives").exists()
        paths = ["derivatives/channel/same.json", "derivatives/roi/same.json",
                 "derivatives/group/same.json", "sub-01/sub-01_desc-qc_summary.json"]
        for name in paths:
            path = output / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"estimate": value}), encoding="utf-8")
        artifact = {"type": "json", "relative_path": paths[0]}
        recording = SimpleNamespace(run_id="sub-01", status="completed", atom_results=[], artifacts=[artifact],
                                    started_at="", completed_at="")
        return SimpleNamespace(attempt_id=request.attempt_id, total_runs=1, successful_runs=1, failed_runs=0,
                               skipped_runs=0, failure_ids=[], run_results=[recording])

    monkeypatch.setattr(ExecutionService, "execute", execute)
    manager = ExecutionJobManager(store, recover=False)
    try:
        ids = []
        for _ in range(2):
            job = manager.create(project)
            manager._futures[project, job.attempt_id].result(timeout=10)
            ids.append(job.attempt_id)
    finally:
        manager.shutdown()
    assert len(store.get_version_history(project)) == 1
    restored = ProjectStore(tmp_path)
    monkeypatch.setattr(api_module, "_store", restored)
    revision = restored.read_current_revision(project)
    for run_id, value in zip(ids, [1.25, -3.5], strict=True):
        job = client.get(f"{prefix}/attempts/{run_id}").json()
        assert job["status"] == "completed", job
        artifact = job["result"]["runs"][0]["artifacts"][0]
        assert artifact["uri"] == f"project://outputs/attempts/{run_id}/results/derivatives/channel/same.json"
        assert json.loads(Path(artifact["resolved_path"]).read_bytes()) == {"estimate": value}
        for kind in ("qc", "channel", "roi", "group"):
            response = client.get(f"{prefix}/results/{kind}", params={"run_id": run_id})
            assert response.status_code == 200, response.text
            assert [file["data"] for file in response.json()["files"]] == [{"estimate": value}]
        assert client.get(f"{prefix}/guided-task/attempts/{run_id}").status_code == 404
    assert restored.read_current_revision(project) == revision
    assert client.get(f"{prefix}/results/channel?run_id=missing").status_code == 404
    with ProjectTransaction(restored, project, reason="corrupt_old_result") as tx:
        (tx.output_dir / "attempts" / ids[0] / "results/derivatives/channel/same.json").write_text("{}")
        tx.commit()
    # A failed integrity check must not return the valid but unrelated latest table.
    rejected = client.get(f"{prefix}/results/channel", params={"run_id": ids[0]})
    assert rejected.status_code == 409
    assert rejected.json()["detail"]["code"] == "RUN_EVIDENCE_INCOMPLETE"
    assert client.get(f"{prefix}/results/channel", params={"run_id": ids[1]}).status_code == 200


def test_ordinary_processed_hb_partial_results_are_bound_to_their_attempt(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.jobs import ExecutionJobManager
    from fnirs_flow.application import execution_use_cases
    from fnirs_flow.execution import processed_hb_pipeline
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    project = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project}"
    store = api_module.get_store()
    monkeypatch.setattr(execution_use_cases, "validate_project_execution", lambda *_: True)
    with ProjectTransaction(store, project, reason="bind_processed_data") as tx:
        (tx.output_dir / "compiled/data_manifest.json").write_text(json.dumps({"data_branch": "vendor_processed_hb"}))
        tx.commit()

    def run_processed(compiled, output, *, data_root, cancel_check):
        assert compiled == output / "compiled"
        assert output.parent.parent.name == "attempts"
        folder = output / "derivatives/processed_hb_first_level"
        folder.mkdir(parents=True)
        (folder / "run_manifest.csv").write_text("fnirs_record_id,analysis_included\nr1,true\nr2,true\n")
        (folder / "exclusion_manifest.csv").write_text("fnirs_record_id,status\nr2,fail\n")
        table = folder / "first_level_glm_estimates.csv"
        table.write_text("fnirs_record_id,estimate\nr1,4.5\n")
        return {"successful_record_pairs": 1, "successful_runs": 1, "failed_runs": 1, "failure_ids": ["r2"],
                "record_statuses": {"r1": "completed", "r2": "failed"}, "exclusions": 1,
                "artifacts": {"estimates": str(table)}}

    monkeypatch.setattr(processed_hb_pipeline, "run_processed_hb", run_processed)
    manager = ExecutionJobManager(store, recover=False)
    try:
        job = manager.create(project)
        manager._futures[project, job.attempt_id].result(timeout=10)
    finally:
        manager.shutdown()
    saved = client.get(f"{prefix}/attempts/{job.attempt_id}").json()
    assert saved["result"]["failure_ids"] == ["r2"]
    assert saved["snapshot_id"] == saved["result"]["snapshot_id"] != ""
    channel = client.get(f"{prefix}/results/channel", params={"run_id": job.attempt_id})
    assert channel.json()["files"][0]["data"] == [{"fnirs_record_id": "r1", "estimate": "4.5"}]
    assert client.post(f"{prefix}/export-package", json={"run_id": job.attempt_id}).status_code == 422


def _save_export_run(client, store, project_id, group_evidence="verified", archive_format="shared",
                     *, legacy_scientific=False):
    from fnirs_flow.application.execution_receipts import compact_run_receipt
    from fnirs_flow.application.run_exports import archive_guided_run
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    prefix = f"/api/projects/{project_id}"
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
    methods = "derivatives/reports/methods.txt"
    text = b"Observed methods from the original execution.\n"
    artifacts.append({"uri": f"project://outputs/{methods}", "sha256": sha256(text).hexdigest()})
    if group_evidence in {"verified", "wrong_checksum"}:
        recorded_group = table if group_evidence == "verified" else b"channel,estimate\n1,10\n"
        artifacts.append({"uri": f"project://outputs/{group}", "sha256": sha256(recorded_group).hexdigest()})
    with ProjectTransaction(store, project_id, reason=f"execute_{run_id}") as tx:
        if legacy_scientific:
            content = b'{"atom_id":"model","result":42}'
            digest = sha256(content).hexdigest()
            old = f"derivatives/scientific/{record_id}/f99f5ba2a976bce2-{digest}_result.json"
            path = tx.output_dir / old
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            artifacts.append({"uri": f"project://outputs/{old}", "sha256": digest})
            scientific = {"type": "ScientificResult", "artifact_id": digest, "checksum": digest, "relative_path": old,
                          "uri": f"project://outputs/{old}"}
            recording["artifacts"].append(scientific)
            recording["atom_results"][0]["artifacts"].append(scientific)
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
        (tx.output_dir / methods).parent.mkdir(parents=True, exist_ok=True)
        (tx.output_dir / methods).write_bytes(text)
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

    return snapshot_id, run_id, record_id, channel, group, table, artifact


@pytest.mark.parametrize("storage", ["shared", "inline", "revision"])
def test_review_confirm_archive_and_reopen_without_source_data(tmp_path, storage):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application import run_exports

    client = TestClient(app)
    store = api_module.get_store()
    project = _create_and_compile_flow(client, tmp_path)
    snapshot, run, record, channel, group, table, _ = _save_export_run(
        client, store, project, archive_format=storage, legacy_scientific=True,
    )
    base = f"/api/projects/{project}/export-package"
    initial_revision = store.get(project).revision
    request = {"run_id": run}
    preview = client.post(base + "/preview", json=request)
    assert preview.status_code == 200, preview.text
    guided = f"/api/projects/{project}/guided-task/export-package"
    for action, body in (("preview", request), ("confirm", {
        **request, "review_id": preview.json()["review_id"], "archived_by": "test",
    })):
        rejected = client.post(f"{guided}/{action}", json=body)
        assert rejected.status_code == 404
        assert rejected.json()["detail"]["code"] == "GUIDED_FORMAL_RUN_NOT_FOUND"
    assert client.post(guided + "/preview", json={**request, "include_history": True}).status_code == 422
    for invalid in ({}, {"run_id": "../other"}, {**request, "include_history": True}):
        assert client.post(guided + "/confirm", json={
            **invalid, "review_id": preview.json()["review_id"],
        }).status_code == 422
    review = preview.json()
    assert review["archive_action"] == "archive"
    assert {channel, group, "action_attempt.json", "flow_snapshot.json", "manifest.json"} <= set(review["contents"])
    assert not store.get_run_package_dir(project).exists()
    assert not store.get_run_archive_dir().exists()
    assert store.get(project).revision == initial_revision
    payload = {**request, "review_id": review["review_id"]}
    assert client.post(base + "/confirm", json=payload).status_code == 422
    assert client.post(base + "/confirm", json={**payload, "archived_by": "   "}).status_code == 422
    payload["archived_by"] = f"  {_ARCHIVIST}  "
    assert client.post(base + "/confirm", json={**payload, "review_id": "0" * 64}).status_code == 409
    assert not store.get_run_package_dir(project).exists()

    with patch.object(run_exports, "verify_formal_run_package",
                      side_effect=run_exports.RunExportError("RUN_PACKAGE_INVALID", "test failure")):
        assert client.post(base + "/confirm", json=payload).status_code >= 400
    assert store.get(project).revision == initial_revision
    assert not store.get_run_archive_dir().exists()
    with patch.object(run_exports, "publish_run_archive", side_effect=OSError("archive disk unavailable")):
        failed = client.post(base + "/confirm", json=payload)
    assert failed.status_code == 200, failed.text
    partial = failed.json()
    assert partial["archive_error"] and partial["archive"] is None
    assert client.get(partial["download_url"]).status_code == 200
    assert store.get(project).revision == initial_revision
    original = store.get_output_dir(project)
    if storage != "revision":
        original = original / "attempts" / run / "results"
    assert (original / channel).read_bytes() == table

    confirmed = client.post(base + "/confirm", json=payload)
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert result["verified"] and not result["archive_error"]
    assert result["archive"]["archived_by"] == _ARCHIVIST
    assert result["archive"]["run_id"] == run
    assert Path(result["archive"]["archive_path"]).is_file()
    assert not (store.get_output_dir(project) / "attempts" / run / "results").exists()
    assert client.get(f"/api/projects/{project}/results/channel", params=request).json()["file_count"] == 1
    assert client.get(result["download_url"]).status_code == 200
    with zipfile.ZipFile(result["package_path"]) as package:
        assert package.namelist() == review["contents"] == result["contents"]
        assert not any(name.endswith(".snirf") for name in package.namelist())
        assert package.read(channel) == package.read(group) == table
        manifest = json.loads(package.read("manifest.json"))
        (old, short), = manifest["scientific_paths"].items()
        assert short in review["contents"] and old not in review["contents"]
        digest = sha256(package.read(short)).hexdigest()
        assert short == f"derivatives/scientific/{record}/{digest[:16]}_result.json"
        receipt = json.loads(package.read("action_attempt.json"))["result"]["runs"][0]
        assert receipt["artifacts"][-1]["relative_path"] == short
        assert receipt["atom_results"][0]["artifacts"][-1]["checksum"] == digest

    target = client.post("/api/projects", json={"name": "Imported copy"}).json()["id"]
    url = f"/api/projects/{target}"
    imported = client.post(url + "/import-package", params={"package_path": result["package_path"]})
    assert imported.status_code == 200, imported.text
    meta = client.get(url + "/import-status").json()
    assert meta["execution"] == {"run_id": run, "snapshot_id": snapshot, "record_ids": [record]}
    assert meta["has_results"] and not meta["relinked"]
    assert client.get(url + "/flow").json()["flow_id"]
    assert client.get(url + "/attempts").json() == []
    for kind in ("channel", "group"):
        assert client.get(url + "/results/" + kind).json()["files"][0]["data"] == [{"channel": "1", "estimate": "2"}]

    after_archive = store.get(project).revision
    assert client.post(base + "/confirm", json=payload).status_code == 409
    second = client.post(base + "/preview", json=request).json()
    assert second["archive_action"] == "already_archived"
    assert short in second["contents"] and old not in second["contents"]
    repeat = client.post(base + "/confirm", json={**request, "review_id": second["review_id"]})
    assert repeat.status_code == 200 and repeat.json()["archive"] is None
    assert store.get(project).revision == after_archive


@pytest.mark.parametrize("group_evidence", ["legacy", "verified", "missing", "wrong_checksum"])
@pytest.mark.parametrize("archive_format", ["revision", "inline", "shared"])
def test_run_id_uses_original_execution_revision(tmp_path, monkeypatch, group_evidence, archive_format, capsys):
    import shutil

    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.run_exports import compact_inline_run_archives
    from fnirs_flow.exporters import package_exporter
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    project_id = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project_id}"
    store = api_module.get_store()
    archived = archive_format != "revision"
    snapshot_id, run_id, record_id, channel, group, table, artifact = _save_export_run(
        client, store, project_id, group_evidence, archive_format,
    )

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
    assert exported["profile"] == "reproducibility_package"
    for key, alias in (("run_id", "submission_package"), ("attempt_id", "reviewer_package")):
        legacy = client.post(f"{prefix}/export-package", json={key: run_id, "profile": alias})
        assert legacy.status_code == 200, legacy.text
        assert legacy.json() == exported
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
        methods_response = client.get(f"{prefix}/results/methods", params={"run_id": run_id})
        assert methods_response.status_code == 200, methods_response.text
        assert archive.read("derivatives/reports/methods.txt") == methods_response.json()["files"][0]["data"].encode()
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
        from tools.release import verify_harness_trial

        guided = f"{prefix}/guided-task"
        revision = store.get(project_id).revision
        for route in (f"{guided}/attempts/{run_id}", f"{guided}/read/v1/attempts/{run_id}",
                      f"{guided}/export-package", f"{guided}/read/v1/export-package",
                      f"{guided}/export-package/download"):
            denied = client.get(route, params={"run_id": run_id} if "export-package" in route else {})
            assert denied.status_code == 404 and denied.json()["detail"]["code"] == "GUIDED_FORMAL_RUN_NOT_FOUND"
        for route, args in (
            (f"{guided}/export-package", {"json": {"run_id": run_id}}),
            (f"{guided}/attempts/{run_id}/archive", {"json": _ARCHIVE_SIGNATURE}),
        ):
            denied = client.post(route, **args)
            assert denied.status_code == 404 and denied.json()["detail"]["code"] == "GUIDED_FORMAL_RUN_NOT_FOUND"
        assert store.get(project_id).revision == revision

        package_path = Path(exported["package_path"])
        download = tmp_path / "browser-download.fnirsflow.zip"
        shutil.copyfile(package_path, download)
        trial = [
            "--harness-exit-code", "0", "--project-store", str(store.base_dir),
            "--project-id", project_id, "--run-id", run_id, "--confirmation-id", "0" * 64,
            "--snapshot-id", snapshot_id, "--record-id", record_id,
            "--published-zip", str(package_path), "--downloaded-zip", str(download),
        ]
        assert verify_harness_trial.main(trial) == 1
        assert "not a Guided Task formal run" in capsys.readouterr().err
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
            for invalid in (None, {}, {"archived_by": "  "}, {"archived_by": "a" * 201},
                            {"archived_by": "valid", "archived_at": "forged"}):
                assert client.post(archive_url, json=invalid).status_code == 422
            assert canonical.read_bytes() == before
            with monkeypatch.context() as unavailable_archive:
                def fail_publish(*_args):
                    raise OSError("archive storage is unavailable")

                unavailable_archive.setattr(run_exports, "publish_run_archive", fail_publish)
                failed = client.post(archive_url, json=_ARCHIVE_SIGNATURE)
                assert failed.status_code == 409
                assert failed.json()["detail"]["code"] == "RUN_ARCHIVE_WRITE_FAILED"
                assert canonical.read_bytes() == before

            detached = client.post(archive_url, json=_ARCHIVE_SIGNATURE)
            assert detached.status_code == 200, detached.text
            receipt = detached.json()
            external = Path(receipt["archive_path"])
            assert receipt["archive_sha256"] == sha256(external.read_bytes()).hexdigest()
            assert receipt["snapshot_id"] == snapshot_id
            after = canonical.read_bytes()
            assert receipt["archived_by"] == _ARCHIVIST and receipt["archived_at"]
            assert client.post(archive_url, json={"archived_by": "Different signer"}).json() == receipt
            assert canonical.read_bytes() == after
            with zipfile.ZipFile(canonical) as project_bundle:
                attempt_prefix = f"outputs/attempts/{run_id}/"
                assert attempt_prefix + "job.json" in project_bundle.namelist()
                reference = json.loads(project_bundle.read(attempt_prefix + "archive_reference.json"))
                assert reference["sha256"] == receipt["archive_sha256"]
                assert reference["archived_by"] == _ARCHIVIST and reference["archived_at"] == receipt["archived_at"]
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
                assert status.result.archived_by == _ARCHIVIST and status.result.archived_at == receipt["archived_at"]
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

    if archive_format == "revision" and group_evidence == "verified":
        from fnirs_flow.application.run_exports import preserve_legacy_run_results

        store._bundles.retained_versions = 0
        with ProjectTransaction(store, project_id, reason="execution_job_queued") as tx:
            assert preserve_legacy_run_results(store, project_id, tx.output_dir) == [run_id]
            assert preserve_legacy_run_results(store, project_id, tx.output_dir) == []
            saved = tx.output_dir / "attempts" / run_id / "results"
            assert (saved / group).read_bytes() == table
            assert not (saved / "attempts").exists()
            assert not (saved / "plan.json").exists()
            tx.commit()
        assert len(store.get_version_history(project_id)) == 1
        assert client.get(f"{prefix}/results/channel", params={"run_id": run_id}).status_code == 200
        assert client.post(f"{prefix}/export-package", json={"run_id": run_id}).status_code == 200

    if archive_format == "shared" and group_evidence == "verified":
        with ProjectTransaction(store, project_id, reason="corrupt_compiled_object") as tx:
            object_store = tx.output_dir / "attempts" / "compiled_objects"
            member = next(path for path in object_store.rglob("*.json") if is_visible_data_file(path))
            member.write_text('{"tampered":true}', encoding="utf-8")
            tx.commit()
        tampered = client.post(f"{prefix}/export-package", json={"run_id": run_id})
        assert tampered.status_code == 422
        assert tampered.json()["detail"]["code"] == "RUN_EVIDENCE_INCOMPLETE"


@pytest.mark.parametrize(("include_history", "operator_verified"), [
    (False, True), (True, True), (False, False), (False, None), (True, None),
])
def test_harness_trial_verifies_the_committed_guided_run_and_published_zip(
    tmp_path, capsys, include_history, operator_verified,
):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.run_exports import archive_guided_run, copy_compiled_inputs
    from tools.release import verify_harness_trial

    client = TestClient(app)
    store = api_module.get_store()
    project_id = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project_id}"
    snapshot_id = client.post(f"{prefix}/snapshots").json()["snapshot_id"]
    run_id = "attempt-reviewed"
    record_id = "sub-01_task-test"
    confirmation_id, plan_hash = "a" * 64, "b" * 64
    confirmation = {
        "confirmation_id": confirmation_id, "project_id": project_id, "approved_by": "Fixture reviewer",
        "approved_at": "2026-01-01T00:00:00Z",
        **({"approval_method": "operator_signature"} if operator_verified is None
           else {"operator_verified": operator_verified}),
        "plan": {
            "plan_id": "c" * 64, "execution_plan_sha256": plan_hash,
            "preview_record_id": record_id, "formal_record_ids": [record_id],
            "mode": "own", "dataset_id": "project-local-data", "data_sha256": "d" * 64,
            "bindings_sha256": "e" * 64, "revision": 1, "conditions": ["task", "control"],
            "contrasts": [], "records": {}, "short_channel": "omit", "short_distance_mm": 10,
            "omission_reason": "No short channels", "effective_parameters": {}, "environment": {}, "input_files": {},
        },
    }
    recording = {"run_id": record_id, "status": "completed", "artifacts": []}
    job = {
        "project_id": project_id, "attempt_id": run_id, "status": "completed", "snapshot_id": snapshot_id,
        "confirmation_id": confirmation_id, "submission_scope": "formal:attempt-preview",
        "submission_digest": "f" * 64,
        "created_at": "2026-01-01T00:00:00Z",
        "result": {"attempt_id": run_id, "snapshot_id": snapshot_id, "total_runs": 1,
                   "successful": 1, "failed": 0, "runs": [recording]},
    }
    channel = f"derivatives/channel/{record_id}_channel_results.csv"
    group = "derivatives/group/channel_group_summary.csv"
    table = b"channel,estimate\n1,2\n"
    with store.write_transaction(project_id, reason=f"execute_{run_id}") as tx:
        attempt = tx.output_dir / "attempts" / run_id
        results = attempt / "results"
        copy_compiled_inputs(tx.output_dir / "compiled", results)
        payloads = {
            "compiled/data_manifest.json": {"dataset_id": "project-local-data", "subject_session_runs": []},
            "logs/execution_summary.json": {"attempt_id": run_id, "successful_runs": 1, "run_results": [recording]},
            "logs/artifact_manifest.json": {"run_id": run_id, "artifacts": [
                {"uri": f"project://outputs/{name}", "sha256": sha256(table).hexdigest()} for name in (channel, group)
            ]},
            "logs/provenance_log.json": [{"snapshot_id": snapshot_id}],
            "logs/failure_manifest.json": {"failures": []},
        }
        for name, payload in payloads.items():
            path = results / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload), encoding="utf-8")
        for name in (channel, group):
            path = results / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(table)
        (attempt / "job.json").write_text(json.dumps(job), encoding="utf-8")
        archive_guided_run(results, tx.output_dir, snapshot_id, confirmation)
        tx.commit()

    if include_history:
        archive_route = f"{prefix}/guided-task/attempts/{run_id}/archive"
        assert client.post(archive_route).status_code == 422
        assert client.post(archive_route, json={**_ARCHIVE_SIGNATURE, "run_id": run_id}).status_code == 422
        archived = client.post(archive_route, json=_ARCHIVE_SIGNATURE)
        assert archived.json()["archived_by"] == _ARCHIVIST
        assert archived.status_code == 200, archived.text
    response = client.post(f"{prefix}/export-package", json={"run_id": run_id, "include_history": include_history})
    assert response.status_code == 200, response.text
    published = Path(response.json()["package_path"])
    guided = f"{prefix}/guided-task"
    if operator_verified is False:
        original = published.read_bytes()
        revision = store.get(project_id).revision
        for denied in (
            client.get(f"{guided}/export-package", params={"run_id": run_id}),
            client.post(f"{guided}/export-package", json={"run_id": run_id}),
            client.post(f"{guided}/attempts/{run_id}/archive", json=_ARCHIVE_SIGNATURE),
        ):
            assert denied.status_code == 409 and denied.json()["detail"]["code"] == "GUIDED_RUN_APPROVAL_REQUIRED"
        assert store.get(project_id).revision == revision
        assert published.read_bytes() == original
        return

    if not include_history:
        revision = store.get(project_id).revision
        for route in (f"{guided}/attempts/{run_id}", f"{guided}/read/v1/attempts/{run_id}"):
            status = client.get(route, params={"view": "receipt"})
            assert status.status_code == 200, status.text
            receipt = status.json()
            assert receipt["status_url"] == f"{guided}/attempts/{run_id}"
            assert receipt["next_request"] == {
                "action": "export_formal", "method": "POST",
                "path": f"{guided}/export-package", "body": {"run_id": run_id},
            }
        for name, value in (("snapshot_id", snapshot_id), ("attempt_id", run_id),
                            ("include_history", True), ("profile", "reproducibility_package")):
            bad = client.post(f"{guided}/export-package", json={"run_id": run_id, name: value})
            assert bad.status_code == 422, bad.text
            assert bad.json()["detail"][0]["loc"] == ["body", name]
        assert client.post(f"{guided}/export-package", params={"include_history": True},
                           json={"run_id": run_id}).status_code == 422
        assert client.post(f"{guided}/export-package", json={}).status_code == 422
        assert not (store.get_run_package_dir(project_id) / "with-history").exists()
        assert store.get(project_id).revision == revision

        exported = client.post(f"{guided}/export-package", json={"run_id": run_id})
        assert exported.status_code == 200, exported.text
        payload = exported.json()
        assert payload["package_path"] == str(published) and payload["run_evidence"]["include_history"] is False
        for route in (f"{guided}/export-package", f"{guided}/read/v1/export-package"):
            assert client.get(route, params={"run_id": run_id, "include_history": False}).status_code == 422
            assert client.get(route, params=[("run_id", run_id), ("run_id", run_id)]).status_code == 422
            recovered = client.get(route, params={"run_id": run_id})
            assert recovered.status_code == 200 and recovered.json() == payload
        download = client.get(payload["download_url"])
        assert download.status_code == 200 and download.content == published.read_bytes()
        assert client.get(payload["download_url"] + "&file=other.fnirsflow.zip").status_code == 422
        other_project = client.post("/api/projects", json={"name": "Different owner"}).json()["id"]
        other = f"/api/projects/{other_project}/guided-task"
        assert client.get(f"{other}/attempts/{run_id}").status_code == 404
        assert client.post(f"{other}/export-package", json={"run_id": run_id}).status_code == 404

    downloaded = tmp_path / "captured-download.zip"
    shutil.copyfile(published, downloaded)
    trial = [
        "--harness-exit-code", "0", "--project-store", str(store.base_dir),
        "--project-id", project_id, "--run-id", run_id, "--snapshot-id", snapshot_id,
        "--confirmation-id", confirmation_id, "--execution-plan-sha256", plan_hash, "--record-id", record_id,
        "--published-zip", str(published), "--downloaded-zip", str(downloaded),
    ]
    history = ["--include-history"] if include_history else []
    assert verify_harness_trial.main(trial + history) == 0
    assert json.loads(capsys.readouterr().out)["confirmation_id"] == confirmation_id
    assert verify_harness_trial.main(trial + ([] if include_history else ["--include-history"])) == 1
    copied_publication = tmp_path / "unsourced.zip"
    shutil.copyfile(published, copied_publication)
    for flag, value in (
        ("--harness-exit-code", "1"), ("--project-id", "wrong-project"), ("--run-id", "wrong-batch"),
        ("--snapshot-id", "wrong-snapshot"), ("--record-id", "wrong-record"),
        ("--confirmation-id", "0" * 64), ("--execution-plan-sha256", "0" * 64),
        ("--published-zip", str(copied_publication)), ("--downloaded-zip", str(published)),
    ):
        mismatch = trial.copy()
        mismatch[mismatch.index(flag) + 1] = value
        assert verify_harness_trial.main(mismatch + history) == 1

    if not include_history:
        with zipfile.ZipFile(downloaded, "a") as archive:
            archive.comment = b"Different ZIP bytes with the same members"
        assert verify_harness_trial.main(trial) == 1
        assert "differs from the published ZIP" in capsys.readouterr().err
        downloaded.write_bytes(b"invalid ZIP")
        assert verify_harness_trial.main(trial) == 1
        original = published.read_bytes()
        with zipfile.ZipFile(published) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        attempt = json.loads(members["action_attempt.json"])
        attempt["confirmation"]["approved_by"] = "Another reviewer"
        members["action_attempt.json"] = json.dumps(attempt, indent=2).encode()
        manifest = json.loads(members["manifest.json"])
        manifest["files"]["action_attempt.json"]["sha256"] = sha256(members["action_attempt.json"]).hexdigest()
        members["manifest.json"] = json.dumps(manifest).encode()
        with zipfile.ZipFile(published, "w") as archive:
            for name, content in members.items():
                archive.writestr(name, content)
        shutil.copyfile(published, downloaded)
        assert verify_harness_trial.main(trial) == 1
        assert "same archived Guided Task operator approval" in capsys.readouterr().err
        published.write_bytes(original)
        downloaded.write_bytes(original)

        with store.write_transaction(project_id, reason="committed_job_scope_changed") as tx:
            path = tx.output_dir / "attempts" / run_id / "job.json"
            path.write_text(json.dumps({**job, "submission_scope": "formal:other-preview"}), encoding="utf-8")
            tx.commit()
        assert verify_harness_trial.main(trial) == 1
        assert "saved package could not be verified" in capsys.readouterr().err

        with store.write_transaction(project_id, reason="legacy_approval_loaded") as tx:
            attempt_dir = tx.output_dir / "attempts" / run_id
            (attempt_dir / "job.json").write_text(json.dumps(job), encoding="utf-8")
            seal_path = attempt_dir / "results" / "run_archive.json"
            seal = json.loads(seal_path.read_text(encoding="utf-8"))
            seal["confirmation"].pop("operator_verified", None)
            seal["confirmation"].pop("approval_method", None)
            seal_path.write_text(json.dumps(seal), encoding="utf-8")
            tx.commit()
        assert verify_harness_trial.main(trial) == 1
        assert "archived operator approval does not match" in capsys.readouterr().err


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


def test_project_export_has_one_format_for_default_and_legacy_requests(tmp_path):
    from fastapi.testclient import TestClient

    client = TestClient(app)
    pid = _create_and_compile_flow(client, tmp_path)
    url = f"/api/projects/{pid}/export-package"
    expected = None
    for profile in (None, "submission_package", "reviewer_package", "reproducibility_package"):
        response = client.post(url, json={"profile": profile} if profile else {})
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert receipt["profile"] == "reproducibility_package"
        path = Path(receipt["package_path"])
        assert path.parent.name == receipt["profile"]
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            assert {"risk_register.json", "execution_dag.json", "reproducibility_manifest.json"} <= names
            for member in ("manifest.json", "RELINK_INSTRUCTIONS.json"):
                assert json.loads(archive.read(member))["profile"] == receipt["profile"]
            if expected is None:
                expected = (path, names)
            assert (path, names) == expected
    assert client.post(url, json={"profile": "unknown"}).status_code == 422


def test_package_profiles_endpoint_lists_only_the_full_package():
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/api/package-profiles")
    assert response.status_code == 200
    assert [item["profile_id"] for item in response.json()] == ["reproducibility_package"]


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
    failed = client.post(f"/api/projects/{target_id}/relink-data", params={"data_root": str(data_root)})
    assert failed.status_code == 422
    assert "run.snirf" in failed.json()["detail"]
    (data_root / "sub-01").mkdir()
    (data_root / "sub-01" / "run.snirf").write_bytes(b"signal")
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


def test_imported_tables_prefer_json_per_recording_and_keep_csv_only_results():
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module

    client = TestClient(app)
    project = client.post("/api/projects", json={"name": "Mixed results"}).json()
    outdir = api_module.get_store().get_output_dir(project["id"])
    tables = outdir / "compiled" / "derivatives" / "channel"
    tables.mkdir(parents=True)
    (tables / "a_channel_results.json").write_text('[{"beta": 0.12}]', encoding="utf-8")
    (tables / "a_channel_results.csv").write_text("beta\n0.12\n", encoding="utf-8")
    (tables / "b_channel_results.csv").write_text("beta\n0.25\n", encoding="utf-8")

    results = client.get(f"/api/projects/{project['id']}/results/channel").json()
    assert results["file_count"] == 2
    assert [file["data"] for file in results["files"]] == [[{"beta": 0.12}], [{"beta": "0.25"}]]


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


@pytest.mark.parametrize("processed", [False, True])
def test_non_channel_run_and_import_keep_the_registered_methods(tmp_path, processed):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.models import ExecuteResult, RunSummary
    from fnirs_flow.application.package_use_cases import export_project_package
    from fnirs_flow.application.run_outputs import write_processed_receipts
    from fnirs_flow.execution.method_files import METHODS_FILE, PROCESSED_METHODS_FILE
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    store = api_module.get_store()
    project = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project}"
    snapshot_id = client.post(f"{prefix}/snapshots").json()["snapshot_id"]
    run_id = "attempt-ordinary"
    member = PROCESSED_METHODS_FILE if processed else METHODS_FILE
    text = "Recorded methods\r\nWavelength in nm · 760\r\n".encode()
    result = ExecuteResult(attempt_id=run_id, snapshot_id=snapshot_id, total_runs=1, successful=1, failed=0,
                           runs=[RunSummary(run_id="r1", status="completed")])
    job = {"project_id": project, "attempt_id": run_id, "status": "completed", "snapshot_id": snapshot_id,
           "created_at": "2026-01-01T00:00:00Z", "result": result.model_dump(mode="json")}
    operation = "fit_processed_hb_first_level" if processed else "filtering"
    with ProjectTransaction(store, project, reason=f"execute_{run_id}") as tx:
        root = tx.output_dir
        payloads = {
            f"attempts/{run_id}/job.json": job,
            "compiled/execution_dag.json": {"atoms": [{"atom_id": "step", "operation": operation}]},
            "compiled/data_manifest.json": {"data_branch": "vendor_processed_hb"} if processed else {"dataset_id": "x"},
        }
        report = root / member
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_bytes(text)
        if processed:
            for name in ("run_manifest", "first_level_glm_estimates", "first_level_contrasts"):
                (report.parent / f"{name}.csv").write_text("fnirs_record_id,estimate\nr1,1.5\n")
            hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in report.parent.iterdir()}
            (report.parent / "analysis_manifest.json").write_text(json.dumps({"output_artifact_sha256": hashes}))
            write_processed_receipts(root, result)
        else:
            payloads.update({
                "logs/execution_summary.json": {"attempt_id": run_id, "successful_runs": 1,
                                                "run_results": job["result"]["runs"]},
                "logs/artifact_manifest.json": {"run_id": run_id, "artifacts": [
                    {"uri": f"project://outputs/{member}", "sha256": sha256(text).hexdigest()},
                ]},
                "logs/provenance_log.json": [{"snapshot_id": snapshot_id}],
                "logs/failure_manifest.json": {"failures": []},
            })
        for name, data in payloads.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
        tx.commit()
    preview = client.get(f"{prefix}/results/methods", params={"run_id": run_id})
    assert preview.status_code == 200 and preview.json()["files"][0]["data"].encode() == text
    receipt = export_project_package(store, project, run_id=run_id)
    assert receipt.verified and receipt.run_evidence.result_table_count == (3 if processed else 0)
    with zipfile.ZipFile(receipt.package_path) as archive:
        assert archive.read(member) == text and "methods.txt" not in archive.namelist()
    imported = client.post("/api/projects", json={"name": "Imported"}).json()["id"]
    url = f"/api/projects/{imported}"
    source = tmp_path / "import.fnirsflow.zip"
    shutil.copyfile(receipt.package_path, source)
    response = client.post(f"{url}/import-package", params={"package_path": str(source)})
    assert response.status_code == 200, response.text
    file = client.get(f"{url}/results/methods").json()["files"][0]
    assert file["path"] == member and file["data"].encode() == text
    with zipfile.ZipFile(export_project_package(store, imported).package_path) as archive:
        assert archive.read(member) == text


def test_partial_run_can_download_methods_without_exporting_an_incomplete_zip(tmp_path):
    from fastapi.testclient import TestClient

    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.package_use_cases import export_project_package
    from fnirs_flow.application.run_exports import RunExportError, archive_guided_run, copy_compiled_inputs
    from fnirs_flow.execution.method_files import METHODS_FILE
    from fnirs_flow.infrastructure.transaction import ProjectTransaction

    client = TestClient(app)
    store = api_module.get_store()
    project = _create_and_compile_flow(client, tmp_path)
    prefix = f"/api/projects/{project}"
    snapshot_id = client.post(f"{prefix}/snapshots").json()["snapshot_id"]
    run_id = "partial-run"
    text = b"One recording completed. One recording failed."
    with ProjectTransaction(store, project, reason=f"execute_{run_id}") as tx:
        attempt = tx.output_dir / "attempts" / run_id
        root = attempt / "results"
        copy_compiled_inputs(tx.output_dir / "compiled", root)
        report = root / METHODS_FILE
        report.parent.mkdir(parents=True)
        report.write_bytes(text)
        (root / "logs").mkdir()
        (root / "logs/artifact_manifest.json").write_text(json.dumps({
            "run_id": run_id, "artifacts": [{"uri": f"project://outputs/{METHODS_FILE}",
                                             "sha256": sha256(text).hexdigest()}],
        }))
        job = {"project_id": project, "attempt_id": run_id, "snapshot_id": snapshot_id, "status": "partial",
               "created_at": "2026-01-01T00:00:00Z", "result": {"attempt_id": run_id, "snapshot_id": snapshot_id,
               "total_runs": 2, "successful": 1, "failed": 1, "runs": [], "failure_ids": ["second"]}}
        (attempt / "job.json").write_text(json.dumps(job))
        archive_guided_run(root, tx.output_dir, snapshot_id)
        tx.commit()
    response = client.get(f"{prefix}/results/methods", params={"run_id": run_id})
    assert response.status_code == 200, response.text
    assert response.json()["files"][0]["data"].encode() == text
    with pytest.raises(RunExportError):
        export_project_package(store, project, run_id=run_id)
