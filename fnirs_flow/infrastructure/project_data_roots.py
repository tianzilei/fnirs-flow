"""Machine-local project data root persistence."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from fnirs_flow.infrastructure.filesystem import atomic_write_text

logger = logging.getLogger(__name__)


class ProjectDataRootStore:
    """Persist local data roots outside portable project bundles."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = Path(base_dir)
        self._roots_file = self._base_dir / "project_data_roots.json"
        self._roots: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self._roots_file.exists():
            return
        try:
            raw = self._roots_file.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("Cannot read project data roots from %s: %s", self._roots_file, exc)
            return
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("Ignoring corrupt project data roots file %s: %s", self._roots_file, exc)
            return
        if not isinstance(data, dict):
            logger.warning("Ignoring project data roots file with a non-object 'roots' value: %s", self._roots_file)
            return
        roots = data.get("roots", {})
        if not isinstance(roots, dict):
            logger.warning("Ignoring project data roots file with a non-object 'roots' value: %s", self._roots_file)
            return
        self._roots = {str(key): str(value) for key, value in roots.items()}

    def _save(self) -> None:
        atomic_write_text(
            self._roots_file,
            json.dumps({"version": "1.0.0", "roots": self._roots}, indent=2),
        )

    def set(self, project_id: str, data_root: str) -> None:
        clean_root = data_root.strip()
        if clean_root:
            self._roots[project_id] = clean_root
        else:
            self._roots.pop(project_id, None)
        self._save()

    def get(self, project_id: str) -> str:
        return self._roots.get(project_id, "")
