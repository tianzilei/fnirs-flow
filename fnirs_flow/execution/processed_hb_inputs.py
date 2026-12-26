"""Load record-specific window configuration bytes for execution and export."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from fnirs_flow.infrastructure.uri import ProjectURI, resolve_external_data_uri

FROZEN_WINDOW_DIR = "frozen_inputs/windows"


def read_record_window_config(
    uri: str, expected_sha256: str, manifest_dir: Path, data_root: str | Path | None = None,
) -> tuple[bytes, str]:
    """Return the exact bytes and digest of a record's frozen window config."""
    if uri.startswith(f"{FROZEN_WINDOW_DIR}/"):
        candidates = []
        for directory in (manifest_dir, manifest_dir.parent):
            base = directory.resolve()
            resolved = (base / uri).resolve()
            if resolved.is_relative_to(base / FROZEN_WINDOW_DIR):
                candidates.append(resolved)
    elif uri.startswith("external-data://"):
        parsed = ProjectURI(uri)
        assert parsed.dataset_id is not None
        bindings = {parsed.dataset_id: Path(data_root)} if data_root else {}
        bound_path = resolve_external_data_uri(parsed, bindings)
        candidates = [bound_path] if bound_path is not None else []
    else:
        original = Path(uri)
        roots = [manifest_dir, manifest_dir.parent]
        if data_root:
            roots.insert(0, Path(data_root))
        candidates = [root / original for root in roots]
        # Only a recorded checksum can disambiguate a move or a renamed root.
        if expected_sha256:
            candidates.extend([original, *(root / original.name for root in roots)])
    found = False
    for path in dict.fromkeys(candidates):
        if path.is_file():
            found = True
            content = path.read_bytes()
            digest = sha256(content).hexdigest()
            if not expected_sha256 or digest == expected_sha256.lower():
                return content, digest
    if found:
        raise ValueError("Record window-set SHA-256 mismatch")
    raise FileNotFoundError(uri)
