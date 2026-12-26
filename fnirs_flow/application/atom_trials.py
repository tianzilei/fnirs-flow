"""Run a requested Python Atom test outside the server process and project tree."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from fnirs_flow.application.atom_imports import _validate_template, parse_upload
from fnirs_flow.application.models import AtomImportRequest, AtomTestResult
from fnirs_flow.registry.python_atoms import fingerprint

_BOOTSTRAP = (
    "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); "
    "runpy.run_module('fnirs_flow.execution.atom_trial',run_name='__main__')"
)


def test_python_source(content: str, recording: Path | None, python: Path | None = None) -> AtomTestResult:
    templates, source = parse_upload(AtomImportRequest(filename="atom.py", content=content, python_source=True))
    _validate_template(templates[0])
    assert source is not None
    data = {"content": source, "path": str(recording) if recording else None}
    # Keep environment credentials out of the worker. This is process separation, not a sandbox.
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "HOME", "USERPROFILE", "TEMP", "TMP",
            "TMPDIR", "MPLCONFIGDIR")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    with TemporaryDirectory(prefix="fnirs-atom-") as temp:
        env.update(OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
        try:
            process = subprocess.run(
                [str(python or sys.executable), "-I", "-B", "-c", _BOOTSTRAP, str(Path(__file__).resolve().parents[2])],
                cwd=temp, input=json.dumps(data).encode(), env=env, timeout=40,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Test stopped after 40 seconds.") from exc
        report = Path(temp) / "result.json"
        if process.returncode or not report.is_file() or report.stat().st_size > 100_000:
            raise ValueError("The Python test process ended without a valid report. Check the MNE environment.")
        result = json.loads(report.read_bytes())
        if not isinstance(result, dict):
            raise ValueError("The Python test process ended without a valid report.")
        if "error" in result:
            raise ValueError(result["error"])
        if result.get("sha256") != fingerprint(source):
            raise ValueError("Test report version mismatch.")
        return AtomTestResult.model_validate(result)
