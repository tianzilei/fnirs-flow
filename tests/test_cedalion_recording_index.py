"""Cedalion multi-recording SNIRF entry-point regressions."""

from __future__ import annotations

import inspect
from pathlib import Path

import numpy as np
import pytest

import fnirs_flow.adapters.cedalion_adapter as adapter_module
from fnirs_flow.adapters.cedalion_adapter import CedalionAdapter
from fnirs_flow.adapters.cedalion_steps import read_snirf


class _Recording:
    """Minimal array summary for adapter pass-through tests."""

    coords = {}
    dims = ("channel", "time")
    data = np.ones((1, 2), dtype=float)
    attrs = {}


def _fake_capabilities() -> dict[str, object]:
    return {
        "installed": True,
        "compatible": True,
        "version": "test",
        "limitations": [],
    }


def test_adapter_read_run_passes_recording_index(monkeypatch, tmp_path):
    captured: dict[str, object] = {}

    def fake_read_snirf(filepath: str, recording_index: int | None = None):
        captured["filepath"] = filepath
        captured["recording_index"] = recording_index
        return _Recording()

    monkeypatch.setattr(adapter_module, "detect_cedalion", _fake_capabilities)
    monkeypatch.setattr(adapter_module, "read_snirf", fake_read_snirf)
    monkeypatch.setattr(adapter_module, "get_recording_info", lambda recording: {"n_channels": 1})

    adapter = CedalionAdapter(outdir=tmp_path)
    recording = adapter.read_run("multi_recording.snirf", recording_index=2)

    assert isinstance(recording, _Recording)
    assert captured["filepath"] == "multi_recording.snirf"
    assert captured["recording_index"] == 2
    parameters = adapter.provenance.all()[0]["parameters"]
    assert parameters["recording_index"] == 2
    assert parameters["source_file"] == "multi_recording.snirf"


def test_adapter_read_run_defaults_to_single_recording(monkeypatch, tmp_path):
    captured: dict[str, object] = {}

    def fake_read_snirf(filepath: str, recording_index: int | None = None):
        captured["recording_index"] = recording_index
        return _Recording()

    monkeypatch.setattr(adapter_module, "detect_cedalion", _fake_capabilities)
    monkeypatch.setattr(adapter_module, "read_snirf", fake_read_snirf)
    monkeypatch.setattr(adapter_module, "get_recording_info", lambda recording: {})

    CedalionAdapter().read_run("single.snirf")

    assert captured["recording_index"] is None


@pytest.mark.parametrize("bad_index", [-1, True, 1.5, "0"])
def test_adapter_rejects_invalid_recording_index(monkeypatch, bad_index):
    def must_not_read(*args, **kwargs):  # pragma: no cover - validation must fire first
        raise AssertionError("read_snirf must not be called for an invalid recording_index")

    monkeypatch.setattr(adapter_module, "detect_cedalion", _fake_capabilities)
    monkeypatch.setattr(adapter_module, "read_snirf", must_not_read)

    with pytest.raises(ValueError, match="non-negative integer"):
        CedalionAdapter().read_run("multi.snirf", recording_index=bad_index)


@pytest.mark.parametrize("bad_index", [-1, True, 1.5, "0"])
def test_steps_read_snirf_validates_index_before_import(bad_index):
    """Validation must not depend on Cedalion being installed."""
    with pytest.raises(ValueError, match="non-negative integer"):
        read_snirf("missing.snirf", recording_index=bad_index)


def test_steps_read_snirf_signature_exposes_recording_index():
    assert "recording_index" in inspect.signature(read_snirf).parameters
    assert "recording_index" in inspect.signature(CedalionAdapter.read_run).parameters


@pytest.mark.cedalion
def test_adapter_reads_single_recording_snirf_with_explicit_index(tmp_path):
    """Real Cedalion pass-through on a single-recording file (skipped without Cedalion)."""
    pytest.importorskip("cedalion")
    from fnirs_flow.acquisition.exports import write_snirf
    from fnirs_flow.acquisition.signals import OpticalSignal

    adapter_module.detect_cedalion()  # sanity: real environment detection works
    time = np.arange(100) / 10.0
    values = np.broadcast_to((100.0 + np.sin(time))[:, None, None], (time.size, 2, 2)).copy()
    signal = OpticalSignal(
        values,
        time,
        [{"channel_id": i, "source_id": "S1", "detector_id": f"D{i}"} for i in (1, 2)],
        np.array([760.0, 850.0]),
        metadata={},
    )
    path: Path = write_snirf(
        signal,
        tmp_path / "single.snirf",
        geometry={
            "unit": "mm",
            "source_frame": "device",
            "optodes": {"S1": [0, 0, 0], "D1": [30, 0, 0], "D2": [10, 0, 0]},
        },
    )
    adapter = CedalionAdapter()
    recording = adapter.read_run(path, recording_index=0)
    assert recording is not None
    assert adapter.provenance.all()[0]["parameters"]["recording_index"] == 0


def test_read_run_handler_passes_recording_index_to_capable_adapter():
    from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler
    from fnirs_flow.execution.operation_contracts import OperationContext, OperationSpec

    captured: dict[str, object] = {}

    class Adapter:
        versions = {"cedalion": "test"}

        def read_run(self, filepath: str, recording_index: int | None = None):
            captured.update(filepath=filepath, recording_index=recording_index)
            return "recording"

    result = BuiltinOperationHandler(OperationSpec(operation_id="read_run"))._execute_read_run(
        OperationContext(
            adapter=Adapter(),
            raw=None,
            parameters={"filepath": "multi.snirf", "recording_index": 2},
        )
    )

    assert result == "recording"
    assert captured == {"filepath": "multi.snirf", "recording_index": 2}


def test_read_run_handler_rejects_recording_index_for_incapable_adapter():
    from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler
    from fnirs_flow.execution.operation_contracts import OperationContext, OperationSpec

    class Adapter:
        versions = {"mne": "1.12"}

        def read_run(self, filepath: str):
            raise AssertionError("must not be called")

    with pytest.raises(ValueError, match="does not support recording_index"):
        BuiltinOperationHandler(OperationSpec(operation_id="read_run"))._execute_read_run(
            OperationContext(
                adapter=Adapter(),
                raw=None,
                parameters={"filepath": "single.snirf", "recording_index": 0},
            )
        )
