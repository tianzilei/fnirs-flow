"""Progress-buffer cursor regressions for truncated event streams."""

from __future__ import annotations

from fnirs_flow.api.routers.progress import ProgressBuffer, _collect_new_events


def test_cursor_advances_after_buffer_truncation():
    buffer = ProgressBuffer(3)
    for _ in range(5):
        buffer.push("project", {"attempt_id": "a", "type": "progress"})

    events = list(buffer.events["project"])
    assert [event["sequence"] for event in events] == [3, 4, 5]

    cursor: dict[str, int] = {}
    assert [event["sequence"] for event in _collect_new_events(events, cursor)] == [3, 4, 5]

    buffer.push("project", {"attempt_id": "a", "type": "progress"})
    events = list(buffer.events["project"])
    assert [event["sequence"] for event in events] == [4, 5, 6]
    assert [event["sequence"] for event in _collect_new_events(events, cursor)] == [6]


def test_cursor_is_per_attempt():
    buffer = ProgressBuffer(10)
    buffer.push("project", {"attempt_id": "a", "type": "progress"})
    buffer.push("project", {"attempt_id": "b", "type": "progress"})

    events = list(buffer.events["project"])
    cursor: dict[str, int] = {}
    delivered = _collect_new_events(events, cursor)

    assert [(event["attempt_id"], event["sequence"]) for event in delivered] == [("a", 1), ("b", 1)]
    assert _collect_new_events(events, cursor) == []
