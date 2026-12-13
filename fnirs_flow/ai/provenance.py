"""Portable identifiers for prompts and the inputs supplied to them."""

import json
from hashlib import sha256
from typing import Any


def input_digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def prompt_identity(prompt_id: str, prompt: str) -> dict[str, str]:
    return {"prompt_id": prompt_id, "prompt_sha256": sha256(prompt.encode()).hexdigest()}
