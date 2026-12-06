"""Non-finite result regressions for artifact persistence."""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution.artifact_writer import write_run_result_tables


def _run_result(channel_rows, roi_rows=()):
    return SimpleNamespace(
        run_id="run-1",
        channel_results=list(channel_rows),
        roi_results=list(roi_rows),
        artifacts=[],
        atom_results=[],
    )


@pytest.mark.parametrize(
    "row",
    [
        {"beta": float("nan")},
        {"nested": {"beta": float("inf")}},
        {"series": [0.0, float("-inf")]},
        {"beta": np.float32("nan")},
    ],
)
def test_non_finite_values_are_rejected_before_writing(tmp_path, row):
    with pytest.raises(ValueError, match="Non-finite"):
        write_run_result_tables(_run_result([row]), tmp_path)

    assert not (tmp_path / "derivatives" / "channel").exists()


def test_finite_rows_are_written_as_strict_json(tmp_path):
    run_result = _run_result(
        [{"subject": "sub-01", "beta": 0.5, "metadata": {"weights": [0.1, 0.2]}}]
    )

    write_run_result_tables(run_result, tmp_path)

    payload = (tmp_path / "derivatives" / "channel" / "run-1_channel_results.json").read_text(encoding="utf-8")
    assert "NaN" not in payload
    assert json.loads(payload)[0]["beta"] == 0.5
    assert run_result.artifacts
