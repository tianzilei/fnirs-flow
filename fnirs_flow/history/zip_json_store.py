"""ZIP-workspace JSON HistoryStore implementation.

Reads and writes history objects as JSON files under the managed workspace's
``history/`` directory.  Objects are sharded by the first two hex characters
of their content-addressed ID to avoid single-directory file count issues.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from fnirs_flow.history.canonical import compute_commit_id, compute_object_id
from fnirs_flow.history.errors import (
    BranchHeadConflict,
    CommitNotFound,
    HistoryHashMismatch,
    HistoryNotInitialized,
    HistoryObjectMissing,
)
from fnirs_flow.history.models import (
    CommitLogEntry,
    DesignCommit,
    DesignObject,
    HistoryState,
)
from fnirs_flow.infrastructure.concurrency import try_open_file_lock

_HISTORY_DIR = "history"
_STATE_FILE = "state.json"
_OBJECTS_DIR = "objects"
_COMMITS_DIR = "commits"
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _validated_id(value: str, *, label: str) -> str:
    """Reject IDs that could escape the history directory when joined as a path."""
    text = str(value)
    if not _SAFE_ID.fullmatch(text) or text in {".", ".."}:
        raise ValueError(f"invalid {label}: {value!r}")
    return text


class ZipJsonHistoryStore:
    """Store that persists history as JSON files inside a workspace directory."""

    def __init__(self, workspace: Path) -> None:
        self._root = Path(workspace) / _HISTORY_DIR

    # -- directory helpers --

    def _state_path(self) -> Path:
        return self._root / _STATE_FILE

    def _object_path(self, object_id: str) -> Path:
        object_id = _validated_id(object_id, label="object_id")
        return self._root / _OBJECTS_DIR / object_id[:2] / f"{object_id[2:]}.json"

    def _commit_path(self, commit_id: str) -> Path:
        commit_id = _validated_id(commit_id, label="commit_id")
        return self._root / _COMMITS_DIR / commit_id[:2] / f"{commit_id[2:]}.json"

    @staticmethod
    def _write_json(path: Path, data: dict[str, Any]) -> None:
        """Write JSON atomically so readers never observe a partial document."""
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=2, ensure_ascii=False)
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
            raise

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    # -- HistoryStore interface --

    def is_initialized(self) -> bool:
        return self._state_path().is_file()

    def initialize(self, state: HistoryState) -> None:
        self._write_json(self._state_path(), state.model_dump())

    def get_state(self) -> HistoryState:
        path = self._state_path()
        if not path.is_file():
            raise HistoryNotInitialized("History has not been initialized")
        return HistoryState.model_validate(self._read_json(path))

    def save_state(self, state: HistoryState) -> None:
        lease_path = self._root.parent / ".locks" / "design-history-state.lease"
        lease = try_open_file_lock(lease_path)
        if lease is None:
            raise BranchHeadConflict("History state is being updated; reload before saving")
        with lease:
            current = self.get_state()
            if current.revision != state.revision:
                raise BranchHeadConflict("History state changed concurrently; reload before saving")
            updated = state.model_copy(update={"revision": current.revision + 1})
            self._write_json(self._state_path(), updated.model_dump())

    def get_object(self, object_id: str) -> DesignObject:
        path = self._object_path(object_id)
        if not path.is_file():
            raise HistoryObjectMissing(f"Object not found: {object_id}")
        stored = self._read_json(path)
        if compute_object_id(stored) != object_id:
            raise HistoryHashMismatch(f"Object {object_id} content does not match its hash")
        return DesignObject.model_validate(stored)

    def put_object(self, obj: DesignObject, object_id: str) -> None:
        path = self._object_path(object_id)
        if path.is_file():
            stored = self._read_json(path)
            if compute_object_id(stored) != object_id:
                raise HistoryHashMismatch(
                    f"Stored object {object_id} does not match its content hash; refusing to reuse it"
                )
            return  # content-addressed; identical content is idempotent
        self._write_json(path, obj.model_dump())

    def has_object(self, object_id: str) -> bool:
        return self._object_path(object_id).is_file()

    def get_commit(self, commit_id: str) -> DesignCommit:
        path = self._commit_path(commit_id)
        if not path.is_file():
            raise CommitNotFound(f"Commit not found: {commit_id}")
        stored = self._read_json(path)
        payload = {key: value for key, value in stored.items() if key != "commit_id"}
        if stored.get("commit_id") != commit_id or compute_commit_id(payload) != commit_id:
            raise HistoryHashMismatch(f"Commit {commit_id} content does not match its hash")
        return DesignCommit.model_validate(stored)

    def put_commit(self, commit: DesignCommit, commit_id: str) -> None:
        path = self._commit_path(commit_id)
        if path.is_file():
            self.get_commit(commit_id)
            return  # content-addressed; idempotent
        self._write_json(path, commit.model_dump())

    def has_commit(self, commit_id: str) -> bool:
        return self._commit_path(commit_id).is_file()

    def list_commits(
        self,
        branch: str | None = None,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[CommitLogEntry]:
        state = self.get_state()
        if branch is not None:
            start_id = state.refs.heads.get(branch)
            if start_id is None:
                return []
        else:
            start_id = state.head.commit_id
        if not start_id:
            return []
        entries: list[CommitLogEntry] = []
        visited: set[str] = set()
        queue = [start_id]
        skipped = 0
        while queue and len(entries) < limit:
            cid = queue.pop(0)
            if cid in visited:
                continue
            visited.add(cid)
            try:
                commit = self.get_commit(cid)
            except CommitNotFound:
                break
            if skipped < offset:
                skipped += 1
            else:
                entries.append(
                    CommitLogEntry(
                        commit_id=commit.commit_id,
                        parents=commit.parents,
                        semantic_flow_hash=commit.semantic_flow_hash,
                        message=commit.message,
                        author=commit.author,
                        created_at=commit.created_at,
                        reason=commit.reason,
                    )
                )
            queue.extend(commit.parents)
        return entries
