"""Correlate guided writes with evidence saved in the same project revision."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

GUIDED_WRITE_RECEIPT = Path("guided_task/last_write.json")
_SHA256 = re.compile(r"[0-9a-f]{64}")


def guided_write_sha256(project_id: str, action: str, arguments: dict[str, Any]) -> str:
    arguments = dict(arguments)
    if action == "bind_task_data":
        arguments.setdefault("data_path", None)
    elif action == "prepare_task" and arguments.get("omission_reason") is None:
        arguments["omission_reason"] = ""
    payload = json.dumps([project_id, action, arguments], sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def read_guided_write_sha256(receipt: dict[str, Any] | None, revision: int) -> str | None:
    if receipt and type(receipt.get("revision")) is int and receipt["revision"] == revision:
        digest = receipt.get("request_sha256")
        if isinstance(digest, str) and _SHA256.fullmatch(digest):
            return digest
    return None


def save_guided_write_receipt(
    output_dir: Path, project_id: str, action: str, arguments: dict[str, Any], *, revision: int,
) -> None:
    path = output_dir / GUIDED_WRITE_RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    receipt = {"revision": revision, "request_sha256": guided_write_sha256(project_id, action, arguments)}
    path.write_text(json.dumps(receipt), encoding="utf-8")
