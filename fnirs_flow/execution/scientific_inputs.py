"""Shared observation binding and value conversion for scientific handlers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.execution.operation_contracts import OperationContext, resolve_observations


@dataclass
class ScientificInputs:
    operation_id: str
    context: OperationContext
    observations: Any
    parameters: dict[str, Any]
    inputs: dict[str, Any]

    @classmethod
    def bind(cls, operation_id: str, context: OperationContext) -> ScientificInputs:
        p = {k: v for k, v in context.parameters.items() if not k.startswith("_")}
        raw = resolve_observations(context)
        inputs = context.parameters.get("_inputs", {})
        p.update({key: inputs[port] for key, port in {"X": "features", "y": "labels", "groups": "groups"}.items()
                  if port in inputs})
        return cls(operation_id, context, raw, p, inputs)


def _array(value: Any) -> np.ndarray:
    if isinstance(value, dict) and "parcels" in value and "haemoglobin" in value:
        value = value["haemoglobin"]
    if isinstance(value, dict) and "node_names" in value and "connectivity_matrix" in value:
        value = value["connectivity_matrix"]
    if hasattr(value, "get_data"):
        return np.asarray(value.get_data(), dtype=float)
    if hasattr(value, "values"):
        return np.asarray(value.values, dtype=float)
    return np.asarray(value, dtype=float)


def _replace_raw(raw: Any, data: np.ndarray) -> Any:
    if not hasattr(raw, "info") or not hasattr(raw, "ch_names"):
        return data
    result = raw.copy().load_data()
    if data.shape != (len(raw.ch_names), raw.n_times):
        raise ValueError("A signal transformation must preserve channel and sample identity.")
    result._data[...] = data
    return result


def _read_table(value: Any) -> Any:
    if hasattr(value, "columns"):
        return value
    import pandas as pd

    if isinstance(value, list):
        if not all(isinstance(row, dict) for row in value):
            raise ValueError("Table observations must be records with named columns.")
        return pd.DataFrame.from_records(value)
    import csv

    from fnirs_flow.data.tabular import read_delimited_rows

    path = Path(value)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        header = stream.readline()
    try:
        separator = csv.Sniffer().sniff(header, delimiters=",\t;| ").delimiter
    except csv.Error as exc:
        raise ValueError("Cannot identify the scientific table delimiter.") from exc
    # Keep factor and subject spellings intact. Response and event columns
    # are converted to finite numbers by the corresponding handler.
    rows = read_delimited_rows(path, delimiter=separator)
    return pd.DataFrame.from_records(rows, columns=next(csv.reader([header], delimiter=separator))).replace("", np.nan)
