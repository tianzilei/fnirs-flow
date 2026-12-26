"""Validate batch execution at the adapter boundary and on repeated runs."""

import json
from unittest.mock import Mock

import pytest

from fnirs_flow.execution import batch_adapter as batch
from fnirs_flow.execution.artifacts import ArtifactRecord
from fnirs_flow.execution.engine import DryRunResult, RunContext


def source(tmp_path):
    recording = tmp_path / "raw.snirf"
    recording.touch()
    return RunContext(run_id="demo", data_path=str(recording))


def plan(*steps):
    return {"preprocessing_atoms": list(steps)}


def test_batch_parameter_forwarding_and_order(tmp_path):
    ctx = source(tmp_path)
    adapter = Mock()
    adapter.compute_qc.return_value = {"score": 1}
    steps = plan(
        dict(type="optical_density", step_id="od"),
        dict(operation="motion_correction", parameters=dict(method="wavelet", iqr=1.2)),
        dict(operation="filtering", parameters=dict(method="iir", order=2, h_freq=0.5)),
        dict(operation="beer_lambert_law", atom_id="hb", parameters=dict(ppf=[6, 5], sd_distances=[0.03])),
    )
    batch.execute_run_with_adapter(adapter, ctx, steps, tmp_path)
    adapter.read_run.assert_called_once_with(ctx.data_path)
    adapter.to_optical_density.assert_called_once_with(adapter.read_run.return_value)
    adapter.apply_motion_correction.assert_called_once_with(
        adapter.to_optical_density.return_value, method="wavelet", iqr=1.2
    )
    adapter.apply_filter.assert_called_once_with(
        adapter.apply_motion_correction.return_value,
        implementation="iir",
        filter_type="bandpass",
        order=2,
        l_freq=0.01,
        h_freq=0.5,
    )
    adapter.to_haemoglobin.assert_called_once_with(adapter.apply_filter.return_value, ppf=[6, 5], sd_distances=[0.03])
    adapter.compute_qc.assert_called_once_with(adapter.to_haemoglobin.return_value)
    assert ctx.completed_steps == ctx.steps_completed == ["od", "motion_correction", "filtering", "hb"]
    assert ctx.status == "completed" and ctx.artifacts[0]["data"] == {"score": 1}


@pytest.mark.parametrize(
    "step",
    [
        dict(operation="unknown"),
        {},
        dict(operation="motion_correction", parameters=None),
        dict(operation="filtering", parameters=dict(method="fir", implementation="iir")),
    ],
)
def test_failed_step_never_counts_as_complete(tmp_path, step):
    ctx = source(tmp_path)
    adapter = Mock()
    batch.execute_run_with_adapter(
        adapter, ctx, plan(dict(operation="optical_density"), dict(step, atom_id="bad")), tmp_path
    )
    assert ctx.status == "failed" and ctx.failed_step == "bad"
    assert ctx.steps_completed == ctx.completed_steps == ["optical_density"]
    assert ctx.errors and not ctx.artifacts
    adapter.compute_qc.assert_not_called()


def test_retry_after_recording_removed(tmp_path):
    ctx = source(tmp_path)
    adapter = Mock()
    steps = plan(dict(operation="optical_density"))
    batch.execute_run_with_adapter(adapter, ctx, steps, tmp_path)
    (tmp_path / "raw.snirf").unlink()
    batch.execute_run_with_adapter(adapter, ctx, steps, tmp_path)
    assert ctx.status == "failed" and ctx.failed_step == "read_run"
    assert not ctx.completed_steps and not ctx.steps_completed and not ctx.artifacts
    adapter.compute_qc.assert_called_once()
    (tmp_path / "raw.snirf").touch()
    batch.execute_run_with_adapter(adapter, ctx, steps, tmp_path)
    assert ctx.status == "completed" and not ctx.errors and not ctx.failed_step
    assert ctx.steps_completed == ["optical_density"] and len(ctx.artifacts) == 1


def test_batch_records_only_successful_qc_and_failed_step(tmp_path, monkeypatch):
    adapter = Mock()
    adapter.artifacts.all.side_effect = [[ArtifactRecord(artifact_id="qc")], []]
    adapter.provenance.all.return_value = []
    monkeypatch.setattr(batch, "MneNirsAdapter", lambda **settings: adapter)
    source(tmp_path)
    dry = DryRunResult(
        total_runs=2,
        planned_runs=[
            RunContext(run_id="ok", relative_path="raw.snirf"),
            RunContext(run_id="missing", data_path="missing.snirf"),
        ],
    )
    out = tmp_path / "out"
    result = batch.run_batch_with_adapter(dry, plan(), out, data_root=tmp_path)
    assert result.summary() == dict(total=2, successful=1, failed=1, failure_ids=["missing"])
    adapter.read_run.assert_called_once_with(str(tmp_path / "raw.snirf"))
    assert json.loads((out / "failure_manifest.json").read_text())[0]["atom_id"] == "read_run"
    assert json.loads((out / "artifact_manifest.json").read_text())["artifacts"][0]["artifact_id"] == "qc"


@pytest.mark.parametrize("steps", [[None], [dict(operation="filtering", parameters={"method": None})]])
def test_malformed_step(tmp_path, steps):
    ctx = source(tmp_path)
    adapter = Mock()
    batch.execute_run_with_adapter(adapter, ctx, plan(*steps), tmp_path)
    assert ctx.status == "failed" and ctx.errors and not ctx.steps_completed
    adapter.compute_qc.assert_not_called()


def test_placeholder_does_not_invoke_adapter(tmp_path):
    ctx = RunContext(run_id="placeholder")
    adapter = Mock()
    batch.execute_run_with_adapter(adapter, ctx, plan(), tmp_path)
    assert ctx.status == "completed" and not ctx.completed_steps
    adapter.read_run.assert_not_called()
