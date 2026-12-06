"""Explicit Python environment bindings for scientific backend workers."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from fnirs_flow.settings import Settings

_METADATA_PROBE = """
import importlib.metadata
import importlib.util
import json
import sys

packages = {}
for distribution, module in json.loads(sys.argv[1]):
    try:
        version = importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        version = None
    packages[distribution] = [version, importlib.util.find_spec(module) is not None]
print(json.dumps({"prefix": sys.prefix, "python": sys.version.split()[0], "packages": packages}))
"""


@dataclass(frozen=True)
class BackendWorkerProfile:
    backend_id: str
    python: Path
    timeout: int = 600

    @property
    def environment(self) -> Path:
        # A venv executable commonly symlinks the base Python binary.
        return self.python.parent.resolve()

    def inspect(self, packages: Iterable[tuple[str, str]]) -> dict[str, Any]:
        """Read package metadata inside the target Python without loading backends."""
        argv = [str(self.python), "-I", "-c", _METADATA_PROBE, json.dumps(sorted(set(packages)))]
        try:
            result = subprocess.run(argv, capture_output=True, text=True, check=True, timeout=min(self.timeout, 15))
            return cast(dict[str, Any], json.loads(result.stdout))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ValueError(f"BACKEND_WORKER_UNAVAILABLE: cannot inspect {self.backend_id} at {self.python}") from exc


def worker_profiles(settings: Settings) -> dict[str, BackendWorkerProfile]:
    paths = {"cedalion": settings.backend_python_cedalion, "mne_nirs": settings.backend_python_mne_nirs}
    return {
        backend: BackendWorkerProfile(backend, path.expanduser().absolute(), settings.backend_worker_timeout)
        for backend, path in paths.items() if path is not None
    }


def is_interpreter(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)
