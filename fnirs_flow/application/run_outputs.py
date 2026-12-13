"""Select the saved result evidence required by the executed analysis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fnirs_flow.application.models import ExecuteResult
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.method_files import METHODS_FILE, PROCESSED_MANIFEST
from fnirs_flow.infrastructure.filesystem import sha256_file

_PREFIX = "project://outputs/"
_PROCESSED_TABLES = {
    f"derivatives/processed_hb_first_level/{name}.csv"
    for name in ("run_manifest", "first_level_glm_estimates", "first_level_contrasts")
}


def other_result_tables(
    attempt: dict[str, Any], dag: dict[str, Any], data: dict[str, Any], manifest: dict[str, Any],
    summary: dict[str, Any],
) -> set[str] | None:
    """None preserves the full Task GLM checks, including for ambiguous legacy DAGs."""
    if attempt.get("submission_scope") or attempt.get("confirmation_id"):
        return None
    operations = {node.get("operation") or node.get("atom_type") for node in execution_atoms(dag)}
    if not operations or None in operations or operations.intersection({"channel_output", "first_level_glm"}):
        return None
    if data.get("data_branch") == "vendor_processed_hb":
        if "fit_processed_hb_first_level" not in operations:
            raise ValueError("The processed Hb plan is incomplete.")
        return _PROCESSED_TABLES
    members = {row["uri"].removeprefix(_PREFIX) for row in manifest["artifacts"]
               if row.get("sha256") and row.get("uri", "").startswith(_PREFIX + "derivatives/")}
    if METHODS_FILE not in members and summary.get("methods", {}).get("status") != "failed":
        raise ValueError("The preprocessing report is not registered to this execution.")
    return {name for name in members if name.endswith(".csv")}


def check_other_results(root: Path, tables: set[str], digests: dict[str, str]) -> None:
    # The optional methods report is checked separately against its original receipt.
    required = tables | {PROCESSED_MANIFEST} if tables == _PROCESSED_TABLES else tables
    for member in required:
        path = root / member
        if (not path.is_file() or not path.resolve().is_relative_to(root.resolve())
                or sha256_file(path) != digests.get(_PREFIX + member)):
            raise ValueError("Missing or mismatched saved analysis output.")


def write_processed_receipts(root: Path, result: ExecuteResult) -> None:
    """Record the same execution and snapshot anchors used by standard runs."""
    if not (root / PROCESSED_MANIFEST).is_file():
        return  # Partial results can be viewed without a completed analysis manifest.
    analysis = json.loads((root / PROCESSED_MANIFEST).read_bytes())
    directory = Path(PROCESSED_MANIFEST).parent
    files = {PROCESSED_MANIFEST: sha256_file(root / PROCESSED_MANIFEST)}
    files.update({(directory / name).as_posix(): digest
                  for name, digest in analysis["output_artifact_sha256"].items()})
    rows = [{"run_id": row.run_id, "status": row.status} for row in result.runs]
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    records = {
        "artifact_manifest": {
            "run_id": result.attempt_id,
            "artifacts": [{"uri": _PREFIX + member, "sha256": digest} for member, digest in files.items()],
        },
        "execution_summary": {
            "attempt_id": result.attempt_id, "successful_runs": result.successful, "failed_runs": result.failed,
            "failure_ids": result.failure_ids, "run_results": rows, "methods": analysis.get("methods", {}),
            "data_branch": "vendor_processed_hb",
        },
        "failure_manifest": {"failures": [row for row in rows if row["status"] == "failed"]},
        "provenance_log": [{"snapshot_id": result.snapshot_id, "attempt_id": result.attempt_id}],
    }
    for name, record in records.items():
        (logs / f"{name}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
