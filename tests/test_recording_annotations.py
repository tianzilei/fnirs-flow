from uuid import uuid4

import numpy as np
import pytest

from fnirs_flow.execution.recording_timeline import _channel_values
from fnirs_flow.infrastructure.recording_annotations import (
    AnnotationConflictError,
    RecordingAnnotationWrite,
    delete_recording_annotation,
    list_recording_annotations,
    save_recording_annotation,
)


def test_annotation_edits_are_scoped_versioned_and_retryable(tmp_path):
    database = tmp_path / "annotations.sqlite3"
    annotation_id = uuid4()
    initial = RecordingAnnotationWrite(channel=1, time_s=12.5, text="\u68c0\u67e5\u6ce2\u52a8", version=0)
    saved = save_recording_annotation(database, "one", "recording-a", annotation_id, initial)
    assert saved.version == 1
    assert save_recording_annotation(database, "one", "recording-a", annotation_id, initial) == saved
    assert list_recording_annotations(database, "two", "recording-a") == []
    assert list_recording_annotations(database, "one", "recording-b") == []
    updated = initial.model_copy(update={"version": 1, "text": "\u5df2\u590d\u6838"})
    assert save_recording_annotation(database, "one", "recording-a", annotation_id, updated).version == 2
    with pytest.raises(AnnotationConflictError):
        delete_recording_annotation(database, "one", "recording-a", annotation_id, 1)
    delete_recording_annotation(database, "one", "recording-a", annotation_id, 2)
    assert list_recording_annotations(database, "one", "recording-a") == []


def test_smoothing_uses_samples_outside_the_zoom_window_and_preserves_gaps():
    class Recording:
        values = np.array([1.0, 2.0, np.nan, 10.0, 20.0, 30.0])
        n_times = len(values)

        def get_data(self, *, picks, start, stop):
            assert picks == [0]
            return self.values[np.newaxis, start:stop]

    recording = Recording()
    np.testing.assert_equal(_channel_values(recording, 0, 1, 5, 0), [2.0, np.nan, 10.0, 20.0])
    np.testing.assert_equal(_channel_values(recording, 0, 1, 5, 1), [1.5, np.nan, 15.0, 20.0])
