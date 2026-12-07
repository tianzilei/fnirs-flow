"""Preprocessing reuse across DAG attempts and cache safety."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.execution.preprocessing_cache import CacheStep, SourceFingerprint
from fnirs_flow.settings import Settings


def _recording(path: Path, scale: float, sampling_rate: float = 10) -> Path:
    import h5py

    from fnirs_flow.acquisition.exports import write_snirf
    from fnirs_flow.acquisition.signals import OpticalSignal

    time = np.arange(512) / sampling_rate
    values = np.column_stack((100 + 4 * np.sin(time), 120 + 2 * np.cos(time * 0.5)))
    signal = OpticalSignal(values[:, None, :] * scale, time, [
        {"channel_id": 1, "source_id": "S1", "detector_id": "D1"},
    ], np.array([760.0, 850.0]))
    geometry = {
        "unit": "mm", "source_frame": "head", "optodes": {"S1": [0., 0., 40.], "D1": [30., 0., 40.]},
        "references": {"Nz": {"xyz_mm": [0, 110, 0]}, "AL": {"xyz_mm": [-70, 0, 0]}, "AR": {"xyz_mm": [70, 0, 0]}},
    }
    write_snirf(signal, path, geometry=geometry)
    with h5py.File(path, "r+") as recording:
        tags = recording["nirs/metaDataTags"]
        for key, value in {"MeasurementDate": b"2026-01-01", "MeasurementTime": b"12:00:00Z"}.items():
            del tags[key]
            tags[key] = [value]
    return path


def _dag(high_cutoff: float, response_window: list[int]) -> dict:
    steps = [
        ("read", "read_run", "data", {}),
        ("od", "optical_density", "preprocessing", {}),
        ("motion", "tddr", "preprocessing", {}),
        ("filter", "filtering", "preprocessing", {"h_freq": high_cutoff, "implementation": "scipy_butterworth_sos"}),
        ("hb", "mbll", "preprocessing", {"ppf": 6.0}),
        ("analysis", "block_average", "analysis", {"response_window": response_window}),
    ]
    atoms = [
        {"atom_id": name, "operation": operation, "category": category, "parameters": parameters,
         "backend_id": "mne_nirs"}
        for name, operation, category, parameters in steps
    ]
    return {"atoms": atoms, "edges": [
        {"source": before[0], "target": after[0]} for before, after in zip(steps, steps[1:])
    ]}


def test_preprocessing_reuses_exact_samples_and_invalidates_descendants(tmp_path, monkeypatch):
    pytest.importorskip("mne_nirs")
    from fnirs_flow.adapters import mne_nirs_adapter

    path = _recording(tmp_path / "run.snirf", 1.0)
    ctx = RunContext(run_id="run", data_path=str(path))
    samples = []
    version = "first"
    versions = mne_nirs_adapter.capture_versions

    class RecordingService(ExecutionService):
        def _dispatch_analysis(self, adapter, raw, operation, params):
            samples.append(raw.get_data().tobytes())
            return {"response_window": params["response_window"]}

    monkeypatch.setattr(mne_nirs_adapter, "capture_versions", lambda: {**versions(), "test-version": version})

    def run(dag, *, enabled=True):
        service = RecordingService(
            runtime_settings=Settings(preprocessing_cache=enabled),
            preprocessing_cache_project=tmp_path,
        )
        outdir = tmp_path / f"attempt-{len(samples)}"
        result = service._execute_run(ctx, {}, dag, outdir)
        assert result.status == "completed", result.model_dump()
        statuses = [
            atom.provenance.get("preprocessing_cache", {}).get("status")
            for atom in result.atom_results
        ]
        return statuses, [artifact["checksum"] for artifact in result.artifacts]

    baseline, baseline_artifacts = run(_dag(0.2, [0, 2]), enabled=False)
    cold, cold_artifacts = run(_dag(0.2, [0, 2]))
    warm, warm_artifacts = run(_dag(0.2, [0, 3]))
    assert baseline == [None] * 6
    assert cold == ["miss"] * 5 + [None]
    assert warm == ["hit"] * 5 + [None]
    assert samples[0] == samples[1] == samples[2]
    assert baseline_artifacts == cold_artifacts == warm_artifacts

    changed_filter, _ = run(_dag(0.3, [0, 3]))
    assert changed_filter == ["hit", "hit", "hit", "miss", "miss", None]
    assert samples[-1] != samples[-2]

    _recording(path.with_name("updated.snirf"), 1.25).replace(path)
    changed_input, _ = run(_dag(0.3, [0, 3]))
    assert changed_input == ["miss"] * 5 + [None]

    version = "second"
    changed_backend, _ = run(_dag(0.3, [0, 3]))
    assert changed_backend == ["miss"] * 5 + [None]


def test_cache_authenticates_entries_before_deserialization(tmp_path, monkeypatch):
    import fnirs_flow.infrastructure.preprocessing_cache as cache

    path = tmp_path / "input.snirf"
    path.write_bytes(b"recording")
    source = SourceFingerprint.read(str(path))
    assert source is not None
    root = tmp_path / "work" / "preprocessing-cache"
    baseline = CacheStep(root, source, "read_run", {"first": 1, "second": 2})
    assert baseline.compute({"backend": "1"}, lambda: b"result") == b"result"
    assert baseline.status == "miss"
    same_parameters = CacheStep(root, source, "read_run", {"second": 2, "first": 1})
    assert same_parameters.compute({"backend": "1"}, lambda: pytest.fail("cache lookup missed")) == b"result"
    assert same_parameters.status == "hit"

    loader = cache.pickle.loads
    entry = root / f"{baseline.key}.pkl"
    untrusted = cache.pickle.dumps(("untrusted", []))
    entry.write_bytes(hashlib.sha256(untrusted).digest() + untrusted)
    monkeypatch.setattr(cache.pickle, "loads", lambda payload: pytest.fail("untrusted cache was deserialized"))
    assert baseline.compute({"backend": "1"}, lambda: b"recomputed") == b"recomputed"
    assert baseline.status == "miss"
    monkeypatch.setattr(cache.pickle, "loads", loader)


def test_real_mne_worker_reuses_isolated_preprocessing(tmp_path, monkeypatch):
    pytest.importorskip("mne_nirs")
    from fnirs_flow.adapters.backend_registry import get_registry

    path = _recording(tmp_path / "run.snirf", 1.0, sampling_rate=8)
    events = tmp_path / "events.tsv"
    events.write_text("onset\tduration\ttrial_type\n5\t2\tstim\n16\t2\tstim\n27\t2\tstim\n")
    ctx = RunContext(run_id="run", data_path=str(path), events_path=str(events))
    dag = _dag(0.2, [0, 2])
    dag["atoms"].pop()
    dag["edges"].pop()
    dag["atoms"].extend(
        {"atom_id": operation, "operation": operation, "category": "analysis", "backend_id": "mne_nirs",
         "parameters": parameters}
        for operation, parameters in (
            ("build_design_matrix", {"conditions": ["stim"]}),
            ("first_level_glm", {}),
            ("estimate_contrast", {"contrasts": [{"name": "stim", "weights": [1.0], "conditions": ["stim"]}]}),
            ("channel_output", {}),
        )
    )
    dag["edges"].extend(
        {"source": source, "target": target} for source, target in (
            ("read", "build_design_matrix"), ("hb", "first_level_glm"),
            ("build_design_matrix", "first_level_glm"), ("first_level_glm", "estimate_contrast"),
            ("estimate_contrast", "channel_output"),
        )
    )
    settings = Settings(backend_python_mne_nirs=Path(sys.executable))

    def no_in_process_adapter(*args, **kwargs):
        pytest.fail("Routed operations must not instantiate the adapter in the host")

    def run(attempt):
        service = ExecutionService(
            runtime_settings=Settings() if attempt == "baseline" else settings,
            preprocessing_cache_project=tmp_path,
        )
        result = service._execute_run(ctx, {}, dag, tmp_path / attempt)
        assert result.status == "completed", result.model_dump()
        if attempt != "baseline":
            assert all(atom.provenance["backend_worker"] == "mne_nirs" for atom in result.atom_results)
        return result

    baseline = run("baseline")
    monkeypatch.setattr(get_registry(), "create", no_in_process_adapter)
    cold, warm = run("cold"), run("warm")
    for result, status in ((cold, "miss"), (warm, "hit")):
        assert [
            atom.provenance["preprocessing_cache"]["status"]
            for atom in result.atom_results if "preprocessing_cache" in atom.provenance
        ] == [status] * 5
        assert result.channel_results
        assert result.channel_results == baseline.channel_results
    assert [(item["type"], item["checksum"]) for item in cold.artifacts] == [
        (item["type"], item["checksum"]) for item in warm.artifacts
    ]
