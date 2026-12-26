"""Resolve content-pinned project arrays only at the execution boundary."""

from __future__ import annotations

import json
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from math import prod
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.execution.project_inputs import array_reference
from fnirs_flow.flow.research_parameters import STRUCTURED, typed_parameters

_MAX_BYTES = 512 * 1024**2


def _finite_number(token: str) -> float:
    value = float(token)
    if not np.isfinite(value) or (value == 0 and Decimal(token)):
        raise ValueError("Use finite JSON numbers within the supported range.")
    return value


def load_research_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    params = typed_parameters(parameters)
    project = params.get("_project_dir")
    remaining = _MAX_BYTES

    def resolve(value):
        nonlocal remaining
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if not isinstance(value, dict):
            return value
        if "array_file" not in value:
            return {key: resolve(item) for key, item in value.items()}
        if not project:
            raise ValueError("array_file requires a project-relative path.")
        path, digest = array_reference(Path(project).resolve(strict=True), value)
        if path.stat().st_size > remaining:
            raise ValueError("Research inputs exceed the 512 MiB limit per operation.")
        data = path.read_bytes()
        remaining -= len(data)
        if remaining < 0 or sha256(data).hexdigest() != digest:
            raise ValueError("array_file SHA-256 mismatch. Check the source before changing the digest.")
        if path.suffix == ".json":
            obj = json.loads(data, parse_float=_finite_number, parse_constant=_finite_number)
            if not isinstance(obj, (dict, list)):
                raise ValueError("Expected a JSON array or object.")
            return obj
        # Validate the declared payload size before allocating from a file header.
        stream = BytesIO(data)
        version = np.lib.format.read_magic(stream)
        if version == (1, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_1_0(stream)
        elif version == (2, 0):
            shape, fortran, dtype = np.lib.format.read_array_header_2_0(stream)
        else:
            raise ValueError("Expected a numeric NumPy array in NPY format 1 or 2.")
        if (
            dtype.kind not in "biuf"
            or any(n < 0 for n in shape)
            or prod(shape) * dtype.itemsize != len(data) - stream.tell()
        ):
            raise ValueError("Expected a complete numeric or Boolean .npy payload.")
        array = np.frombuffer(data, dtype=dtype, offset=stream.tell()).reshape(shape, order="F" if fortran else "C")
        if not np.isfinite(array).all():
            raise ValueError("Use a finite numeric or Boolean .npy array.")
        return array

    for key in params.keys() & STRUCTURED:
        params[key] = resolve(params[key])
    return params
