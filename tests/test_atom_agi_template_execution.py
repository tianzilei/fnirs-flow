"""Trace real configured templates through compilation, dispatch and artifacts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.operations import canonical_operation
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.registry.atom_templates import create_method_atom_library

_ROOT = Path(__file__).resolve().parents[1]
_SNIRF = _ROOT / "Sample/BIDS-NIRS-Tapping-master/sub-01/nirs/sub-01_task-tapping_nirs.snirf"

_TARGETS = {
    "read_run": (None, "import_summary.json"),
    "snirf_reader": (None, "import_summary.json"),
    "optical_density": ("raw_data", "od_summary.json"),
    "atom_optical_density": ("input_data", "od_summary.json"),
    "qc_metrics": ("raw_data", "qc_summary.json"),
    "bad_channel_detection": ("raw_data", "qc_summary.json"),
    "tddr_motion_correction": ("od_data", "motion_report.json"),
    "atom_motion_correction": ("input_data", "motion_report.json"),
    "bandpass_filter": ("input_data", "filter_summary.json"),
    "atom_bandpass_filter": ("input_data", "filter_summary.json"),
    "lowpass_filter": ("input_data", "filter_summary.json"),
    "beer_lambert_law": ("od_data", "hb_summary.json"),
    "atom_mbll_conversion": ("input_data", "hb_summary.json"),
    "plv_connectivity": ("haemoglobin", "_result.json"),
    "coherence_connectivity": ("haemoglobin", "_result.json"),
    "granger_causality": ("haemoglobin", "_result.json"),
}


def _connect(source, source_handle, target, target_handle):
    return FlowEdge(
        id=f"{source}-{target}",
        source=source,
        source_handle=source_handle,
        target=target,
        target_handle=target_handle,
    )


@pytest.mark.parametrize("template_id", _TARGETS)
def test_verified_template_execution(template_id, tmp_path, monkeypatch):
    mne = pytest.importorskip("mne")
    if not _SNIRF.is_file():
        pytest.skip("Public tapping recording unavailable.")
    template_library = create_method_atom_library()
    inputs, suffix = _TARGETS[template_id]
    confirmed = {"readiness_status": "ready"}
    read = template_library.create_atom(
        "read_run" if inputs else template_id, atom_id="read", config_override=confirmed
    )
    assert read is not None
    atoms = [read]
    links = []
    target = read
    if inputs is not None:
        target = template_library.create_atom(template_id, atom_id="tested", config_override=confirmed)
        assert target is not None
        if suffix in {"motion_report.json", "filter_summary.json", "hb_summary.json", "_result.json"}:
            od = template_library.create_atom("optical_density", atom_id="od", config_override=confirmed)
            assert od is not None
            atoms.append(od)
            links.append(_connect("read", "raw_data", "od", "raw_data"))
            if suffix == "_result.json":
                raw = mne.io.read_raw_snirf(_SNIRF, preload=True, verbose="ERROR")
                pair = raw.ch_names[0].rsplit(" ", 1)[0]
                raw.pick([name for name in raw.ch_names if name.rsplit(" ", 1)[0] == pair])
                monkeypatch.setattr("fnirs_flow.adapters.mne_nirs_adapter.read_raw_snirf", lambda _: raw.copy())
                hb = template_library.create_atom("beer_lambert_law", atom_id="hb", config_override=confirmed)
                assert hb is not None
                atoms.append(hb)
                links.extend([_connect("od", "od_data", "hb", "od_data"),
                              _connect("hb", "haemoglobin", target.id, inputs)])
            else:
                links.append(_connect("od", "od_data", target.id, inputs))
        else:
            links.append(_connect("read", "raw_data", target.id, inputs))
        atoms.append(target)
    flow = FlowGraph(flow_id="agi-native-fixture", flow_atoms=atoms, edges=links)
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path / "project")
    scheduled = compiled.execution_dag.atom_map()[target.id]
    assert canonical_operation(scheduled.operation) == canonical_operation(target.operation)
    for key, value in template_library.get(template_id).default_config.items():
        assert scheduled.parameters[key] == value
    outdir = tmp_path / "output"
    result = RunExecutionResult(run_id="agi-native", status="running")
    ExecutionService()._execute_dag(
        RunContext(run_id="agi-native", data_path=str(_SNIRF)),
        compiled.execution_dag.model_dump(),
        outdir,
        result,
    )
    assert result.status == "completed", [(item.atom_id, item.error) for item in result.atom_results]
    receipt = next(item for item in result.atom_results if item.atom_id == target.id)
    assert receipt.provenance["operation"] == canonical_operation(scheduled.operation)
    reports = [artifact for artifact in receipt.artifacts if artifact.get("path", "").endswith(suffix)]
    assert len(reports) == 1, receipt.artifacts
    report = reports[0]
    assert report["atom_id"] == target.id
    content = (outdir / report["relative_path"]).read_bytes()
    assert hashlib.sha256(content).hexdigest() == report["checksum"]
    payload = json.loads(content)
    assert payload
    if suffix == "_result.json":
        assert payload["atom_id"] == target.id
        assert len(payload["template_definition_sha256"]) == 64
        assert payload["template_definition_sha256"] == scheduled.template_definition_sha256
        assert payload["parameter_sources"] == scheduled.parameter_sources
        numerical = payload["result"]
        if template_id == "plv_connectivity":
            np.testing.assert_allclose(np.diag(numerical), np.ones(2))
        elif template_id == "coherence_connectivity":
            assert numerical["band_hz"] == [.01, .1]
            defined = [value for value in numerical["coherence"][1] if value is not None]
            assert defined and all(0 <= value <= 1 for value in defined)
        else:
            assert numerical["direction"] == "channel_1_to_channel_0"
            assert len(numerical["lags"]) == scheduled.parameters["max_lag"]


def test_repeated_qc_records_distinct_paths_and_recomputable_source_hashes(tmp_path):
    mne = pytest.importorskip("mne")
    if not _SNIRF.is_file():
        pytest.skip("Public tapping recording unavailable.")
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

    adapter = MneNirsAdapter(subject="01", outdir=tmp_path)
    raw = mne.io.read_raw_snirf(_SNIRF, preload=True, verbose="ERROR")
    od = adapter.to_optical_density(raw)
    adapter.compute_qc(od, sci_threshold=0.5)
    adapter.compute_qc(od, sci_threshold=0.9)
    adapter.compute_advanced_qc(raw, od=od)
    reports = [item for item in adapter.artifacts.all() if item.artifact_type in {"QCReport", "QCChannels"}]
    assert len(reports) == len({item.artifact_id for item in reports}) == len({item.path for item in reports}) == 6
    for item in reports:
        assert hashlib.sha256(Path(item.path).read_bytes()).hexdigest() == item.sha256
    summary = json.loads(Path(reports[-2].path).read_text())
    for signal, key in ((raw, "intensity_float64_le_sha256"), (od, "od_float64_le_sha256")):
        expected = hashlib.sha256(np.ascontiguousarray(signal.get_data(), dtype="<f8")).hexdigest()
        assert summary["signal_receipts"][key] == expected
