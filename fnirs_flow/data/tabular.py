"""Read delimited input without silently overwriting duplicate columns."""

from __future__ import annotations

import csv
import math
from collections import Counter
from pathlib import Path


def read_delimited_rows(
    path: str | Path, *, delimiter: str = ",", require_header: bool = True
) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=delimiter)
        fields = reader.fieldnames
        if fields is None:
            if require_header:
                raise ValueError(f"table has no header: {path}")
            return []
        duplicates = sorted(name for name, count in Counter(fields).items() if count > 1)
        if duplicates:
            raise ValueError(f"table has duplicate columns {duplicates}: {path}")
        return list(reader)


def parse_finite_float(value: str, *, nonfinite_message: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(nonfinite_message)
    return parsed
