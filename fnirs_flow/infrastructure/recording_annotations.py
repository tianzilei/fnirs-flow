"""Local project annotations, stored independently of analysis revisions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints


class RecordingAnnotationWrite(BaseModel):
    channel: int = Field(ge=0)
    time_s: float = Field(ge=0, allow_inf_nan=False)
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    version: int = Field(ge=0)


class RecordingAnnotation(RecordingAnnotationWrite):
    id: UUID


class AnnotationConflictError(ValueError):
    """Another editor changed this annotation."""


@contextmanager
def _database(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS annotation (
            project TEXT NOT NULL, recording TEXT NOT NULL, id TEXT NOT NULL,
            channel INTEGER NOT NULL, time_s REAL NOT NULL, text TEXT NOT NULL, version INTEGER NOT NULL,
            PRIMARY KEY (project, recording, id)
        )""")
        yield db


def list_recording_annotations(path: Path, project: str, recording: str) -> list[RecordingAnnotation]:
    if not path.is_file():
        return []
    with _database(path) as db:
        rows = db.execute(
            """SELECT id, channel, time_s, text, version FROM annotation
               WHERE project = ? AND recording = ? ORDER BY time_s, id""", (project, recording),
        ).fetchall()
    return [RecordingAnnotation(**dict(row)) for row in rows]


def save_recording_annotation(
    path: Path, project: str, recording: str, annotation_id: UUID, change: RecordingAnnotationWrite,
) -> RecordingAnnotation:
    key = (project, recording, str(annotation_id))
    result = RecordingAnnotation(
        id=annotation_id, channel=change.channel, time_s=change.time_s, text=change.text, version=change.version + 1,
    )
    with _database(path) as db:
        if change.version == 0:
            written = db.execute(
                """INSERT INTO annotation (project, recording, id, channel, time_s, text, version)
                   VALUES (?, ?, ?, ?, ?, ?, 1) ON CONFLICT DO NOTHING""",
                (*key, change.channel, change.time_s, change.text),
            )
        else:
            written = db.execute(
                """UPDATE annotation SET channel = ?, time_s = ?, text = ?, version = version + 1
                   WHERE project = ? AND recording = ? AND id = ? AND version = ?""",
                (change.channel, change.time_s, change.text, *key, change.version),
            )
        if not written.rowcount:
            row = db.execute(
                """SELECT id, channel, time_s, text, version FROM annotation
                   WHERE project = ? AND recording = ? AND id = ?""", key,
            ).fetchone()
            if row is None or RecordingAnnotation(**dict(row)) != result:
                raise AnnotationConflictError("The annotation changed. Reopen it before making another edit.")
    return result


def delete_recording_annotation(path: Path, project: str, recording: str, annotation_id: UUID, version: int) -> None:
    if not path.is_file():
        return
    key = (project, recording, str(annotation_id))
    with _database(path) as db:
        removed = db.execute(
            "DELETE FROM annotation WHERE project = ? AND recording = ? AND id = ? AND version = ?", (*key, version),
        )
        if not removed.rowcount and db.execute(
            "SELECT 1 FROM annotation WHERE project = ? AND recording = ? AND id = ?", key,
        ).fetchone():
            raise AnnotationConflictError("The annotation changed. Reopen it before deleting it.")
