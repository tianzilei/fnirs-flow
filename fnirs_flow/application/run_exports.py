"""Bind a formal Task GLM package to the original execution evidence."""

from __future__ import annotations

import json
import re
import shutil
import stat
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from os import stat_result
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from fnirs_flow.application.execution_receipts import GUIDED_SHORT_CHANNEL_ID, load_run_receipt
from fnirs_flow.application.models import (
    RunArchiveResult,
    RunExportEvidence,
    RunExportLookup,
    RunExportMethodEvidence,
    RunExportRecordingEvidence,
)
from fnirs_flow.compiler.matching import flows_match
from fnirs_flow.infrastructure.filesystem import (
    is_macos_metadata_path,
    is_visible_data_file,
    macos_metadata_ignore,
    remove_macos_metadata_paths,
    sha256_file,
)
from fnirs_flow.infrastructure.portability import is_trackable_bundle_path
from fnirs_flow.infrastructure.project_bundle import MAX_BUNDLE_FILES, MAX_BUNDLE_UNCOMPRESSED_BYTES, ProjectBundleError
from fnirs_flow.infrastructure.run_archive_store import archive_path, extract_run_archive, publish_run_archive

if TYPE_CHECKING:
    from fnirs_flow.infrastructure.project_store import ProjectStore

_COMPILED_STORAGE = "sha256-v1"
_COMPILED_OBJECTS = "compiled_objects"
_ARCHIVE_REFERENCE = "archive_reference.json"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_PACKAGE_PROFILE = "reproducibility_package"
_MISSING_PACKAGE = "No package has been published for this run with the requested history setting."
_GROUP_CHANNEL_TABLE = "derivatives/group/channel_group_summary.csv"
_MAX_RECEIPT_DETAIL_BYTES = 4096


class RunExportError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def formal_run_package_dir(project_dir: Path, *, include_history: bool) -> Path:
    return project_dir / ("with-history" if include_history else "run-only")


def validate_formal_run_id(run_id: str) -> None:
    if not _RUN_ID.fullmatch(run_id):
        raise RunExportError("RUN_ID_INVALID", "Supply a valid formal run ID.")


def run_export_request(project_id: str, run_id: str, *, read: bool = False) -> dict[str, Any]:
    path = f"/api/projects/{project_id}/export-package"
    values = {"run_id": run_id}
    if read:
        return {"action": "read_export", "method": "GET", "path": path, "arguments": values}
    return {"action": "export_formal", "method": "POST", "path": path, "body": values}


def read_formal_run_package(
    store: ProjectStore, project_id: str, run_id: str, *, include_history: bool = False,
) -> RunExportLookup | None:
    """Read the requested published variant, including a matching legacy package."""
    if not store.project_exists(project_id):
        return None
    validate_formal_run_id(run_id)

    project_dir = store.get_run_package_dir(project_id)
    path, before, legacy = _locate_published_run_package(
        project_dir, project_id, run_id, include_history=include_history,
    )
    try:
        job = store.read_committed_output_json(project_id, Path("attempts", run_id, "job.json"))
    except ProjectBundleError as exc:
        raise RunExportError("RUN_PACKAGE_INVALID", "The committed run identity could not be read.") from exc
    return verify_formal_run_package(
        path, before, project_id, run_id, include_history=include_history, legacy=legacy, committed_job=job,
    )


def check_formal_package_directory(directory: Path, project_dir: Path) -> None:
    if any(folder.is_symlink() for folder in (directory, project_dir, project_dir.parent)):
        raise RunExportError("RUN_PACKAGE_INVALID", "The export directory must not be a symbolic link.")


def _locate_published_run_package(
    project_dir: Path, project_id: str, run_id: str, *, include_history: bool,
) -> tuple[Path, stat_result, bool]:
    scoped_dir = formal_run_package_dir(project_dir, include_history=include_history)
    for directory in (scoped_dir, project_dir):
        path = directory / f"{project_id}-{run_id}.fnirsflow.zip"
        try:
            before = path.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RunExportError("RUN_PACKAGE_INVALID", "The saved package could not be opened.") from exc
        check_formal_package_directory(directory, project_dir)
        return path, before, directory == project_dir
    raise RunExportError("RUN_EXPORT_NOT_FOUND", _MISSING_PACKAGE)


def reuse_published_run_package(
    project_dir: Path, project_id: str, run_id: str,
    expected_content: Callable[[], tuple[dict[str, Any], dict[str, Any]]],
) -> RunExportLookup | None:
    """Return a verified single-run publication that matches fresh, trusted run evidence."""
    from fnirs_flow.exporters.package_exporter import read_single_run_content

    try:
        path, before, legacy = _locate_published_run_package(project_dir, project_id, run_id, include_history=False)
        receipt = verify_formal_run_package(path, before, project_id, run_id, include_history=False, legacy=legacy)
    except RunExportError as exc:
        if exc.code in {"RUN_EXPORT_NOT_FOUND", "RUN_PACKAGE_INVALID"}:
            return None
        raise
    try:
        published = read_single_run_content(path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
        _check_package_unchanged(path, before)
        return None
    equivalent = published == expected_content()
    _check_package_unchanged(path, before)
    return receipt if equivalent else None


def _check_package_unchanged(path: Path, before: stat_result) -> None:
    try:
        after = path.lstat()
    except FileNotFoundError as exc:
        raise RunExportError("RUN_PACKAGE_CHANGED", "The saved package disappeared during verification.") from exc
    except OSError as exc:
        raise RunExportError("RUN_PACKAGE_INVALID", "The saved package could not be checked again.") from exc
    if (before.st_ino, before.st_dev, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
        after.st_ino, after.st_dev, after.st_size, after.st_mtime_ns, after.st_ctime_ns,
    ):
        raise RunExportError("RUN_PACKAGE_CHANGED", "The saved package changed during verification.")


def verify_formal_run_package(
    path: Path, before: stat_result, project_id: str, run_id: str, *, include_history: bool,
    legacy: bool = False, committed_job: dict[str, Any] | None = None,
) -> RunExportLookup:
    """Build the same receipt for a freshly staged or a previously published package."""
    from fnirs_flow.exporters.package_verifier import verify_package

    try:
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("The run package must be a regular file in the project export directory.")
        verified = verify_package(path, expected_profile=_PACKAGE_PROFILE)
        if not verified.valid or verified.profile != _PACKAGE_PROFILE:
            raise ValueError("The package did not pass integrity and profile verification.")
        with zipfile.ZipFile(path) as package:
            contents = package.namelist()
            manifest = json.loads(package.read("manifest.json"))["files"]
            if (
                len(contents) != len(set(contents)) or set(contents) != manifest.keys()
                or any(not _SHA256.fullmatch(info["sha256"]) for name, info in manifest.items()
                       if name != "manifest.json")
            ):
                raise ValueError("The package and its checksum manifest do not agree.")
            attempt = json.loads(package.read("action_attempt.json"))
            snapshot = json.loads(package.read("flow_snapshot.json"))
            snapshot_id, recorded_ids = _run_identity(
                run_id, attempt, json.loads(package.read("execution_summary.json")),
                json.loads(package.read("artifact_manifest.json")), json.loads(package.read("provenance_log.json")),
            )
            if (
                attempt.get("project_id") != project_id or attempt.get("snapshot_id") != snapshot_id
                or snapshot.get("snapshot_id") != snapshot_id
                or not flows_match(snapshot["flow"], json.loads(package.read("flow.json")))
            ):
                raise ValueError("The package does not match the requested project, run and snapshot.")
            if committed_job is not None:
                _assert_committed_identity(committed_job, attempt, snapshot_id, recorded_ids)
        tables = {_channel_table(record_id) for record_id in recorded_ids} | {_GROUP_CHANNEL_TABLE}
        table_hashes = {name: manifest[name]["sha256"] for name in sorted(tables)}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, zipfile.BadZipFile) as exc:
        _check_package_unchanged(path, before)
        raise RunExportError("RUN_PACKAGE_INVALID", "The saved package could not be verified.") from exc
    _check_package_unchanged(path, before)
    if any(name.startswith("history/") for name in contents) != include_history:
        if legacy:
            raise RunExportError("RUN_EXPORT_NOT_FOUND", _MISSING_PACKAGE)
        raise RunExportError("RUN_PACKAGE_INVALID", "The saved package does not match the requested history setting.")
    sha256_bytes = len(json.dumps(table_hashes, separators=(",", ":")).encode("utf-8"))
    include_hashes = sha256_bytes <= _MAX_RECEIPT_DETAIL_BYTES
    return RunExportLookup(
        project_id=project_id, run_id=run_id, snapshot_id=snapshot_id, verified=True,
        package_path=str(path), size_bytes=before.st_size, profile=_PACKAGE_PROFILE, contents=contents,
        run_evidence=RunExportEvidence(
            include_history=include_history, result_table_count=len(tables),
            result_tables_sha256=table_hashes if include_hashes else None,
            method_evidence=_export_method_evidence(
                attempt, recorded_ids, _MAX_RECEIPT_DETAIL_BYTES - (sha256_bytes if include_hashes else 0),
            ),
        ),
        submission_lookup=(
            f"/api/projects/{project_id}/guided-task/submission?idempotency_key={{idempotency_key}}"
            if attempt.get("submission_digest") else None
        ),
    )


def _assert_committed_identity(
    job: dict[str, Any], attempt: dict[str, Any], snapshot_id: str, recorded_ids: set[str],
) -> None:
    for field in ("project_id", "attempt_id", "confirmation_id", "submission_scope", "submission_digest"):
        if (field in ("project_id", "attempt_id") or job.get(field)) and job.get(field) != attempt.get(field):
            raise ValueError("The package does not match the committed run identity.")
    result = job.get("result") or {}
    if any(row.get("snapshot_id") not in (None, "", snapshot_id) for row in (job, result)):
        raise ValueError("The package does not match the committed snapshot.")
    # Older projects can have a pending committed job and a terminal receipt in the workspace.
    if job.get("status") not in {"queued", "running"} or result:
        _require_completed_run(job, attempt["attempt_id"])
        if _completed_recording_ids(result["runs"]) != recorded_ids:
            raise ValueError("The package does not match the committed recordings.")


def _export_method_evidence(
    attempt: dict[str, Any], recorded_ids: set[str], recording_budget: int,
) -> RunExportMethodEvidence:
    confirmation_id = None
    execution_plan_sha256 = None
    approval = attempt.get("confirmation")
    if attempt.get("approval_status") == "confirmed" and isinstance(approval, dict):
        plan = approval.get("plan")
        confirmed_id = approval.get("confirmation_id")
        if isinstance(plan, dict) and isinstance(confirmed_id, str):
            digest = plan.get("execution_plan_sha256")
            scope = plan.get("formal_record_ids")
            if (
                _SHA256.fullmatch(confirmed_id) and confirmed_id == attempt.get("confirmation_id")
                and approval.get("project_id") == attempt.get("project_id")
                and isinstance(digest, str) and _SHA256.fullmatch(digest)
                and isinstance(scope, list) and all(isinstance(record_id, str) for record_id in scope)
                and len(scope) == len(recorded_ids) and set(scope) == recorded_ids
            ):
                confirmation_id, execution_plan_sha256 = confirmed_id, digest

    recordings = []
    for row in attempt["result"]["runs"]:
        record_id = row["run_id"]
        if not isinstance(record_id, str) or record_id not in recorded_ids or row["status"] != "completed":
            continue
        steps = row.get("atom_results")
        statuses = [
            step.get("status") for step in steps
            if isinstance(step, dict) and step.get("atom_id") == GUIDED_SHORT_CHANNEL_ID
        ] if isinstance(steps, list) else []
        status = statuses[0] if len(statuses) == 1 and isinstance(statuses[0], str) and statuses[0] else None
        recordings.append(RunExportRecordingEvidence(record_id=record_id, short_channel_status=status))

    recording_bytes = len(json.dumps([row.model_dump() for row in recordings], separators=(",", ":")).encode("utf-8"))
    return RunExportMethodEvidence(
        confirmation_id=confirmation_id, execution_plan_sha256=execution_plan_sha256,
        recordings=recordings if len(recordings) == len(recorded_ids) and recording_bytes <= recording_budget else None,
    )


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _is_archived_member(relative: str) -> bool:
    return not is_macos_metadata_path(relative) and is_trackable_bundle_path(
        PurePosixPath("outputs/attempts/record/results") / relative,
    )


def _files(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.name != "run_archive.json" and is_visible_data_file(path, root=root)
        and _is_archived_member(path.relative_to(root).as_posix())
    }


def _is_compiled_input(relative: str) -> bool:
    parts = relative.split("/")
    return (
        len(parts) > 1 and parts[0] == "compiled" and "\\" not in relative
        and all(part not in {"", ".", ".."} for part in parts) and _is_archived_member(relative)
    )


def _compiled_object(outputs: Path, relative: str, digest: str) -> Path:
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("Invalid compiled input digest")
    suffix = PurePosixPath(relative).suffix.lower()
    return outputs / "attempts" / _COMPILED_OBJECTS / digest[:2] / f"{digest}{suffix}"


def _store_compiled_inputs(results: Path, outputs: Path, files: dict[str, str]) -> None:
    for relative, digest in files.items():
        if not _is_compiled_input(relative):
            continue
        source = results / relative
        stored = _compiled_object(outputs, relative, digest)
        stored.parent.mkdir(parents=True, exist_ok=True)
        if stored.exists():
            if sha256_file(stored) != digest:
                raise ValueError("A shared compiled input does not match its digest")
            source.unlink()
        else:
            source.replace(stored)


def _restore_compiled_inputs(root: Path, outputs: Path, expected: dict[str, str], inline: dict[str, str]) -> None:
    references = {name: digest for name, digest in expected.items() if _is_compiled_input(name)}
    expected_inline = {name: digest for name, digest in expected.items() if name not in references}
    if len(expected) > MAX_BUNDLE_FILES or expected_inline != inline:
        raise ValueError("The run archive's inline files do not match its manifest")

    total_bytes = sum((root / name).stat().st_size for name in inline)
    for relative, digest in references.items():
        source = _compiled_object(outputs, relative, digest)
        total_bytes += source.stat().st_size
        if total_bytes > MAX_BUNDLE_UNCOMPRESSED_BYTES or sha256_file(source) != digest:
            raise ValueError("A shared compiled input exceeded its budget or failed verification")
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)


def compact_inline_run_archives(outputs: Path) -> None:
    """Convert verified inline archives during a later formal run transaction."""
    for path in sorted((outputs / "attempts").glob("*/results/run_archive.json")):
        root = path.parent
        try:
            seal = _json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(seal, dict) or seal.get("run_id") != root.parent.name or "compiled_storage" in seal:
            continue
        recorded = seal.get("files")
        if not isinstance(recorded, dict):
            continue
        portable = {name: digest for name, digest in recorded.items() if _is_archived_member(name)}
        if portable != _files(root):
            continue
        _store_compiled_inputs(root, outputs, portable)
        seal.update(compiled_storage=_COMPILED_STORAGE, files=portable)
        path.write_text(json.dumps(seal, indent=2), encoding="utf-8")


def copy_compiled_inputs(compiled: Path, results: Path) -> None:
    shutil.copytree(compiled, results / "compiled", ignore=macos_metadata_ignore)


def archive_guided_run(
    results: Path, outputs: Path, snapshot_id: str, confirmation: dict[str, Any] | None = None,
) -> None:
    """Keep the execution directory and the inputs as they were in its transaction."""
    compact_inline_run_archives(outputs)
    for child in results.iterdir():
        if child.name == "compiled":
            continue
        if child.is_dir():
            shutil.copytree(child, outputs / child.name, dirs_exist_ok=True, ignore=macos_metadata_ignore)
        elif is_visible_data_file(child):
            shutil.copy2(child, outputs / child.name)
    files = _files(results)
    _store_compiled_inputs(results, outputs, files)
    (results / "run_archive.json").write_text(json.dumps({
        "run_id": results.parent.name,
        "snapshot_id": snapshot_id,
        "confirmation": confirmation,
        "compiled_storage": _COMPILED_STORAGE,
        "files": files,
    }, indent=2), encoding="utf-8")


def _completed_recording_ids(rows: list[dict[str, Any]]) -> set[str]:
    completed = [row["run_id"] for row in rows if row["run_id"] not in {"group", "project"}
                 and row["status"] == "completed"]
    if len(set(completed)) != len(completed):
        raise RunExportError("RUN_RESULTS_INCOMPLETE", "The run repeats a completed recording.")
    return set(completed)


def _channel_table(record_id: str) -> str:
    return f"derivatives/channel/{record_id}_channel_results.csv"


def _run_identity(
    run_id: str, attempt: dict[str, Any], summary: dict[str, Any], manifest: dict[str, Any],
    provenance: list[dict[str, Any]],
) -> tuple[str, set[str]]:
    _require_completed_run(attempt, run_id)
    anchors = {row.get("snapshot_id") for row in provenance if row.get("snapshot_id")}
    if len(anchors) != 1 or summary.get("attempt_id") != run_id or manifest.get("run_id") != run_id:
        raise RunExportError("RUN_EVIDENCE_INCOMPLETE", "The run has no unique execution and snapshot evidence.")
    snapshot_id = anchors.pop()
    if not isinstance(snapshot_id, str):
        raise RunExportError("RUN_EVIDENCE_INCOMPLETE", "The run provenance has an invalid snapshot identity.")
    result = attempt["result"]
    if any(row.get("snapshot_id") not in (None, "", snapshot_id) for row in (attempt, result)):
        raise RunExportError("RUN_SNAPSHOT_MISMATCH", "The run and its provenance identify different snapshots.")
    run_ids = _completed_recording_ids(result["runs"])
    summary_ids = _completed_recording_ids(summary["run_results"])
    if (not run_ids or run_ids != summary_ids or summary.get("failed_runs") or summary.get("failure_ids")
            or summary.get("skipped_runs")
            or len(run_ids) != result["total_runs"] or summary.get("successful_runs") != len(run_ids)):
        raise RunExportError("RUN_RESULTS_INCOMPLETE", "Execution records do not agree on the completed recordings.")
    return snapshot_id, run_ids


def _assert_original_results(root: Path, run_id: str, attempt: dict[str, Any]) -> str:
    """Check batch identity and the required channel and group results."""
    logs = root / "logs"
    manifest = _json(logs / "artifact_manifest.json")
    _json(logs / "failure_manifest.json")
    snapshot_id, run_ids = _run_identity(
        run_id, attempt, _json(logs / "execution_summary.json"), manifest, _json(logs / "provenance_log.json"),
    )
    digests = {item.get("uri"): item.get("sha256") for item in manifest["artifacts"]}
    for record_id in run_ids:
        relative = _channel_table(record_id)
        path = root / relative
        if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
            raise RunExportError("RUN_RESULTS_INCOMPLETE", f"Missing channel table for {record_id}.")
        if sha256_file(path) != digests.get(f"project://outputs/{relative}"):
            raise RunExportError("RUN_RESULTS_INCOMPLETE", f"Channel table does not belong to {record_id}.")
    group = root / _GROUP_CHANNEL_TABLE
    if not group.resolve().is_relative_to(root.resolve()) or not group.is_file():
        raise RunExportError("RUN_RESULTS_INCOMPLETE", "Missing original channel group summary.")
    group_uri = f"project://outputs/{_GROUP_CHANNEL_TABLE}"
    if group_uri in digests and sha256_file(group) != digests[group_uri]:
        raise RunExportError("RUN_RESULTS_INCOMPLETE", "The channel group summary does not belong to this run.")
    return snapshot_id


def _read_archive_reference(path: Path, project_id: str, run_id: str) -> tuple[str, str]:
    reference = _json(path)
    if not isinstance(reference, dict) or reference.get("schema_version") != 1:
        raise ValueError("Invalid external run archive reference")
    snapshot_id = reference.get("snapshot_id")
    digest = reference.get("sha256")
    if (reference.get("project_id") != project_id or reference.get("run_id") != run_id
            or not isinstance(snapshot_id, str) or not snapshot_id
            or not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
        raise ValueError("External run archive reference does not identify this run")
    return snapshot_id, digest


def run_archive_status(outputs: Path, project_id: str, run_id: str) -> tuple[bool, str | None]:
    """Read the saved pointer without opening the external archive for a status query."""
    if not _RUN_ID.fullmatch(run_id):
        return False, None
    reference = outputs / "attempts" / run_id / _ARCHIVE_REFERENCE
    try:
        return True, _read_archive_reference(reference, project_id, run_id)[1]
    except FileNotFoundError:
        return False, None
    except (OSError, ValueError):
        return True, None


def _verified_run_seal(root: Path, outputs: Path, run_id: str, attempt: dict[str, Any]) -> dict[str, Any]:
    seal = _json(root / "run_archive.json")
    recorded = seal.get("files")
    if not isinstance(recorded, dict) or seal.get("run_id") != run_id:
        raise ValueError("The saved run archive does not match its manifest")
    inline = _files(root)
    storage = seal.get("compiled_storage")
    if storage == _COMPILED_STORAGE:
        _restore_compiled_inputs(root, outputs, recorded, inline)
    elif storage is not None or {name: digest for name, digest in recorded.items()
                                if _is_archived_member(name)} != inline:
        raise ValueError("The saved run archive does not match its manifest")
    confirmation = seal.get("confirmation") or {}
    if (confirmation.get("confirmation_id") or "") != (attempt.get("confirmation_id") or ""):
        raise ValueError("The run and archived confirmation do not agree")
    result: dict[str, Any] = seal
    return result


def _require_completed_run(attempt: dict[str, Any], run_id: str) -> None:
    result = attempt.get("result")
    total = result.get("total_runs") if isinstance(result, dict) else None
    if (attempt.get("attempt_id") != run_id or attempt.get("status") != "completed"
            or str(attempt.get("submission_scope", "")).startswith("preview:")
            or not isinstance(result, dict) or result.get("attempt_id") != run_id
            or type(total) is not int or total <= 0 or result.get("failed") != 0 or result.get("failure_ids")
            or result.get("successful") != total):
        raise RunExportError("RUN_RESULTS_INCOMPLETE", "Only successful formal Task GLM batches have a result package.")


@contextmanager
def open_run_export(
    store: ProjectStore, project_id: str, run_id: str, snapshot_id: str | None, attempt: dict[str, Any],
    *, committed: Path, committed_reason: str,
) -> Iterator[tuple[Path, dict[str, Any], dict[str, Any]]]:
    validate_formal_run_id(run_id)
    _require_completed_run(attempt, run_id)

    with TemporaryDirectory(prefix="fnirs-run-export-") as temporary:
        target = Path(temporary)
        outputs = committed / "outputs"
        attempt_dir = outputs / "attempts" / run_id
        archived = attempt_dir / "results"
        reference = attempt_dir / _ARCHIVE_REFERENCE
        source = "run_archive"
        external_snapshot = None
        try:
            if reference.is_file():
                if archived.is_dir():
                    raise ValueError("The run has both inline and external archives")
                referenced_id, digest = _read_archive_reference(reference, project_id, run_id)
                capsule = target / "archive"
                try:
                    extract_run_archive(store.get_run_archive_dir(), project_id, digest, capsule)
                except FileNotFoundError as exc:
                    raise RunExportError(
                        "RUN_ARCHIVE_UNAVAILABLE", f"Run archive {digest}.fnirsflow is missing.",
                    ) from exc
                except (OSError, ProjectBundleError) as exc:
                    raise RunExportError("RUN_ARCHIVE_INVALID", "The external run archive did not verify.") from exc
                capsule_meta = _json(capsule / "project.json")
                if capsule_meta.get("archive_run_id") != run_id:
                    raise ValueError("The external archive belongs to another run")
                [external_snapshot] = capsule_meta["snapshots"]
                if not isinstance(external_snapshot, dict):
                    raise ValueError("The external archive has invalid snapshot metadata")
                root = capsule / "outputs"
                seal = _verified_run_seal(root, root, run_id, attempt)
                if seal.get("snapshot_id") != referenced_id:
                    raise ValueError("The external archive and reference disagree on the snapshot")
                snapshots = _json(committed / "project.json")["snapshots"]
                source = "external_run_archive"
            elif archived.is_dir():
                root = archived
                seal = _verified_run_seal(root, outputs, run_id, attempt)
                snapshots = _json(committed / "project.json")["snapshots"]
            else:
                # A verified transaction revision, rather than the current
                # outputs directory, binds legacy group and compiled files.
                source = "verified_execution_revision"
                execution_reason = f"execute_{run_id}"
                original_revision = committed
                if committed_reason != execution_reason:
                    versions = [v for v in store.get_version_history(project_id) if v["reason"] == execution_reason]
                    if len(versions) != 1 or versions[0]["current"]:
                        raise RunExportError(
                            "RUN_EVIDENCE_INCOMPLETE", "No unique retained execution revision for this run."
                        )
                    store.extract_retained_project(project_id, versions[0]["revision"], target)
                    original_revision = target
                root = original_revision / "outputs"
                snapshots = _json(original_revision / "project.json")["snapshots"]
                seal = {}

            original_id = _assert_original_results(root, run_id, attempt)
            if (seal and seal.get("snapshot_id") != original_id) or (snapshot_id and snapshot_id != original_id):
                raise RunExportError("RUN_SNAPSHOT_MISMATCH", f"Run {run_id} references snapshot {original_id}.")
            snapshot = next((row for row in snapshots if row.get("snapshot_id") == original_id), None)
            if snapshot is None or not flows_match(snapshot["flow"], _json(root / "compiled/flow.json")):
                raise RunExportError("RUN_EVIDENCE_INCOMPLETE", "The original compiled Flow and snapshot do not agree.")
            if external_snapshot is not None and external_snapshot != snapshot:
                raise ValueError("The external archive and project disagree on the original snapshot")
            _json(root / "compiled/plan.json")
            _json(root / "compiled/execution_dag.json")
            _json(root / "compiled/data_manifest.json")
        except RunExportError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise RunExportError("RUN_EVIDENCE_INCOMPLETE", "Original run evidence is missing or unreadable.") from exc
        yield root, snapshot, {
            **attempt,
            "snapshot_id": original_id,
            "run_evidence_source": source,
            "approval_status": "confirmed" if seal.get("confirmation") else "unknown",
            "confirmation": seal.get("confirmation"),
        }


def _remove_unreferenced_compiled_inputs(outputs: Path, files: dict[str, str]) -> None:
    unused = {_compiled_object(outputs, name, digest) for name, digest in files.items() if _is_compiled_input(name)}
    for path in (outputs / "attempts").glob("*/results/run_archive.json"):
        try:
            seal = _json(path)
            storage = seal.get("compiled_storage")
            if storage is None:
                continue
            if storage != _COMPILED_STORAGE:
                return
            unused.difference_update(_compiled_object(outputs, name, digest)
                                     for name, digest in seal["files"].items() if _is_compiled_input(name))
        except (OSError, ValueError, KeyError, AttributeError):
            return
    for path in unused:
        path.unlink(missing_ok=True)


def archive_formal_run(store: ProjectStore, project_id: str, run_id: str) -> RunArchiveResult | None:
    """Move one verified archived run out of the project with an atomic reference update."""
    project = store.get(project_id)
    if project is None:
        return None
    if not _RUN_ID.fullmatch(run_id):
        raise RunExportError("RUN_ARCHIVE_NOT_APPLICABLE", "A valid formal run ID is required.")

    archive_dir = store.get_run_archive_dir()
    with (store.write_transaction(project_id, f"archive_run_{run_id}") as transaction,
          TemporaryDirectory(prefix="fnirs-archive-run-") as temporary):
        base = Path(temporary)
        committed = base / "committed"
        manifest = store.extract_committed_project(project_id, committed)
        attempt_dir = committed / "outputs" / "attempts" / run_id
        reference = attempt_dir / _ARCHIVE_REFERENCE
        if not (attempt_dir / "job.json").is_file() or not (reference.is_file() or (attempt_dir / "results").is_dir()):
            raise RunExportError("RUN_ARCHIVE_NOT_APPLICABLE", "This run has no inline formal archive to move.")
        attempt = load_run_receipt((attempt_dir / "job.json").read_bytes())
        if attempt.get("project_id") != project_id or attempt.get("attempt_id") != run_id:
            raise RunExportError("RUN_EVIDENCE_INCOMPLETE", "The formal job receipt has the wrong identity.")

        with open_run_export(store, project_id, run_id, None, attempt, committed=committed,
                             committed_reason=manifest.get("reason", "")) as (source, snapshot, selected):
            snapshot_id = snapshot["snapshot_id"]
            if reference.is_file():
                _, digest = _read_archive_reference(reference, project_id, run_id)
                return RunArchiveResult(run_id=run_id, snapshot_id=snapshot_id, archive_sha256=digest,
                                        archive_path=str(archive_path(archive_dir, digest)))

            layout = base / "layout"
            payload = layout / "outputs"
            files = _files(source)
            for relative in files:
                destination = payload / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / relative, destination)
            (payload / "run_archive.json").write_text(json.dumps({
                "run_id": run_id, "snapshot_id": snapshot_id, "confirmation": selected.get("confirmation"),
                "files": files,
            }, indent=2), encoding="utf-8")
            (layout / "project.json").write_text(json.dumps({
                "id": project_id, "name": project.name, "archive_run_id": run_id, "snapshots": [snapshot],
            }, indent=2), encoding="utf-8")
            digest, archive = publish_run_archive(archive_dir, project_id, layout)

        staged = transaction.output_dir / "attempts" / run_id
        retired = staged / "results"
        remove_macos_metadata_paths(retired)
        shutil.rmtree(retired, ignore_errors=True)
        if retired.exists():
            raise OSError("The original inline run files could not be removed from staging")
        (staged / _ARCHIVE_REFERENCE).write_text(json.dumps({
            "schema_version": 1, "project_id": project_id, "run_id": run_id,
            "snapshot_id": snapshot_id, "sha256": digest,
        }, indent=2), encoding="utf-8")
        _remove_unreferenced_compiled_inputs(transaction.output_dir, files)
        transaction.commit()

    return RunArchiveResult(run_id=run_id, snapshot_id=snapshot_id, archive_sha256=digest, archive_path=str(archive))
