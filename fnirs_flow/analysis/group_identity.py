"""Subject identity validation shared by grouped classification and regression."""

from __future__ import annotations

from typing import Any

import numpy as np


def checked_groups(value: Any, n: int) -> np.ndarray:
    groups = np.asarray(value)
    if groups.ndim != 1 or len(groups) != n or groups.dtype.kind not in "biufUS":
        raise ValueError("Provide one subject/group identifier per observation.")
    if groups.dtype.kind in "iuf" and not np.isfinite(groups).all():
        raise ValueError("Group identifiers must be finite.")
    if groups.dtype.kind in "US":
        strings = groups.astype(str)
        if np.any(np.char.strip(strings) != strings) or np.any(strings == ""):
            raise ValueError("Group identifiers cannot be empty or have surrounding whitespace.")
        if any(not isinstance(v, (str, bytes)) for v in np.asarray(value, dtype=object)):
            raise ValueError("Group identifiers must not mix strings and numeric or missing values.")
    return groups
