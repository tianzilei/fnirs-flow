"""Read delimited input without silently overwriting duplicate columns."""

from __future__ import annotations

import csv
import math
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any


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
        rows = []
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"unexpected number of fields on line {reader.line_num}: {path}")
            rows.append(row)
        return rows


def inclusion_flag(value: object) -> bool:
    """Read eligibility flags without converting decimal spellings through binary float."""
    text = str(value).strip().casefold()
    if text in {"true", "yes", "y"}:
        return True
    try:
        numeric = Decimal(text)
    except InvalidOperation:
        return False
    if not numeric.is_finite() or numeric not in (0, 1):
        raise ValueError("Numeric eligibility flags must be zero or one")
    return bool(numeric)


def numeric_cell(value: Any) -> float:
    """Convert a real field without turning nonzero input into zero.

    Callers apply their own missing-value and nonfinite policies. Python's
    numeric literal separators are not valid digits in data tables.
    """
    if isinstance(value, bool) or "_" in str(value):
        raise ValueError("Expected a numeric field without separators or booleans")
    try:
        parsed = float(value)
        if parsed == 0 and not Decimal(str(value)).is_zero():
            raise ValueError("Numeric field underflows floating point range")
    except (InvalidOperation, TypeError, OverflowError) as exc:
        raise ValueError("Invalid numeric field") from exc
    return parsed


def exact_count(text: str, *, minimum: int) -> int:
    """Accept integer-valued scientific notation, never a rounded fraction."""
    value = numeric_cell(text)
    if not value.is_integer() or value < minimum or Decimal(text) != value:
        raise ValueError("Invalid integer count")
    return int(value)


def parse_finite_float(value: str, *, nonfinite_message: str) -> float:
    parsed = numeric_cell(value)
    if not math.isfinite(parsed):
        raise ValueError(nonfinite_message)
    return parsed
