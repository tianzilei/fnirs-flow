"""Publish and check the methods report belonging to a compiled analysis."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from fnirs_flow.infrastructure.filesystem import sha256_file

METHODS_FILE = "derivatives/reports/methods.txt"
PROCESSED_METHODS_FILE = "derivatives/processed_hb_first_level/methods.txt"
PROCESSED_MANIFEST = "derivatives/processed_hb_first_level/analysis_manifest.json"
REPORT_MEMBERS = {METHODS_FILE, PROCESSED_METHODS_FILE}


def plan_digest(compiled: Path) -> str:
    inputs = {name: sha256_file(compiled / name)
              for name in ("execution_dag.json", "plan.json", "data_manifest.json", "processed_hb_preset.json")
              if (compiled / name).is_file()
              and not (name == "plan.json" and _read(compiled / name) == {})
              and not (name == "execution_dag.json" and _read(compiled / name) == {"atoms": []})}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()


def atomic_text(destination: Path, text: str) -> None:
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(text.encode("utf-8"))
            temp.close()
            staged.replace(destination)
        finally:
            staged.unlink(missing_ok=True)


def publish_methods(path: Path, compiled: Path, write: Callable[[], None]) -> dict[str, Any]:
    """Keep publication failures separate from the scientific result."""
    receipt: dict[str, Any] = {"status": "failed", "version": 1}
    try:
        if path.parent.is_symlink() or path.parent.parent.is_symlink():
            raise ValueError("Invalid report directory")
        receipt["plan_sha256"] = plan_digest(compiled)
        write()
        receipt.update(sha256=sha256_file(path), status="published")
    except Exception as exc:
        # Optional reporting must not prevent execution logs and tables from being committed.
        receipt["error"] = type(exc).__name__
        logging.getLogger(__name__).warning("Could not publish methods.txt (%s)", receipt["error"])
        with suppress(OSError):
            if not path.parent.is_symlink() and not path.parent.parent.is_symlink():
                path.unlink(missing_ok=True)
    return receipt


def _read(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        return {}
    data = json.loads(path.read_bytes())
    return data if isinstance(data, dict) else {}


def saved_methods_file(
    outdir: Path, *, run_id: str | None = None, exclude: Callable[[str, int], bool] | None = None,
) -> Path | None:
    """Verify the original receipt before showing or repackaging recorded text."""
    compiled = outdir / "compiled" if (outdir / "compiled").is_dir() else outdir
    logs = outdir / "logs" if (outdir / "logs").is_dir() else outdir
    data = _read(compiled / "data_manifest.json")
    processed = (data.get("data_branch") == "vendor_processed_hb" if (compiled / "data_manifest.json").is_file() else
                 (outdir / PROCESSED_METHODS_FILE).is_file() and not (outdir / METHODS_FILE).is_file())
    member = PROCESSED_METHODS_FILE if processed else METHODS_FILE
    path = outdir / member
    summary = _read(logs / "execution_summary.json")
    manifest = _read(logs / "artifact_manifest.json")
    analysis = _read(outdir / PROCESSED_MANIFEST) if processed else {}
    receipt = (analysis if processed else summary).get("methods", {})
    ids = {value for value in (run_id, summary.get("attempt_id"), manifest.get("run_id")) if value}
    if len(ids) > 1:
        raise ValueError("The methods report and execution refer to different attempts.")
    # Imported ZIPs have a flat, portable copy of the plan, with local paths rewritten.
    if (compiled != outdir or logs != outdir) and receipt.get("plan_sha256"):
        if receipt["plan_sha256"] != plan_digest(compiled):
            raise ValueError("The compiled plan changed after execution. Run it again before exporting results.")
    if receipt.get("status") == "failed":
        return None
    digests = [item.get("sha256") for item in manifest.get("artifacts", [])
               if item.get("uri") == f"project://outputs/{member}"]
    hashes = analysis.get("output_artifact_sha256", {})
    if "methods.txt" in hashes:
        digests.append(hashes["methods.txt"])
    if receipt.get("status") == "published":
        digests.append(receipt.get("sha256"))
    exists = path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(outdir.resolve())
    if exclude and (exists or digests) and exclude(member, path.stat().st_size if exists else 0):
        return None
    if digests:
        if not exists or set(digests) != {sha256_file(path)}:
            raise ValueError("Registered methods.txt is missing or its checksum does not match this execution.")
    elif summary or manifest or analysis or run_id:
        return None
    return path if exists else None


def has_execution(outdir: Path) -> bool:
    return any((outdir / name).is_file() for name in (
        "logs/execution_summary.json", "execution_summary.json", "logs/artifact_manifest.json",
        PROCESSED_MANIFEST,
    )) or bool(_read(outdir / "artifact_manifest.json").get("run_id"))


def publish_processed_methods(
    manifest: dict[str, Any], rows: dict[str, Any], preset: dict[str, Any], compiled: Path,
    derivatives: Path, paths: dict[str, Path],
) -> Path:
    from fnirs_flow.reporting.processed_methods import processed_methods

    report = derivatives / "methods.txt"
    manifest["methods"] = publish_methods(
        report, compiled, lambda: atomic_text(report, processed_methods(manifest, rows, preset)),
    )
    if manifest["methods"]["status"] == "published":
        paths["methods"] = report
    return report
