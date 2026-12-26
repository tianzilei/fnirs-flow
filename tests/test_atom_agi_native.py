"""Native route fixtures using reference implementations and measured exports."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from scipy import signal

from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from tests.data_paths import DATA_ROOT

pytestmark = pytest.mark.full

_READERS = ["snirf_reader", "read_run", "data_import", "hardware_import"]
_OD = ["optical_density", "optical_density_conversion"]
_MBLL = ["beer_lambert_law", "mbll", "mbll_conversion"]
_FILTERS = ["bandpass", "bandpass_filter", "hpf_lpf_filter", "lowpass", "notch"]
_QC = ["sci_check", "cv_check", "snr_check", "qc_metrics", "signal_quality_check", "bad_channel_detection"]
_GLM = [
    "design_matrix",
    "contrast",
    "estimate_contrast",
    "channel_output",
    "roi_output",
    "block_averaging",
    "block_average",
]
_MOTION = ["ica", "pca", "spline", "wavelet"]
_OPERATIONS = [*_READERS, *_OD, *_MBLL, *_FILTERS, *_QC, *_GLM, *_MOTION, "tddr", "motion_correction"]


@pytest.fixture(scope="module")
def registry():
    return create_default_registry()


def _raw(*, count=1024, sampling_rate=16):
    mne = pytest.importorskip("mne")
    names = ["S1_D1 760", "S1_D1 850", "S2_D2 760", "S2_D2 850"]
    info = mne.create_info(names, float(sampling_rate), "fnirs_cw_amplitude")
    for index, channel in enumerate(info["chs"]):
        channel["loc"][:9] = [0.0, 0.01, 0.02, 0.0, 0.0, 0.02, 0.03, 0.01, 0.02]
        channel["loc"][9] = 760 if index % 2 == 0 else 850
    time = np.arange(count) / sampling_rate
    waveform = 0.1 * np.sin(2 * np.pi * time) + 0.3 * np.sin(2 * np.pi * 0.125 * time)
    return mne.io.RawArray(np.stack([10 + i + waveform for i in range(4)]), info, verbose=False)


def _run(registry, operation, raw=None, adapter=None, **config):
    host = adapter or MneNirsAdapter()
    return registry.execute(operation, OperationContext(host, raw, config, ExecutionService()))


def _recording():
    path = (
        DATA_ROOT
        / "Sample/BIDS-NIRS-Tapping-master"
        / "sub-01/nirs/sub-01_task-tapping_nirs.snirf"
    )
    if not path.is_file():
        pytest.skip("Public five-person tapping SNIRF fixture is unavailable.")
    return path


def _contrast_context():
    glm = {
        "betas": np.array([[3.0, 1.0, 0.5], [7.0, 2.0, 0.2]]),
        "conditions": ["a", "b"],
        "n_conditions": 2,
        "n_regressors": 3,
        "n_channels": 2,
        "channel_indices": [0, 1],
        "regressor_names": ["a", "b", "constant"],
        "t_stats": np.ones((2, 3)),
        "df": 8,
    }
    return glm, [{"name": "a-b", "conditions": ["a", "b"], "weights": [1.0, -1.0]}]


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_native_runtime_reference(registry, operation, tmp_path):
    adapter = assert_native_reference(registry, operation, tmp_path)
    assert adapter.provenance.all() or adapter.artifacts.all()


def assert_native_reference(registry, operation, tmp_path):
    mne = pytest.importorskip("mne")
    nirs = mne.preprocessing.nirs
    adapter = MneNirsAdapter(outdir=tmp_path)
    raw = _raw()
    od = nirs.optical_density(raw.copy())
    if operation in _READERS:
        path = _recording()
        expected = mne.io.read_raw_snirf(path, preload=True, verbose="ERROR")
        actual = _run(registry, operation, filepath=str(path), adapter=adapter)
        assert actual.ch_names == expected.ch_names
        np.testing.assert_array_equal(actual.get_data(), expected.get_data())
    elif operation in _OD:
        actual = _run(registry, operation, raw, adapter)
        np.testing.assert_allclose(actual.get_data(), od.get_data())
    elif operation in _MBLL:
        expected = nirs.beer_lambert_law(od.copy(), ppf=6)
        actual = _run(registry, operation, od, adapter, ppf=6)
        np.testing.assert_allclose(actual.get_data(), expected.get_data(), atol=1e-13)
    elif operation in _FILTERS:
        if operation == "notch":
            actual = _run(registry, operation, raw, adapter, freqs=[1.0], implementation="iir", notch_widths=0.2)
            original, filtered = raw.get_data()[0], actual.get_data()[0]
            at_one_hz = np.argmin(abs(np.fft.rfftfreq(len(filtered), 1 / 16) - 1))
            assert abs(np.fft.rfft(filtered)[at_one_hz]) < 0.1 * abs(np.fft.rfft(original)[at_one_hz])
        else:
            lo = None if operation == "lowpass" else 0.2
            high = 2.0
            sos = signal.butter(
                4, [lo, high] if lo else high, btype="bandpass" if lo else "lowpass", fs=16, output="sos"
            )
            actual = _run(registry, operation, od, adapter, l_freq=lo, h_freq=high, implementation="iir")
            np.testing.assert_allclose(actual.get_data(), signal.sosfiltfilt(sos, od.get_data()), atol=1e-13)
    elif operation in {"tddr", "motion_correction"}:
        expected = nirs.temporal_derivative_distribution_repair(od.copy())
        actual = _run(registry, operation, od, adapter, method="tddr")
        np.testing.assert_allclose(actual.get_data(), expected.get_data(), atol=1e-13)
    elif operation == "ica":
        rng = np.random.default_rng(53)
        od._data[:] = rng.laplace(size=od.get_data().shape) + np.arange(4)[:, None] + 10
        od.set_annotations(mne.Annotations([2.0], [1.0], ["example"]))
        result = _run(registry, operation, od, adapter, n_components=4, threshold=1e4)
        np.testing.assert_allclose(result["od_corrected"].get_data(), od.get_data(), atol=1e-12)
        assert result["ica_components"].shape == (4, 4)
        assert result["od_corrected"].annotations.description.tolist() == ["example"]
    elif operation == "pca":
        time = np.arange(od.n_times) / 16
        low = np.sin(2 * np.pi * time)
        od._data[:] = [3 * np.cos(2 * np.pi * time) + 2, low + 3, np.ones_like(low), 2 * np.ones_like(low)]
        result = _run(registry, operation, od, adapter, n_components=2, threshold=1.2)
        np.testing.assert_allclose(result.get_data(), [np.full_like(low, 2), low + 3,
                                                    np.ones_like(low), 2 * np.ones_like(low)], atol=1e-12)
    elif operation == "spline":
        linear = np.arange(od.n_times, dtype=float)
        od._data[:] = linear[None, :]
        mask = np.zeros(od.n_times, dtype=bool)
        mask[200:210] = True
        od._data[:, mask] += 80
        result = _run(registry, operation, od, adapter, artifact_mask=mask)
        np.testing.assert_allclose(result.get_data(), np.broadcast_to(linear, result.get_data().shape))
    elif operation == "wavelet":
        pywt = pytest.importorskip("pywt")
        result = _run(registry, operation, od, adapter, wavelet_level=2, threshold_type="hard")
        expected = []
        for channel in od.get_data():
            approximation, *details = pywt.wavedec(channel, "db4", level=2)
            kept = [d * (abs(d) >= d.std() * np.sqrt(2 * np.log(len(channel)))) for d in details]
            expected.append(pywt.waverec([approximation, *kept], "db4")[:len(channel)])
        np.testing.assert_allclose(result.get_data(), expected, atol=1e-12)
    elif operation == "first_level_glm":
        hb = nirs.beer_lambert_law(od, ppf=6)
        x = np.linspace(-1.0, 1.0, hb.n_times)
        design = np.column_stack([x, np.ones_like(x)])
        hb._data[:] = 3 * x + np.arange(len(hb.ch_names))[:, None] + .001 * np.cos(19 * x)
        result = _run(registry, operation, hb, adapter, design_matrix={
            "design_matrix": design, "conditions": ["task"], "regressor_names": ["task", "constant"],
        })
        np.testing.assert_allclose(result["betas"], np.linalg.lstsq(design, hb.get_data().T, rcond=None)[0].T)
    elif operation == "short_channel_regression":
        hb = nirs.beer_lambert_law(od, ppf=6)
        short = np.linspace(-1, 1, hb.n_times)
        independent = .25 * (short ** 2 - np.mean(short ** 2))
        for index, ch in enumerate(hb.info["chs"]):
            ch["loc"][3:6] = [0., 0., 0.]
            ch["loc"][6:9] = [.005 if index < 2 else .03, 0., 0.]
        hb._data[:] = [short, -short, 2 * short + independent, -3 * short + independent]
        result = _run(
            registry, operation, hb, adapter, method="joint_ols", short_channel_threshold=.01,
            require_short_channels=True,
        )
        np.testing.assert_allclose(result.get_data()[2:], [independent, independent], atol=1e-12)
    elif operation == "sci_check":
        result = _run(registry, operation, od, adapter)
        assert result["pass_mask"] == [True] * 4
        expected = nirs.scalp_coupling_index(od, l_freq=0.7, h_freq=1.5)
        np.testing.assert_allclose(result["sci_values"], expected)
    elif operation == "cv_check":
        result = _run(registry, operation, raw, adapter)
        np.testing.assert_allclose(result["cv_values"], raw.get_data().std(axis=1) / raw.get_data().mean(axis=1))
        assert result["pass_mask"] == [True] * 4
    elif operation == "snr_check":
        result = _run(registry, operation, od, adapter)
        assert result["method"] == "spectral_power_ratio"
        assert result["pass_mask"] == [True] * 4
        assert min(result["snr_values"]) > 5
    elif operation == "bad_channel_detection":
        raw._data[0] = 10 + 8 * (raw._data[0] - 10)
        result = _run(registry, operation, raw, adapter, cv_threshold=0.1, sci_threshold=0.5, snr_threshold=0)
        assert result["bad_channel_mask"] == [True, True, False, False]
        assert result["od_clean"].info["bads"] == raw.ch_names[:2] and not raw.info["bads"]
        assert set(result["od_clean"].get_channel_types()) == {"fnirs_od"}
    elif operation in {"qc_metrics", "signal_quality_check"}:
        result = _run(registry, operation, od, adapter)
        expected = nirs.scalp_coupling_index(od)
        np.testing.assert_allclose(result["sci_values"], expected)
        assert result["n_channels"] == 4
    elif operation == "design_matrix":
        result = _run(
            registry,
            operation,
            od,
            adapter,
            events=np.array([[32, 16, 1], [256, 16, 2]]),
            event_id={"a": 1, "b": 2},
            drift_order=0,
            high_pass=0,
        )
        assert result["regressor_names"] == ["a", "b", "constant"]
        np.testing.assert_array_equal(result["design_matrix"][:, 2], np.ones(1024))
        assert np.all(result["design_matrix"][:32, 0] == 0) and np.all(result["design_matrix"][:256, 1] == 0)
    elif operation in {"block_averaging", "block_average"}:
        result = _run(
            registry,
            operation,
            od,
            adapter,
            events=np.array([[4, 1, 1], [128, 1, 1], [256, 1, 1]]),
            baseline_window=[-1, 0],
            response_window=[0, 1],
        )
        assert result["n_trials"] == 2
        assert result["n_channels"] == 4
        assert result["n_excluded_trials"] == 1
        linked_events = [
            {"onset": sample / float(od.info["sfreq"]), "duration": 0.5, "trial_type": "task"}
            for sample in (4, 128, 256)
        ]
        connected = _run(
            registry, operation, od, adapter,
            _inputs={"events": linked_events}, events=np.array([[4, 1, 1]]),
            baseline_window=[-1, 0], response_window=[0, 1],
        )
        assert connected["n_trials"] == result["n_trials"]
        np.testing.assert_allclose(connected["average"], result["average"])
        step = int(od.info["sfreq"])
        data = od.get_data()
        expected = np.stack(
            [data[:, on : on + step] - data[:, on - step : on].mean(axis=1, keepdims=True) for on in (128, 256)]
        )
        np.testing.assert_allclose(result["average"], expected.mean(axis=0))
        np.testing.assert_allclose(result["sem"], expected.std(axis=0, ddof=1) / np.sqrt(2))
    else:
        glm, spec = _contrast_context()
        result = adapter.estimate_contrast(glm, spec)
        if operation in {"contrast", "estimate_contrast"}:
            result = _run(registry, operation, adapter=adapter, glm_result=glm, contrasts=spec)
            np.testing.assert_array_equal(result["contrasts"][0]["contrast_values"], [2.0, 5.0])
        elif operation == "channel_output":
            result = _run(registry, operation, adapter=adapter, contrast_result=result)
            assert result["n_channels"] == 2
        else:
            channels = adapter.channel_output(result)
            result = _run(
                registry, operation, adapter=adapter, channel_results=channels, roi_mapping={"test_roi": [0, 1]}
            )
            assert result["n_rois"] == 1
            assert result["rois"][0]["a-b_beta_mean"] == 3.5
            linked = _run(
                registry, operation, adapter=adapter, contrast_result=adapter.estimate_contrast(glm, spec),
                channel_results={"channels": []}, roi_mapping={"test_roi": [0, 1]},
            )
            assert linked["rois"] == result["rois"]
    return adapter


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_native_runtime_rejects(registry, operation):
    mne = pytest.importorskip("mne")
    raw = _raw(count=64)
    od = mne.preprocessing.nirs.optical_density(raw.copy())
    value, params = od, {}
    if operation in _READERS:
        params = {"filepath": str(Path("/__invalid_Fnirs_ASSESSMENT__.snirf"))}
    elif operation in _OD:
        value = od
    elif operation in _MBLL:
        value = raw
    elif operation in _FILTERS:
        params = {"h_freq": 20.0, "implementation": "iir", **({"freqs": [20.0]} if operation == "notch" else {})}
    elif operation in {"sci_check", "qc_metrics", "signal_quality_check"}:
        value = mne.preprocessing.nirs.beer_lambert_law(od, ppf=6)
    elif operation in {"cv_check", "bad_channel_detection"}:
        value = od
    elif operation == "snr_check":
        params = {"method": "unsupported"}
    elif operation in {"tddr", "motion_correction", *_MOTION}:
        od._data[0, 4] = np.nan
        params = {"method": "tddr"}
    elif operation in {"block_averaging", "block_average"}:
        params = {"events": np.array([[4, 1, 1]]), "baseline_window": [-1, 0], "response_window": [0, 1]}
    elif operation == "roi_output":
        params = {"channel_results": {"channels": [{"channel_idx": 0, "a_beta": 2.0}]}, "roi_mapping": {"roi": [0, 0]}}
    with pytest.raises((ValueError, RuntimeError, FileNotFoundError)):
        _run(registry, operation, value, **params)
