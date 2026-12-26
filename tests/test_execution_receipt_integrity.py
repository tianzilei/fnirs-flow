"""Regression checks for condition labels, sampling clocks and execution receipts."""

import hashlib
import importlib.metadata
import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.adapters.mne_nirs_analysis import estimate_contrast
from fnirs_flow.domain.artifacts import ProvenanceRecord
from fnirs_flow.execution import artifact_writer as artifacts
from fnirs_flow.execution import batch, concurrency
from fnirs_flow.execution import execution_reports as reports
from fnirs_flow.execution.analysis_methods import write_execution_methods
from fnirs_flow.execution.backend_worker_router import WorkerValue
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.method_details import method_details
from fnirs_flow.execution.method_files import publish_methods
from fnirs_flow.execution.models import ExecutionRequest, RunExecutionResult
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.settings import Settings
from tests.test_analysis_methods import _result


@pytest.fixture
def model():
    return {
        "conditions": ["A", "B"],
        "regressor_names": ["constant", "B", "A"],
        "n_channels": 1,
        "n_regressors": 3,
        "n_conditions": 2,
        "betas": [[80.0, 10.0, 4.0]],
    }


def test_legacy_labels_follow_regressor_identity(model):
    specs = ExecutionService._normalize_contrasts(["B", "A > B", {"name": "diff", "weights": [-1, 1]}], model)
    assert specs[-1]["conditions"] == model["conditions"]
    rows = estimate_contrast(model, specs)["contrasts"]
    assert [r["contrast_values"].item() for r in rows] == [10, -6, 6]
    assert ExecutionService._normalize_hrf_model(" Canonical_HRF ") == "glover"


@pytest.mark.parametrize("spec", ["A", ["A > unknown"], ["Bad > B"], ["B>B"], ["other"], [1], ["A > B > A"]])
def test_invalid_contrast_cannot_imply_a_different_hypothesis(model, spec):
    with pytest.raises(ValueError, match="(?i)contrast"):
        ExecutionService._normalize_contrasts(spec, model)


@pytest.mark.parametrize("raw", [NS(info={"sfreq": 8.0}), WorkerValue("mne_nirs", 1, "raw", {"sampling_rate_hz": 8.0})])
def test_event_clock_and_observation(tmp_path, raw):
    path = tmp_path / "events.tsv"
    path.write_text("onset\tduration\ttrial_type\n1.5\t0.5\tR\n")
    service = ExecutionService(atom_observer=lambda *a: None)
    params = {}
    state = {"raw": raw, "events_path": str(path)}
    service._inject_dependencies({"operation": "build_design_matrix"}, params, state)
    assert params["events"].tolist() == [[12, 4, 1]]
    assert len(params["_bids_event_audit"]) == 1
    state["raw"] = WorkerValue("mne_nirs", 1, "raw", {})
    with pytest.raises(ValueError, match="sampling"):
        service._inject_dependencies({"operation": "block_averaging"}, {}, state)


def test_cancellation_event_and_empty_channel_result():
    events = []
    service = ExecutionService(cancel_check=lambda: True, progress_callback=events.append)
    with pytest.raises(ExecutionCancelledError):
        service._check_cancelled()
    assert events[0]["type"] == "execution_cancelled"
    assert service._extract_channel_list({}) == []


@pytest.mark.parametrize(
    "cpu,memory,workers,effective,reason",
    [
        (8, None, 1, 1, "single_worker_requested"),
        (1, None, 4, 1, "cpu_budget"),
        (2, None, 4, 2, ""),
        (8, 384, 4, 1, "memory_budget"),
        (8, 512, 4, 2, ""),
        (8, 2048, 3, 3, ""),
    ],
)
def test_parallel_limits(cpu, memory, workers, effective, reason, monkeypatch):
    monkeypatch.setattr(concurrency.os, "cpu_count", lambda: cpu)
    monkeypatch.setattr(concurrency, "_available_memory_mb", lambda: 1024)
    cfg = Settings(
        job_workers=1, parallel_backend="process", run_workers=workers, blas_threads=1, memory_budget_mb=memory
    )
    if cpu < workers:
        with pytest.warns(RuntimeWarning, match="logical CPUs"):
            plan = concurrency.resolve_concurrency(cfg, run_count=6)
    else:
        plan = concurrency.resolve_concurrency(cfg, run_count=6)
    assert (plan.run_workers, plan.fallback_reason) == (effective, reason)
    assert plan.backend == ("serial" if effective == 1 else "process")


def test_batch_provenance(tmp_path):
    result = batch.BatchResult()
    result.total = 2
    result.successful = [NS(run_id="one")]
    result.failed = [NS(run_id="two")]
    result.attempts = [
        batch.ActionAttempt(attempt_id=i, status=status, run=i, error_message=msg)
        for i, status, msg in [("one", "completed", None), ("two", "failed", "bad input")]
    ]
    batch.write_batch_report(result, tmp_path)
    assert json.loads((tmp_path / "batch_summary.json").read_text())["failure_ids"] == ["two"]
    assert [r["run"] for r in json.loads((tmp_path / "failure_manifest.json").read_text())] == ["two"]


def test_worker_artifact_precision_and_key_identity(tmp_path):
    encode = artifacts._scientific_json_value
    assert encode(tmp_path) == tmp_path.name
    with pytest.raises(ValueError, match="representation"):
        encode(WorkerValue("mne_nirs", 1, "GLM"))
    preview = WorkerValue("mne_nirs", 1, "GLM", {"values": np.array([0.0, np.nan])})
    assert json.loads(json.dumps(encode(preview), allow_nan=False)) == {"values": [0, None]}
    with pytest.raises(ValueError, match="collide"):
        encode({1: 0, "1": 4})


def test_artifact_collision_preserves_existing_files(tmp_path):
    digest = hashlib.sha256(b"new").hexdigest()
    for name in artifacts.scientific_filenames(digest):
        (tmp_path / name).write_bytes(b"old")
    with pytest.raises(ValueError, match="filename collision"):
        artifacts._publish_scientific_file(tmp_path, b"new", digest)
    assert [p.read_bytes() for p in tmp_path.iterdir()] == [b"old"] * 4


@pytest.mark.parametrize("bad", [float("nan"), [float("inf")], {"value": float("-inf")}])
def test_invalid_roi_cannot_leave_partial_channel_receipts(tmp_path, bad):
    run = RunExecutionResult(run_id="one", status="completed", channel_results=[{"x": 1}], roi_results=[{"x": bad}])
    with pytest.raises(ValueError, match="Non-finite|Out of range"):
        artifacts.write_run_result_tables(run, tmp_path)
    assert not run.artifacts and not list(tmp_path.iterdir())


def test_missing_owner_and_duplicate_group_summary(tmp_path):
    assert artifacts.collect_group_result_artifacts(tmp_path) == []
    run = RunExecutionResult(run_id="one", status="completed", channel_results=[{"source_atom_id": "old", "x": 1}])
    artifacts.write_run_result_tables(run, tmp_path)
    assert [a["source_atom_ids"] for a in run.artifacts] == [["old"], ["old"]]
    atom = _result("summary")
    atom.provenance["operation"] = "group_summary"
    path = tmp_path / "actual"
    receipt = dict(
        type="GroupSummaryTable", artifact_id="one", resolved_path=str(path.resolve()), step_id="group_summary"
    )
    reports.attach_group_artifacts([receipt], [atom], tmp_path / "other")
    assert not atom.artifacts
    reports.attach_group_artifacts([receipt, receipt], [atom], path)
    assert len(atom.artifacts) == 1 and atom.artifacts[0]["source_atom_ids"] == ["summary"]


def test_backend_identities_and_decision(tmp_path, monkeypatch):
    request = ExecutionRequest(
        project_dir=str(tmp_path), recommendation_decision_id="choice", recommendation_rules_version="v2"
    )
    attempt = reports.AttemptArtifacts(request, concurrency.resolve_concurrency(Settings(job_workers=1), run_count=1))
    assert attempt.provenance.all()[0]["recommendation_decision_id"] == "choice"
    atom = _result("isolated")
    atom.provenance.update(backend_worker="separate")
    run = RunExecutionResult(run_id="id", status="completed", atom_results=[atom])
    dag = {"atoms": [dict(atom_id=x, backend_id=x) for x in ("cedalion", "mne_nirs")]}
    versions = {"mne": "1", "mne-nirs": "2", "cedalion": "3"}
    original = importlib.metadata.version
    monkeypatch.setattr(importlib.metadata, "version", lambda k: versions[k] if k in versions else original(k))
    reports.write_dependency_provenance(tmp_path, tmp_path, dag, [run])
    manifest = json.loads((tmp_path / "environment_manifest.json").read_text())
    assert manifest["backend_versions"] == {"cedalion": "3", "mne_nirs": "mne=1, mne-nirs=2", "separate": "unknown"}


@pytest.mark.parametrize(
    "raw,expected",
    [
        ({"chromophore": "hbo"}, {"chromophore": "hbo"}),
        ({"chromophore": "hb"}, {}),
        (NS(get_channel_types=lambda: ["hbr", "hbr"]), {"chromophore": "hbr"}),
        (NS(get_channel_types=lambda: ["hbo", "hbr"]), {}),
    ],
)
def test_report_only_unambiguous_chromophores(raw, expected):
    assert method_details(None, 0, "higher_order_connectivity", {}, {"_inputs": {"input_data": raw}}) == expected


def test_method_evidence_and_absence(tmp_path):
    result = dict(normalization="z", checkpoint_sha256="a" * 64, mtrenirs_revision="rev")
    assert method_details(None, 0, "mtrenirs_embedding", result, {}) == dict(result, sfreq=10, window_seconds=10)
    adapter = NS(provenance=ProvenanceRecord())
    assert method_details(adapter, 0, "first_level_glm", {}, {}) == {}
    assert method_details(adapter, 0, "estimate_contrast", {"contrasts": []}, {}) == {"contrasts": []}
    ops = ["empty_marker", "estimate_contrast"]
    run = RunExecutionResult(
        run_id="one",
        status="completed",
        qc_summary={"other": {"scores": []}},
        atom_results=[_result(ops[0]), _result(ops[1], contrasts=[])],
    )
    dag = {"atoms": [dict(atom_id=x, operation=x) for x in ops]}
    (tmp_path / "group_design_spec.json").write_text('{"design_type":"two_sample_t","permutation_count":300}')
    p = tmp_path / "methods.txt"
    write_execution_methods(p, dag, [run], [], tmp_path / "group_summary.csv", "id")
    text = p.read_text()
    assert "recorded a marker only" in text and "returned no contrasts" in text
    assert "permutation_count" not in text


def test_methods_symlink_never_overwrites_existing_report(tmp_path):
    other = tmp_path / "real"
    other.mkdir()
    link = tmp_path / "alias"
    link.symlink_to(other, target_is_directory=True)
    path = link / "methods.txt"
    path.write_text("preserve")
    receipt = publish_methods(path, tmp_path, lambda: path.write_text("replace"))
    assert receipt["status"] == "failed" and path.read_text() == "preserve"


@pytest.mark.parametrize("raw", [NS(info={"sfreq": True}), NS(info={"sfreq": "10"}), NS(info={})])
def test_unknown_recording_clock_is_not_a_ten_hz_recording(raw, tmp_path):
    path = tmp_path / "run_events.tsv"
    path.write_text("onset\tduration\ttrial_type\n1\t1\tA\n")
    with pytest.raises(ValueError, match="sampling"):
        ExecutionService()._inject_dependencies(
            {"operation": "block_averaging"}, {}, {"events_path": str(path), "raw": raw}
        )
