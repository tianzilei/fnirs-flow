"""Verify one completed harness trial against its intended formal run."""

from __future__ import annotations

import argparse
import json
import re
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from zipfile import BadZipFile, ZipFile

from fnirs_flow.application.execution_receipts import load_run_receipt
from fnirs_flow.application.guided_contract import has_operator_signoff
from fnirs_flow.application.run_exports import (
    _check_package_unchanged,
    check_formal_package_directory,
    formal_run_package_dir,
    read_archived_run_approval,
    validate_formal_run_id,
    verify_formal_run_package,
)
from fnirs_flow.application.task_confirmation import TaskConfirmation
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.project_bundle import MAX_BUNDLE_BYTES, ProjectBundleManager, validate_project_id


def _check_committed_approval(
    args: argparse.Namespace, records: set[str], store_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], TaskConfirmation]:
    """Verify a pinned bundle without starting the project store or migrating its files."""
    with TemporaryDirectory(prefix="fnirs-trial-project-") as temporary:
        bundle = ProjectBundleManager(Path(temporary) / "bundles")
        pinned = bundle.bundle_path(args.project_id)
        source = store_root / pinned.name
        if not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError("The server project bundle must be a regular file.")
        with source.open("rb") as canonical:
            data = canonical.read(MAX_BUNDLE_BYTES + 1)
        if len(data) > MAX_BUNDLE_BYTES:
            raise ValueError("The committed project bundle exceeds the supported size.")
        pinned.write_bytes(data)
        committed = Path(temporary) / "project"
        bundle.extract_committed_to(args.project_id, committed)
        attempt_dir = committed / "outputs" / "attempts" / args.run_id
        job_path = attempt_dir / "job.json"
        if not job_path.is_file():
            raise ValueError("No committed execution job matches the requested run.")
        job = load_run_receipt(job_path.read_bytes())
        if job.get("project_id") != args.project_id or job.get("attempt_id") != args.run_id:
            raise ValueError("The committed job belongs to a different project or run.")
        scope = job.get("submission_scope")
        submission_digest = job.get("submission_digest")
        if (
            not isinstance(scope, str) or not re.fullmatch(r"formal:[A-Za-z0-9_-]{1,200}", scope)
            or not isinstance(submission_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", submission_digest)
            or job.get("confirmation_id") != args.confirmation_id
        ):
            raise ValueError("The committed job is not a Guided Task formal run with the expected confirmation.")
        if job.get("status") != "completed" or job.get("snapshot_id") != args.snapshot_id:
            raise ValueError("The committed formal job is incomplete or belongs to a different execution snapshot.")
        approval = read_archived_run_approval(
            committed, store_root / ".run_archives", args.project_id, args.run_id, args.snapshot_id,
        )
        confirmation = TaskConfirmation.model_validate(approval)
        plan = confirmation.plan
        if (
            not has_operator_signoff(approval) or confirmation.project_id != args.project_id
            or confirmation.confirmation_id != args.confirmation_id
            or not re.fullmatch(r"[0-9a-f]{64}", plan.plan_id)
            or not re.fullmatch(r"[0-9a-f]{64}", plan.execution_plan_sha256)
            or len(plan.formal_record_ids) != len(records) or set(plan.formal_record_ids) != records
            or plan.preview_record_id not in records
        ):
            raise ValueError("The archived operator approval does not match the expected Guided Task scope.")
        if args.execution_plan_sha256 is not None and plan.execution_plan_sha256 != args.execution_plan_sha256:
            raise ValueError("The archived operator approval is for a different execution plan.")
    return job, approval, confirmation


def _published_path(args: argparse.Namespace, store_root: Path) -> Path:
    project_dir = store_root / ".run_exports" / args.project_id
    scoped_dir = formal_run_package_dir(project_dir, include_history=args.include_history)
    filename = f"{args.project_id}-{args.run_id}.fnirsflow.zip"
    published = args.published_zip.resolve()
    if published not in (scoped_dir / filename, project_dir / filename) or args.published_zip.is_symlink():
        raise ValueError("Supply the ZIP from this run's server export directory.")
    check_formal_package_directory(published.parent, project_dir)
    return published


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness-exit-code", type=int, required=True)
    parser.add_argument(
        "--project-store", type=Path, required=True, help="Trusted project store of the serving backend",
    )
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--snapshot-id", required=True)
    parser.add_argument("--confirmation-id", required=True)
    parser.add_argument("--execution-plan-sha256")
    parser.add_argument("--record-id", action="append", required=True)
    parser.add_argument("--published-zip", type=Path, required=True)
    parser.add_argument("--downloaded-zip", type=Path, required=True)
    parser.add_argument("--include-history", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.harness_exit_code != 0:
            raise ValueError(f"The harness exited with status {args.harness_exit_code}.")
        validate_project_id(args.project_id)
        validate_formal_run_id(args.run_id)
        if not re.fullmatch(r"[0-9a-f]{64}", args.confirmation_id):
            raise ValueError("Supply the approved Guided Task confirmation ID.")
        records = set(args.record_id)
        if "" in records or len(records) != len(args.record_id):
            raise ValueError("Supply the distinct recording IDs expected for this run.")
        store_root = args.project_store.resolve(strict=True)
        published = _published_path(args, store_root)
        if args.downloaded_zip.samefile(published):
            raise ValueError("Supply the captured download separately from the published ZIP.")
        published_stat = published.lstat()
        if not stat.S_ISREG(published_stat.st_mode):
            raise ValueError("The server export must be a regular ZIP file.")
        job, approval, confirmation = _check_committed_approval(args, records, store_root)
        downloaded_stat = args.downloaded_zip.lstat()
        receipt = verify_formal_run_package(
            args.downloaded_zip, downloaded_stat, args.project_id, args.run_id,
            include_history=args.include_history, committed_job=job,
        )
        if receipt.snapshot_id != args.snapshot_id:
            raise ValueError("The download belongs to a different execution snapshot.")
        with ZipFile(args.downloaded_zip) as package:
            attempt = json.loads(package.read("action_attempt.json"))
            summary = json.loads(package.read("execution_summary.json"))
        if attempt.get("approval_status") != "confirmed" or attempt.get("confirmation") != approval:
            raise ValueError("The download does not contain the same archived Guided Task operator approval.")
        observed = {
            run["run_id"] for run in summary["run_results"]
            if run["status"] == "completed" and run["run_id"] not in {"group", "project"}
        }
        if observed != records:
            raise ValueError("The completed recordings differ from the expected batch.")
        digest = sha256_file(args.downloaded_zip)
        if digest != sha256_file(published):
            raise ValueError("The downloaded ZIP differs from the published ZIP.")
        _check_package_unchanged(args.downloaded_zip, downloaded_stat)
        _check_package_unchanged(published, published_stat)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, BadZipFile) as exc:
        print(f"Harness trial failed: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({
        "verified": True,
        "project_id": receipt.project_id,
        "run_id": receipt.run_id,
        "snapshot_id": receipt.snapshot_id,
        "confirmation_id": confirmation.confirmation_id,
        "execution_plan_sha256": confirmation.plan.execution_plan_sha256,
        "completed_records": sorted(observed),
        "download_sha256": digest,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
