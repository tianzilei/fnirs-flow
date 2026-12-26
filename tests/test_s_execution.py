"""Validate scientific dispatch, numeric scale and missing optional backends."""

import sys
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import numpy as np
import pytest
from scipy.signal import butter, sosfiltfilt

from fnirs_flow.execution import (
    concurrency,
    operations,
    run_worker,
    task_inputs,
)
from fnirs_flow.execution import (
    network_inference_extensions as network,
)
from fnirs_flow.execution import optical_geometry as geometry
from fnirs_flow.execution import scientific_signal_handlers as signal
from fnirs_flow.execution import scientific_statistics_handlers as statistics
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from tests.test_scientific_scale_contracts import _call


def test_limits_are_optional(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "psutil",
        Obj(cpu_count=lambda logical: 6 if not logical else 12, virtual_memory=lambda: Obj(available=257 * 1024**2)),
    )
    assert concurrency._physical_cpu_count() == 6 and concurrency._available_memory_mb() == 257
    monkeypatch.setitem(sys.modules, "threadpoolctl", None)
    assert concurrency._native_threadpools() == []
    with concurrency.native_thread_limit(2):
        assert np.dot([2, 3], [5, 7]) == 31


def test_dispatch_does_not_substitute_backend_or_leak_internal_settings():
    from fnirs_flow.adapters.backend_registry import BackendLoadError
    from fnirs_flow.execution import operation_parameters as compat
    from fnirs_flow.flow import operation_parameters as src

    for name in (
        "SHORT_CHANNEL_METHODS",
        "SHORT_CHANNEL_THRESHOLD_M",
        "TASK_HRF_MODELS",
        "resolve_builtin_parameters",
        "resolve_short_channel_parameters",
    ):
        assert getattr(compat, name) is getattr(src, name)
    raw = np.eye(2)
    spec = Obj(operation_id="summary", execution_scope="group")
    assert operations.reviewed_noop_factory(spec).execute(Obj(raw=raw)) is raw
    with pytest.raises(ValueError, match="group-scope"):
        operations.delegated_handler_factory(spec).execute(Obj(raw=raw))
    feedback = Mock(side_effect=OSError("display unavailable"))
    service = ExecutionService(progress_callback=feedback)
    service._emit_progress("stage", index=3)
    assert feedback.call_args.args[0]["index"] == 3
    assert service._public_operation_params(dict(_inputs=2, method="test", x=0, y=3), exclude={"x"}) == dict(y=3)
    registry = Mock()
    registry.create.side_effect = BackendLoadError("custom", "custom.Model", ImportError("missing"))
    with pytest.raises(ImportError, match="custom.Model"):
        service._create_backend_adapter(registry, "custom")
    registry.create.assert_called_once_with("custom")


def test_spawn_worker_receipt_is_for_requested_run(tmp_path):
    response = run_worker.execute_run_worker(
        dict(
            run_context={"run_id": "R"},
            plan={},
            dag={"atoms": []},
            outdir=str(tmp_path),
            project_dir=str(tmp_path),
            attempt_id="job",
            cancellation_marker=str(tmp_path / "stop"),
        )
    )
    assert response["run_id"] == response["result"]["run_id"] == "R"
    assert response["events"] == [dict(type="run_completed", run_id="R", status=response["result"]["status"])]
    assert not response["result"]["completed_steps"]


def test_task_read_errors_have_correct_stage(monkeypatch, tmp_path):
    pytest.importorskip("mne_nirs")
    from fnirs_flow.adapters import mne_nirs_io as io
    from fnirs_flow.adapters import mne_nirs_preprocessing as prep

    def inspect():
        return task_inputs.inspect_mne_task_inputs(
            tmp_path / "file", tmp_path / "events", excluded_conditions=[], threshold=0.01
        )

    monkeypatch.setattr(io, "read_raw_snirf", Mock(side_effect=OSError("signal read")))
    with pytest.raises(task_inputs.TaskSignalError, match="signal read"):
        inspect()
    monkeypatch.setattr(io, "read_raw_snirf", lambda *a, **kw: Obj(info={"sfreq": 10}))
    monkeypatch.setattr(io, "require_cw_intensity", lambda raw: None)
    monkeypatch.setattr(prep, "source_detector_distances", lambda info: np.array([]))
    with pytest.raises(task_inputs.TaskEventsError):
        inspect()


def test_missing_optional_libraries_never_return_a_scientific_result(monkeypatch):
    from fnirs_flow.execution.mara_correction import mara_correct
    from fnirs_flow.execution.short_channel_prediction import fit_short_channel_predictor
    from fnirs_flow.execution.transfer_features import canonical_json_sha256, transfer_frozen_features
    from fnirs_flow.execution.variational_encoder import fit_variational_encoder

    for key in ("csaps", "lingam", "sklearn.preprocessing", "mtrenirs.alignment", "mtrenirs.models", "torch"):
        monkeypatch.setitem(sys.modules, key, None)
    x = np.arange(200.0).reshape(2, 1, 100)
    with pytest.raises(ImportError, match="motion-splines"):
        mara_correct(x[0], np.zeros(100, bool), 10)
    with pytest.raises(ImportError, match="DirectLiNGAM"):
        network._direct(x[0], 0)
    with pytest.raises(ImportError, match="CausalMorph"):
        network._linearize(x[0], x[0])
    names = dict(channel_names=["C1", "C2", "C3"], channel_types=["hbo", "hbr", "hbo"])
    xyz = [[0.1, 0.0, 0.0], [0.2, 0.0, 0.0], [0.0, 0.1, 0.0]]
    with pytest.raises(ImportError, match="MtSi1005"):
        geometry.montage_alignment(_call("alignment", positions_m=xyz, **names))
    with pytest.raises(ImportError, match="MtReNIRS"):
        geometry.embedding(
            _call(
                "embedding",
                np.arange(300.0).reshape(3, 100),
                sfreq=10,
                montage=dict(**names, positions_1005_m=xyz),
                **names,
            )
        )
    with pytest.raises(ImportError, match="deep-learning"):
        fit_variational_encoder(x, None, {})
    with pytest.raises(ImportError, match="deep-learning"):
        fit_short_channel_predictor(
            x,
            x,
            dict(
                short_channel_labels=["s"],
                short_channel_distances_mm=[5],
                nuisance_train=x,
                nuisance_holdout=x,
                long_holdout=x,
            ),
        )
    contract = dict(sampling_rate_hz=10, channel_names=["C"], units="M", window_samples=100)
    checkpoint = dict(
        architecture="conv1d_mean_relu",
        kernel=[[[1.0]]],
        bias=[0.0],
        source_subject_ids=["a"],
        training_reference="reference",
        signal_contract=contract,
    )
    args = dict(
        source_checkpoint=dict(model=checkpoint, sha256=canonical_json_sha256(checkpoint)),
        groups=["b", "c"],
        test_groups=["d", "e"],
        signal_contract=contract,
    )
    with pytest.raises(ImportError, match="deep-learning"):
        transfer_frozen_features(x, x, np.array([0, 1]), np.array([1, 0]), args)


def test_unrepresentable_slope():
    with pytest.raises(ValueError, match="numeric range"):
        statistics._stats("linear_regression", np.arange(4.0) * 1e-250, dict(y=np.arange(4.0) * 1e260))


def test_bandpass_matches_sos_and_preserves_input():
    mne = pytest.importorskip("mne")
    x = np.sin(np.arange(300.0) * 0.3)[None]
    raw = mne.io.RawArray(x.copy(), mne.create_info(["S"], 10, ["eeg"]), verbose=False)
    p = dict(l_freq=0.1, h_freq=1.0, order=3)
    out = signal.bandpass(_call("bandpass", raw, **p))
    ref = sosfiltfilt(butter(3, [0.1, 1], fs=10, btype="band", output="sos"), x)
    np.testing.assert_allclose(out.get_data(), ref, atol=1e-12)
    np.testing.assert_array_equal(raw.get_data(), x)
    assert (out.info["highpass"], out.info["lowpass"]) == (0.1, 1.0)
    with pytest.raises(ValueError, match="disagrees"):
        signal.bandpass(_call("bandpass", raw, sfreq=20, **p))


@pytest.mark.parametrize(
    "config", [{}, {"sfreq": 10, "order": 1.5}, {"sfreq": 10, "order": True}, {"sfreq": 10, "h_freq": 5.0}]
)
def test_no_assumed_clock_or_rounded_filter_order(config):
    with pytest.raises(ValueError):
        signal.bandpass(_call("bandpass", np.arange(200.0)[None], **config))


def test_bandpass_rejects_nonfinite_and_non_array_shapes():
    for values in (np.full((1, 100), np.nan), np.ones((0, 100)), np.ones(100)):
        with pytest.raises(ValueError):
            signal.bandpass(_call("bandpass", values, sfreq=10))


def test_filter_range_and_passband_intersection():
    raw = np.r_[np.full(150, np.finfo(float).max), np.full(150, -np.finfo(float).max)][None]
    with pytest.raises(ValueError, match="numeric range"):
        signal.bandpass(_call("bandpass", raw, sfreq=10, l_freq=0.01, h_freq=4.9))
    sample = np.sin(np.arange(300.0) * 0.25)[None]
    opts = dict(sfreq=10, l_freq=0.1, h_freq=1)
    expected = signal.bandpass(_call("bandpass", sample, **opts))
    for k in [-900, 900]:
        actual = signal.bandpass(_call("bandpass", np.ldexp(sample, k), **opts))
        np.testing.assert_allclose(np.ldexp(actual, -k), expected)
    mne = pytest.importorskip("mne")
    first = signal.bandpass(
        _call("bandpass", mne.io.RawArray(sample, mne.create_info(["S"], 10, ["eeg"]), verbose=False), **opts)
    )
    with pytest.raises(ValueError, match="overlap"):
        signal.bandpass(_call("bandpass", first, l_freq=1.5, h_freq=3))
