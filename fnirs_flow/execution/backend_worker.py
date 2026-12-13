"""Entry point for the backend worker file/JSON protocol."""

from __future__ import annotations

import sys
import warnings
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from fnirs_flow.adapters.backend_registry import get_registry
from fnirs_flow.execution.artifact_writer import _scientific_json_value
from fnirs_flow.execution.backend_worker_router import (
    WorkerValue,
    decode_value,
    encode_value,
    read_envelope,
    write_envelope,
)
from fnirs_flow.execution.builtin_handlers import read_recording
from fnirs_flow.execution.concurrency import native_thread_limit
from fnirs_flow.execution.method_details import method_details, provenance_offset
from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.infrastructure.preprocessing_cache import CacheStep, SourceFingerprint


def serve(directory: Path) -> None:
    settings = read_envelope(directory / "init.json")
    backend = settings["backend"]
    args = decode_value(settings["adapter_args"])
    service = ExecutionService()
    adapter: Any = None
    objects: dict[int, Any] = {}

    def reference(value: Any) -> WorkerValue:
        token = id(value)
        objects[token] = value
        preview = _scientific_json_value(value)
        return WorkerValue(backend, token, type(value).__name__, None if preview is value else preview)

    def resolve(value: WorkerValue) -> Any:
        if value.backend_id != backend or value.token not in objects:
            raise ValueError(
                f"BACKEND_WORKER_HANDOFF_UNSUPPORTED: {value.type_name} belongs to {value.backend_id}; "
                f"select a portable intermediate before running {backend}"
            )
        return objects[value.token]

    for command in sys.stdin:
        if command != "run\n":
            raise ValueError("Invalid backend worker command")
        request = read_envelope(directory / "request.json")
        if request["backend"] != backend:
            raise ValueError("Backend worker request addressed to the wrong backend")
        response: dict[str, Any] = {"sequence": request["sequence"], "backend": backend}
        offset = len(adapter.artifacts.all()) if adapter is not None else 0
        cache = None
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RuntimeWarning)
            try:
                if adapter is None:
                    adapter = service._create_backend_adapter(get_registry(), backend, **args)
                raw = decode_value(request["raw"], resolve)
                parameters = decode_value(request["parameters"], resolve)
                if request["cache"] is not None:
                    cache_args = decode_value(request["cache"])
                    source = SourceFingerprint(**cache_args.pop("source"))
                    cache = CacheStep(source=source, **cache_args)
                operation = request["operation"]
                start = provenance_offset(adapter)
                with native_thread_limit(settings["threads"]), (cache.activate() if cache else nullcontext()):
                    if operation == "read_run":
                        result = read_recording(adapter, raw, parameters)
                    else:
                        result = service.dispatcher.execute(
                            operation, OperationContext(adapter, raw, parameters, service)
                        )
                response["result"] = encode_value(result, reference)
                response["method_settings"] = method_details(adapter, start, operation, result, parameters)
            except Exception as exc:
                response["error"] = {"type": type(exc).__name__, "message": str(exc)}
                if type(exc).__name__ == "GLMInputDataError":
                    response["error"]["details"] = getattr(exc, "details", {})
        response["artifacts"] = (
            [record.model_dump(mode="json") for record in adapter.artifacts.all()[offset:]] if adapter else []
        )
        response["warnings"] = [f"{item.category.__name__}: {item.message}" for item in caught]
        response["versions"] = adapter.versions if adapter is not None else {}
        if cache is not None:
            response["cache"] = cache.provenance()
        write_envelope(directory / "response.json", response)


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
