"""Run a fixed scientific MATLAB/Octave script in a private directory."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


def trusted_spm_root(configured, project: Path) -> Path:
    installed = os.environ.get("FNIRS_SPM_ROOT")
    if not installed:
        raise ValueError("Set FNIRS_SPM_ROOT on the execution host to a trusted local SPM installation.")
    root = Path(installed).expanduser().resolve()
    if configured and (not isinstance(configured, str) or (project / Path(configured).expanduser()).resolve() != root):
        raise ValueError("The Flow's spm_path must match the FNIRS_SPM_ROOT configured by the execution host.")
    return root


def run_spm_script(directory: Path, script: str, variables: dict[str, str], *, seconds: int) -> str:
    (directory / "run_reference.m").write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env.pop("OCTAVE_PATH", None)
    env.pop("MATLABPATH", None)
    env.update(variables)
    env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    matlab = os.environ.get("FNIRS_MATLAB")
    octave = os.environ.get("FNIRS_OCTAVE")
    if not matlab and not octave:
        matlab = shutil.which("matlab")
        octave = shutil.which("octave-cli") or shutil.which("octave")
    if matlab:
        command = [matlab, "-batch", "run_reference"]
    elif octave:
        command = [octave, "--no-init-file", "--no-site-file", "--no-gui", "--quiet", "run_reference.m"]
    else:
        raise RuntimeError("Install MATLAB or GNU Octave and configure FNIRS_MATLAB or FNIRS_OCTAVE.")
    try:
        run = subprocess.run(
            command, cwd=directory, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=seconds, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"The SPM backend exceeded its {seconds}-second execution limit.") from exc
    if run.returncode:
        error = (run.stderr.strip() or run.stdout.strip())[-2400:]
        raise RuntimeError(f"The SPM backend failed ({run.returncode}). {error}")
    return run.stdout
