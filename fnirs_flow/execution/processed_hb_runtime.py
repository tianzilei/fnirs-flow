"""Environment and failure-classification helpers for the processed-Hb branch."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np

from fnirs_flow.infrastructure.portability import is_absolute_local_path


def _task_mark_observation(recording: Any, onset_s: float) -> str:
    if recording.task_values is None and recording.mark_values is None:
        return "unavailable"
    index = int(np.argmin(np.abs(recording.native_timestamps_s - onset_s)))
    observed = []
    for name, values in (("task", recording.task_values), ("mark", recording.mark_values)):
        if values is None:
            continue
        value = str(values[index]).strip()
        observed.append(f"{name}={value or '<blank>'}")
    return ";".join(observed)


def _git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            check=True,
            text=True,
            timeout=2,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _portable_execution_command(arguments: list[str] | None = None) -> str:
    """Retain every CLI argument while redacting machine-specific absolute roots."""
    portable = []
    for argument in arguments if arguments is not None else sys.argv:
        prefix, separator, value = argument.partition("=") if argument.startswith("-") else ("", "", argument)
        if is_absolute_local_path(value):
            basename = PurePosixPath(value.replace("\\", "/")).name
            value = f"<absolute>/{basename}"
        portable.append(f"{prefix}{separator}{value}")
    return subprocess.list2cmdline(portable)


def _failure_stage(reason: str, *, parser_completed: bool) -> str:
    if not parser_completed:
        return "parser"
    if reason.startswith(("TIME_", "SAMPLING_", "DUPLICATE_TIMESTAMP", "INTERPOLATION_")):
        return "timestamp"
    if reason.startswith(("HBT_", "ALL_ZERO", "NONFINITE_", "HBO_HBR_")):
        return "signal"
    if reason.startswith(("EVENT_", "DUPLICATE_WINDOW", "INSUFFICIENT_EVENTS")):
        return "event"
    if reason.startswith(("DESIGN_", "CONDITION_", "INSUFFICIENT_RESIDUAL")):
        return "design"
    if reason.startswith("COVARIANCE_"):
        return "covariance"
    if reason.startswith("CONTRAST_"):
        return "contrast"
    return "solver"
