"""Route run-scope operations to backend-specific Python processes."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np

from fnirs_flow.adapters.backend_worker_profiles import BackendWorkerProfile
from fnirs_flow.execution.artifacts import ArtifactRecord
from fnirs_flow.execution.preprocessing_cache import CacheStep

_PROTOCOL = 1
_BOOTSTRAP = (
    "import runpy, sys; "
    "sys.path.insert(0, sys.argv.pop(1)); "
    "runpy.run_module('fnirs_flow.execution.backend_worker', run_name='__main__')"
)


@dataclass(frozen=True, eq=False)
class WorkerValue:
    """Reference to a backend-native object held in one worker's memory."""

    backend_id: str
    token: int
    type_name: str
    preview: Any = None


def encode_value(value: Any, reference: Callable[[Any], WorkerValue] | None = None) -> Any:
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return {"float": value.hex()}
    if isinstance(value, Path):
        return {"path": str(value)}
    if isinstance(value, dict):
        return {"mapping": [[encode_value(k, reference), encode_value(v, reference)] for k, v in value.items()]}
    if isinstance(value, (list, tuple)):
        kind = "tuple" if isinstance(value, tuple) else "list"
        return {kind: [encode_value(item, reference) for item in value]}
    if isinstance(value, (np.ndarray, np.generic)):
        array = np.asarray(value)
        if not array.dtype.hasobject and array.dtype.fields is None:
            return {
                "array": base64.b64encode(array.tobytes()).decode("ascii"),
                "dtype": array.dtype.str,
                "shape": list(array.shape),
                "scalar": isinstance(value, np.generic),
            }
    if isinstance(value, WorkerValue):
        return {"reference": {
            "backend_id": value.backend_id, "token": value.token, "type_name": value.type_name,
        }}
    if reference is not None:
        return {"reference": asdict(reference(value))}
    raise TypeError(f"BACKEND_WORKER_INPUT_UNSUPPORTED: {type(value).__name__} has no portable representation")


def decode_value(value: Any, resolve: Callable[[WorkerValue], Any] | None = None) -> Any:
    if not isinstance(value, dict):
        return value
    if "float" in value:
        return float.fromhex(value["float"])
    if "path" in value:
        return Path(value["path"])
    if "mapping" in value:
        return {decode_value(k, resolve): decode_value(v, resolve) for k, v in value["mapping"]}
    if "tuple" in value:
        return tuple(decode_value(item, resolve) for item in value["tuple"])
    if "list" in value:
        return [decode_value(item, resolve) for item in value["list"]]
    if "array" in value:
        array = np.frombuffer(base64.b64decode(value["array"], validate=True), dtype=value["dtype"]).copy()
        array = array.reshape(value["shape"])
        return array[()] if value["scalar"] else array
    if "reference" in value:
        reference = WorkerValue(**value["reference"])
        return reference if resolve is None else resolve(reference)
    raise ValueError("Invalid backend worker value")


def write_envelope(path: Path, envelope: dict[str, Any]) -> None:
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps({"protocol": _PROTOCOL, **envelope}, allow_nan=False), encoding="utf-8")
    pending.replace(path)


def read_envelope(path: Path) -> dict[str, Any]:
    envelope = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(envelope, dict) or envelope.pop("protocol", None) != _PROTOCOL:
        raise ValueError("Unsupported backend worker protocol")
    return envelope


class GLMInputDataError(ValueError):
    def __init__(self, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.details = details


class BackendWorker:
    def __init__(
        self,
        profile: BackendWorkerProfile,
        directory: Path,
        adapter_args: dict[str, Any],
        check_cancelled: Callable[[], None],
        threads: int,
    ) -> None:
        self.profile = profile
        self.backend_id = profile.backend_id
        self.directory = directory
        self.check_cancelled = check_cancelled
        self.records: list[ArtifactRecord] = []
        self.versions: dict[str, str] = {}
        self.method_settings: dict[str, Any] = {}
        self.warnings: list[str] = []
        self._values: dict[int, WorkerValue] = {}
        self._sequence = 0
        self._log = directory / "worker.log"
        write_envelope(directory / "init.json", {
            "backend": self.backend_id, "adapter_args": encode_value(adapter_args), "threads": threads,
        })
        env = {**os.environ, **dict.fromkeys(
            ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"), str(threads),
        )}
        package_root = Path(__file__).resolve().parents[2]
        with self._log.open("wb") as log:
            self.process = subprocess.Popen(
                [str(profile.python), "-I", "-c", _BOOTSTRAP, str(package_root), str(directory)],
                stdin=subprocess.PIPE, stdout=log, stderr=log, env=env,
            )

    def close(self) -> None:
        if self.process.stdin is not None:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def _resolve(self, value: WorkerValue) -> WorkerValue:
        # Preserve object identity for DAG joins and pass-through operations.
        return self._values.setdefault(value.token, value)

    def execute(
        self,
        operation: str,
        raw: Any,
        parameters: dict[str, Any],
        cache: CacheStep | None = None,
    ) -> Any:
        assert self.process.stdin is not None
        self.check_cancelled()
        self._sequence += 1
        sequence = self._sequence
        write_envelope(self.directory / "request.json", {
            "sequence": sequence, "backend": self.backend_id, "operation": operation,
            "raw": encode_value(raw), "parameters": encode_value(parameters),
            "cache": encode_value(asdict(cache)) if cache else None,
        })
        self.process.stdin.write(b"run\n")
        self.process.stdin.flush()
        deadline = time.monotonic() + self.profile.timeout
        response_file = self.directory / "response.json"
        while not response_file.is_file():
            self.check_cancelled()
            if self.process.poll() is not None:
                with self._log.open("rb") as stream:
                    stream.seek(max(0, self._log.stat().st_size - 4096))
                    detail = stream.read().decode(errors="replace").strip()
                raise RuntimeError(f"BACKEND_WORKER_EXITED: {self.backend_id}: {detail}")
            if time.monotonic() >= deadline:
                self.close()
                raise TimeoutError(f"Backend worker {self.backend_id} timed out on {operation}")
            time.sleep(0.01)
        response = read_envelope(response_file)
        response_file.unlink()
        if response["sequence"] != sequence or response["backend"] != self.backend_id:
            raise ValueError("Mismatched backend worker response")
        for item in response["artifacts"]:
            record = ArtifactRecord.model_validate(item)
            self.records.append(record.model_copy(update={"artifact_id": f"{self.backend_id}-{record.artifact_id}"}))
        self.warnings = response["warnings"]
        self.versions = response.get("versions", {})
        self.method_settings = response.get("method_settings", {})
        if cache is not None:
            cache.status = response.get("cache", {}).get("status", "bypass")
            cache.key = response.get("cache", {}).get("key", "")
        if error := response.get("error"):
            kind, message = error["type"], error["message"]
            if kind == "GLMInputDataError":
                raise GLMInputDataError(message, error.get("details", {}))
            error_class = {
                "ValueError": ValueError, "TypeError": TypeError, "ImportError": ImportError,
                "OSError": OSError, "TimeoutError": TimeoutError,
            }.get(kind, RuntimeError)
            raise error_class(message)
        return decode_value(response["result"], self._resolve)


class BackendWorkerRouter:
    """Create one process per configured backend used by a recording."""

    def __init__(
        self,
        profiles: dict[str, BackendWorkerProfile],
        lifecycle: ExitStack,
        adapter_args: dict[str, Any],
        check_cancelled: Callable[[], None],
        threads: int,
    ) -> None:
        self.profiles = profiles
        self._lifecycle = lifecycle
        self._adapter_args = adapter_args
        self._check_cancelled = check_cancelled
        self._threads = threads
        self._workers: dict[str, BackendWorker] = {}

    def get(self, backend_id: str) -> BackendWorker | None:
        profile = self.profiles.get(backend_id)
        if profile is None:
            return None
        if backend_id not in self._workers:
            args = dict(self._adapter_args)
            args["outdir"] = args["outdir"].resolve() / "backend_workers" / backend_id
            directory = Path(self._lifecycle.enter_context(TemporaryDirectory(prefix="fnirs-backend-")))
            worker = BackendWorker(profile, directory, args, self._check_cancelled, self._threads)
            self._lifecycle.callback(worker.close)
            self._workers[backend_id] = worker
        return self._workers[backend_id]
