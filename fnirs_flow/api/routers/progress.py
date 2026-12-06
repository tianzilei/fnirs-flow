"""Execution progress event cache and Server-Sent Events endpoint."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from starlette.responses import StreamingResponse

router = APIRouter()
_MAX_PROJECTS = 100
_progress_events: dict[str, list[dict]] = {}
_progress_sequences: dict[tuple[str, str], int] = {}
_Cursor = tuple[int, int]


class ProgressBuffer:
    """Bounded, attempt-scoped event buffer owned by an application instance."""

    def __init__(
        self,
        limit: int,
        *,
        events: dict[str, list[dict[str, Any]]] | None = None,
        sequences: dict[tuple[str, str], int] | None = None,
    ) -> None:
        self.limit = max(1, limit)
        self.events = events if events is not None else {}
        self.sequences = sequences if sequences is not None else {}
        self.lock = threading.Lock()
        self._generation = len(self.events)
        self._positions = {
            project_id: (generation, len(project_events))
            for generation, (project_id, project_events) in enumerate(self.events.items(), 1)
        }

    def push(self, project_id: str, event: dict[str, Any]) -> None:
        with self.lock:
            attempt_id = str(event.get("attempt_id", ""))
            sequence_key = (project_id, attempt_id)
            sequence = self.sequences.get(sequence_key, 0) + 1
            self.sequences[sequence_key] = sequence
            enriched = {"project_id": project_id, "attempt_id": attempt_id, "sequence": sequence, **event}
            if project_id not in self.events:
                self._generation += 1
                self._positions[project_id] = (self._generation, 0)
            generation, count = self._positions[project_id]
            self._positions[project_id] = (generation, count + 1)
            self.events.setdefault(project_id, []).append(enriched)
            if len(self.events[project_id]) > self.limit:
                self.events[project_id] = self.events[project_id][-self.limit:]
            if len(self.events) > _MAX_PROJECTS:
                oldest = next(iter(self.events))
                del self.events[oldest]
                del self._positions[oldest]
                for key in [item for item in self.sequences if item[0] == oldest]:
                    del self.sequences[key]

    def read_after(self, project_id: str, cursor: _Cursor | None) -> tuple[_Cursor | None, list[dict[str, Any]]]:
        """Return retained events after the last observed project generation and count."""
        with self.lock:
            project_events = self.events.get(project_id)
            if project_events is None:
                return None, []
            latest = self._positions[project_id]
            if cursor is None or cursor[0] != latest[0]:
                return latest, list(project_events)
            start = max(0, len(project_events) - (latest[1] - cursor[1]))
            return latest, project_events[start:]


_compatibility_buffer = ProgressBuffer(
    1000,
    events=_progress_events,
    sequences=_progress_sequences,
)


def push_progress(project_id: str, event: dict) -> None:
    """Compatibility callback for callers outside an application composition root."""
    _compatibility_buffer.push(project_id, event)


@router.get("/api/projects/{project_id}/progress")
async def progress_stream(project_id: str, request: Request) -> StreamingResponse:
    """Stream cached and future execution progress events."""

    buffer: ProgressBuffer = getattr(request.app.state, "progress_buffer", _compatibility_buffer)

    async def generate() -> AsyncIterator[str]:
        cursor = None
        idle_ticks = 0
        try:
            while True:
                cursor, new_events = buffer.read_after(project_id, cursor)
                if new_events:
                    yield "".join(f"data: {json.dumps(event)}\n\n" for event in new_events)
                    idle_ticks = 0
                else:
                    idle_ticks += 1
                if idle_ticks and idle_ticks % 30 == 0:
                    yield ": heartbeat\n\n"
                if idle_ticks >= 600:
                    yield f"data: {json.dumps({'type': 'stream_closed', 'reason': 'idle_timeout'})}\n\n"
                    break
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
