"""Exercise Cedalion's public metadata interface without requiring the optional worker."""

import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.adapters import cedalion_adapter as adapter
from fnirs_flow.adapters import cedalion_capabilities as caps
from fnirs_flow.adapters import cedalion_steps as steps
from fnirs_flow.adapters.cedalion_io import CedalionDataContract as IO


def _caps(*operations):
    return dict(installed=True, compatible=True, limitations=[], version="26.5.1", supported_operations=operations)


def test_backend_metadata_errors_are_not_compatibility(monkeypatch):
    monkeypatch.setitem(sys.modules, "cedalion", NS(__name__="cedalion", __version__="26.5.1"))
    monkeypatch.setattr(caps.importlib.metadata, "version", lambda key: (_ for _ in ()).throw(ValueError("broken")))
    info = caps.get_cedalion_info()
    assert info["installed"] and not info["compatible"]
    assert info["python_package"] == "cedalion" and "broken" in str(info["limitations"])
    with pytest.raises(RuntimeError, match="broken"):
        adapter.CedalionAdapter()
    monkeypatch.setitem(sys.modules, "cedalion", None)
    assert not caps.get_cedalion_info()["installed"]
    with pytest.raises(ImportError, match="not installed"):
        adapter.CedalionAdapter()


def test_partial_capabilities(monkeypatch):
    def load(name):
        if name == "cedalion.io":
            return NS(read_snirf=lambda p: p)
        if name == "cedalion.nirs.cw":
            return NS(int2od=None)
        raise ImportError(name)

    errors = []
    monkeypatch.setattr(caps.importlib, "import_module", load)
    assert caps._detect_supported_operations(errors) == caps._detect_supported_operations() == ["snirf_read"]
    assert any("Missing callable" in x for x in errors)
    assert any("glm unavailable" in x for x in errors)


@pytest.mark.parametrize("operations", [(), ("snirf_read", "int2od", "od2conc")])
def test_citation_methods_and_psp_threshold(monkeypatch, operations):
    monkeypatch.setattr(adapter, "detect_cedalion", lambda: _caps(*operations))
    a = adapter.CedalionAdapter("01", "02", "tap", "03")
    assert a._entity_prefix() == "sub-01_ses-02_task-tap_run-03"
    assert [r["method"] for r in a.get_citations()] == ["cedalion", *operations]
    with pytest.raises(ValueError, match="threshold"):
        a.compute_psp(np.ones(4), psp_threshold=np.nan)
    with pytest.raises(ValueError, match="window"):
        a.compute_psp(NS(get_timeseries=lambda k: k), window_length_s=0)


def test_contract_inputs(tmp_path):
    assert IO.validate_snirf_input(42) and IO.validate_snirf_input(tmp_path / "missing")
    with pytest.raises(TypeError, match="file path"):
        IO.create_recording_from_snirf(None)
    ts = NS(dims=())
    assert IO.get_sampling_frequency(ts) == 0.0
    assert IO.get_channel_labels(ts) == IO.get_wavelengths(ts) == IO.get_chromophores(ts) == []
    ts.dims = ("wavelength",)
    ts.wavelength = NS(values=np.array([850, 760]))
    assert IO.get_wavelengths(ts) == [760, 850]
    assert IO.get_wavelengths(NS(timeseries={}, wavelengths=["850", "760"])) == [760.0, 850.0]
    recording = NS(timeseries={})
    assert adapter._compute_recording_hash(recording) == adapter._compute_recording_hash(NS(timeseries={}, geo3d=None))


def _recording(times):
    samples = np.asarray(times)
    return NS(time=NS(data=samples, attrs={"units": "s"}, values=samples))


@pytest.mark.parametrize("times", [[0, 1, 0], [0, 1, 1, 2], [0, np.nan], [-1e308, 1e308], [0, 1e-320]])
def test_reject_invalid_time_before_reporting_rate(times):
    for read in [IO.get_sampling_frequency, steps.get_recording_info]:
        with pytest.raises(ValueError):
            read(_recording(times))


@pytest.mark.parametrize("times,hz", [([3.0], 0.0), ([5, 5.1, 5.2], 10.0), ([0, 1.2, 2], 1.0)])
def test_consistent_rate_reporting(times, hz):
    r = _recording(times)
    assert IO.get_sampling_frequency(r) == pytest.approx(hz)
    assert steps.get_recording_info(r)["sfreq"] == pytest.approx(hz)
