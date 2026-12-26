"""Numerical invariants shared by native and processed-Hb operations."""
import csv
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters.analyzir_import import _map_analyzir_function
from fnirs_flow.adapters.homer3_import import parse_homer3_process_func
from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
from fnirs_flow.adapters.mne_nirs_analysis import build_design_matrix, channel_output, roi_output
from fnirs_flow.adapters.mne_nirs_preprocessing import detect_bad_channels
from fnirs_flow.analysis.design_models import compile_condition_glm, compile_event_order_glm
from fnirs_flow.analysis.first_level_solvers import fit_first_level
from fnirs_flow.analysis.hrf import stimulus_mass
from fnirs_flow.data.bids_events import parse_event_rows
from fnirs_flow.data.frozen_events import FrozenEvent
from fnirs_flow.execution.group_summary import generate_group_summary
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.processed_hb_handlers import join_channel_annotation_table_handler
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters


def reference_boxcar(fs, duration):
    """Convolve a grid-aligned pulse using explicit sample weights."""
    from scipy.stats import gamma

    time = np.arange(40 * fs + 1) / fs
    kernel = gamma.pdf(time, 6) - 0.35 * gamma.pdf(time, 12)
    stimulus = np.zeros(100 * fs)
    start = 10 * fs
    if duration:
        stimulus[start : start + duration * fs] = 1 / fs
    else:
        stimulus[start] = 1
    return np.convolve(stimulus, kernel / kernel.max())[: len(stimulus)]


@pytest.mark.parametrize("fs", [5, 10, 20])
@pytest.mark.parametrize("duration", [0, 5])
def test_hrf_mass_is_independent_of_sample_rate(fs, duration):
    time = np.arange(fs * 100) / fs
    event = FrozenEvent("rec", 10.0, duration, "task", "1", "1")
    second = FrozenEvent("rec", 50.0, duration, "task2", "2", "2")
    conditions = compile_condition_glm(time, [event]).matrix
    raw = build_design_matrix(SimpleNamespace(times=time), np.array([[10 * fs, duration * fs, 1]]),
                              {"task": 1}, fs, drift_order=0, high_pass=0)["design_matrix"]
    trend = compile_event_order_glm(time, [event, second]).matrix
    expected = reference_boxcar(fs, duration)
    assert expected.max() == pytest.approx(4 if duration else 1, abs=0.01)
    for matrix in (raw, conditions, trend):
        assert matrix[:, 0].max() == pytest.approx(expected.max(), abs=0.01)
    assert fit_first_level(expected, conditions)["beta"][0] == pytest.approx(1, abs=1e-4)
    assert np.linalg.lstsq(raw, expected, rcond=None)[0][0] == pytest.approx(1, abs=1e-4)


@pytest.mark.parametrize("onset", [0.29, 0.291, 0.1 + 0.2])
def test_task_and_processed_hb_impulses_and_blocks_use_the_same_sample(onset):
    sfreq = 100
    time = np.arange(100) / sfreq
    rows = [dict(onset=str(onset), duration="0", trial_type="task")]
    events, _ = parse_event_rows(rows, sfreq, events_path="test")
    index = int(events[0, 0])
    assert index == (30 if onset > 0.3 else 29)
    assert np.flatnonzero(stimulus_mass(time, onset, 0, 1 / sfreq)).tolist() == [index]
    signal = np.zeros((1, len(time)))
    signal[0, index] = 5
    raw = SimpleNamespace(info={"sfreq": sfreq}, get_data=lambda: signal)
    result = MneNirsAdapter().block_averaging(
        raw, events=rows, baseline_window=(-0.01, 0), response_window=(0, 0.01),
    )
    assert result["average"].item() == 5


def test_processed_impulses_do_not_cross_recording_boundaries():
    time = np.arange(10) / 10
    for onset in (-1e-12, 1.0):
        assert not stimulus_mass(time, onset, 0, 0.1).any()
    assert stimulus_mass(time, 0.95, 0, 0.1)[-1] == 1


def test_mixed_channel_types_remain_distinct_in_group_table(tmp_path):
    contrast = dict(name="task", contrast_values=[2.0, -2.0], t_statistic=[5.0, -2.0],
                    standard_error=[0.4, 1.0], p_value=[0.001, 0.06], df=20)
    channels = channel_output(dict(contrasts=[contrast], n_contrasts=1, n_channels=2, chromophores=["hbo", "hbr"]))
    roi = roi_output(channels, roi_mapping={"both": [0, 1]})
    generate_group_summary([
        RunExecutionResult(run_id=f"sub-0{i}_run-1", status="completed", roi_results=roi["rois"])
        for i in (1, 2, 3)
    ], tmp_path)
    with (tmp_path / "derivatives/group/group_summary.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert {r["chromophore"]: float(r["mean_beta"]) for r in rows} == {"hbo": 2, "hbr": -2}
    assert all(r["mean_t_stat"] == "" for r in rows)


@pytest.mark.parametrize("solver", ["ols", "ar1"])
def test_zero_standard_error_cannot_pass_inference(solver):
    fit = fit_first_level(np.zeros(30), np.ones((30, 1)), solver_requested=solver)
    assert fit["calculation_status"] == "not_estimable"
    assert fit["reason_code"] == "COVARIANCE_ZERO_STANDARD_ERROR"


def test_snr_threshold_is_a_power_ratio():
    t = np.arange(60000) / 10
    data = (100 + np.sqrt(1.78) * np.sin(2 * np.pi * 0.1 * t) + np.sin(2 * np.pi * t))[None, :]
    assert detect_bad_channels(data, snr_threshold=2, fs=10)["snr_bad"][0]
    assert not detect_bad_channels(data, snr_threshold=1.5, fs=10)["snr_bad"][0]


@pytest.mark.parametrize(("kind", "lp", "hp", "fs"), [("notch", -1, -1, 256), ("bandpass", 0.2, 0.01, 16)])
def test_imported_filters_reach_native_adapter(kind, lp, hp, fs):
    pytest.importorskip("mne")
    from tests.test_atom_agi_native import _raw

    raw = _raw(count=8192, sampling_rate=fs)
    homer = parse_homer3_process_func([dict(func="hmrR_BandpassFilt", param=dict(lpf=lp, hpf=hp))]).atoms[0]
    analyzir = _map_analyzir_function("hmrR_BandpassFilt", f"lpf={lp},hpf={hp}")[0]
    for atom in (homer, analyzir):
        params = resolve_builtin_parameters(atom["operation"], atom["config"])
        assert params == resolve_builtin_parameters(atom["operation"], atom["config"]["parameters"])
        assert params["filter_type"] == kind
        assert params["implementation"] == "fir"
        assert MneNirsAdapter().apply_filter(raw, **params).n_times == raw.n_times


def test_mapping_respects_connected_channels_and_role_restrictions():
    mapping = dict(channel_id="ch001", vendor_channel_number=1, source_id="S1", detector_id="D1",
                   source_detector_pair="S1-D1", aal_label="A", roi_label="R", laterality="L",
                   localization_method="example", mapping_source="fixture", probe_role="subject_re",
                   mni_x=1, mni_y=1, mni_z=1, mapping_version="v1")
    params = dict(mapping=[mapping], expected_channel_count=1, _inputs={"channels": ["ch001"]})
    context = SimpleNamespace(raw=None, parameters=params)
    assert join_channel_annotation_table_handler(context)
    params["allowed_probe_roles"] = ["other"]
    with pytest.raises(ValueError):
        join_channel_annotation_table_handler(context)
