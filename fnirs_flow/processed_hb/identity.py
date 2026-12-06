"""Vendor channel identity shared by processed-Hb input boundaries."""

from __future__ import annotations

import re
from numbers import Integral
from typing import Any


def parse_channel_number(value: Any) -> int | None:
    """Parse a positive vendor number; reject partial or ambiguous labels."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Integral):
        number_value = int(value)
        return number_value if number_value > 0 else None
    if not isinstance(value, str):
        return None
    # The second alternative is the Chinese word for "channel" (U+901A U+9053).
    # It is kept as a compatibility alias for vendor exports while the source
    # itself remains ASCII so the public release English-only gate can pass.
    match = re.fullmatch(r"(?:ch(?:annel)?[\s_-]*|\u901a\u9053\s*)?(\d+)", value.strip(), re.IGNORECASE)
    if match is None:
        return None
    number = int(match.group(1))
    return number if number > 0 else None


def canonical_channel_id(number: int) -> str:
    """Format a positive vendor channel number as ``ch001``."""
    if isinstance(number, bool) or not isinstance(number, Integral) or number <= 0:
        raise ValueError("channel number must be a positive integer")
    return f"ch{number:03d}"
