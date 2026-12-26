"""Store execution receipts and project their brief results."""

from __future__ import annotations

import json
from typing import Any

from fnirs_flow.application.models import (
    ExecuteResult,
    ExecutionRecordingReceipt,
    ExecutionResultReceipt,
    ExecutionStepFailureReceipt,
)

GUIDED_SHORT_CHANNEL_ID = "guided_short_channel"

_ARTIFACT_STORAGE = "atom-artifacts-v1"


def _atom_artifacts(run: dict[str, Any]) -> list[dict[str, Any]]:
    return [artifact for atom in run.get("atom_results", []) for artifact in atom.get("artifacts", [])]


def compact_run_receipt(payload: dict[str, Any]) -> None:
    """Omit a run's aggregate list only when its atom lists reproduce it exactly."""
    repeated = False
    result = payload.get("result") or {}
    for run in result.get("runs", []):
        artifacts = run.get("artifacts")
        if artifacts and json.dumps(artifacts, sort_keys=True) == json.dumps(_atom_artifacts(run), sort_keys=True):
            del run["artifacts"]
            repeated = True
    if repeated:
        payload["artifact_storage"] = _ARTIFACT_STORAGE


def load_run_receipt(data: bytes) -> dict[str, Any]:
    """Restore the public receipt fields for new and historical project bundles."""
    payload = json.loads(data)
    if not isinstance(payload, dict):
        raise ValueError("Execution receipt must be an object")
    storage = payload.pop("artifact_storage", None)
    if storage is None:
        return payload
    if storage != _ARTIFACT_STORAGE:
        raise ValueError("Unsupported execution receipt artifact storage")
    result = payload.get("result") or {}
    try:
        for run in result.get("runs", []):
            if "artifacts" not in run:
                run["artifacts"] = _atom_artifacts(run)
    except (AttributeError, TypeError) as exc:
        raise ValueError("Execution receipt artifact references are invalid") from exc
    return payload


def summarize_execution_result(result: ExecuteResult) -> ExecutionResultReceipt:
    return ExecutionResultReceipt(
        **result.model_dump(exclude={"runs", "attempt_id", "snapshot_id", "commit_id"}),
        runs=[
            ExecutionRecordingReceipt(
                run_id=run.run_id,
                status=run.status,
                short_channel_status=next(
                    (atom.status for atom in run.atom_results if atom.atom_id == GUIDED_SHORT_CHANNEL_ID), None,
                ),
                failures=[
                    ExecutionStepFailureReceipt.model_validate(atom, from_attributes=True)
                    for atom in run.atom_results if atom.status == "failed" or atom.error
                ],
            )
            for run in result.runs
        ],
    )
