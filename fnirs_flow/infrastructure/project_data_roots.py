"""Machine-local project data root persistence."""

from __future__ import annotations

import json
from pathlib import Path

from fnirs_flow.infrastructure.concurrency import get_lock_registry


class ProjectDataRootStore:
    """Persist local data roots outside portable project bundles."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = Path(base_dir)
        self._roots_file = self._base_dir / "project_data_roots.json"

    def _load(self) -> dict[str, str]:
        try:
            data = json.loads(self._roots_file.read_text(encoding="utf-8"))
            roots = data.get("roots", {}) if isinstance(data, dict) else {}
            if isinstance(roots, dict):
                return {key: value for key, value in roots.items() if isinstance(value, str) and value.strip()}
        except (json.JSONDecodeError, OSError):
            pass
        return {}

    def set(self, project_id: str, data_root: str) -> None:
        registry = get_lock_registry(self._base_dir / ".locks")
        with registry.write_lock("project-data-roots", "save_data_root"):
            roots = self._load()
            clean_root = data_root.strip()
            if clean_root:
                roots[project_id] = clean_root
            else:
                roots.pop(project_id, None)
            temporary = self._roots_file.with_suffix(".tmp")
            temporary.write_text(json.dumps({"version": "1.0.0", "roots": roots}, indent=2), encoding="utf-8")
            temporary.replace(self._roots_file)

    def get(self, project_id: str) -> str:
        return self._load().get(project_id, "")
