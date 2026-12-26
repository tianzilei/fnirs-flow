"""Verify the authored Cedalion templates on the pinned Cedalion stack."""

# Probe optional dependencies before importing the Cedalion APIs below.
# ruff: noqa: E402

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest

from tests.data_paths import DATA_ROOT

cedalion = pytest.importorskip("cedalion")
xr = pytest.importorskip("xarray")

from cedalion.io import read_snirf
from cedalion.nirs.common import channel_distances, get_extinction_coefficients
from cedalion.nirs.cw import int2od, od2conc
from cedalion.sigproc.quality import psp

from fnirs_flow.adapters.cedalion_adapter import CedalionAdapter
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.registry.atom_templates import create_method_atom_library

pytestmark = pytest.mark.cedalion
_TAPPING = Path(os.getenv("FNIRS_RESEARCH_TAPPING_DIR", DATA_ROOT / "Sample/BIDS-NIRS-Tapping-master"))
_PATH = _TAPPING / "sub-01/nirs/sub-01_task-tapping_nirs.snirf"
_CASES = {
    "cedalion_snirf_reader": "snirf_reader",
    "cedalion_optical_density": "optical_density",
    "cedalion_beer_lambert": "beer_lambert_law",
    "atom_channel_distance_computation": "channel_distance_computation",
    "atom_extinction_coefficients": "extinction_coefficients",
    "atom_psp_quality_metric": "peak_spectral_power",
}


@pytest.fixture(scope="module")
def recording_path():
    if not _PATH.is_file():
        pytest.skip("The public tapping SNIRF recording is unavailable.")
    return _PATH


@pytest.fixture(scope="module")
def registry():
    return create_default_registry()


def _assert_native(operation, value, reference):
    intensity = reference.get_timeseries("amp")
    if operation == "snirf_reader":
        xr.testing.assert_identical(value.get_timeseries("amp"), intensity)
    elif operation == "optical_density":
        xr.testing.assert_allclose(value.get_timeseries("od"), int2od(intensity.where(intensity > 0)))
    elif operation == "beer_lambert_law":
        od = int2od(intensity.where(intensity > 0))
        wavelengths = od.wavelength.values.astype(float)
        dpf = xr.DataArray(np.full(len(wavelengths), 6.0), dims=["wavelength"], coords={"wavelength": wavelengths})
        xr.testing.assert_allclose(value.get_timeseries("conc"), od2conc(od, reference.geo3d, dpf))
    elif operation == "channel_distance_computation":
        xr.testing.assert_identical(value, channel_distances(intensity, reference.geo3d))
        assert np.min(value.pint.dequantify().values) > 0
    elif operation == "extinction_coefficients":
        xr.testing.assert_identical(value, get_extinction_coefficients("prahl", reference.wavelengths))
    else:
        od = int2od(intensity.where(intensity > 0))
        expected, mask = psp(od, 10 * cedalion.units.s, .1)
        xr.testing.assert_allclose(value["psp"], expected)
        xr.testing.assert_identical(value["pass_mask"], mask)
        assert np.any(np.isfinite(value["psp"].pint.dequantify().values))


@pytest.mark.parametrize("operation", list(_CASES.values()))
def test_cedalion_runtime_reference(registry, operation, recording_path):
    adapter = CedalionAdapter()
    raw = adapter.read_run(recording_path)
    params = {}
    if operation == "snirf_reader":
        raw = None
        params["filepath"] = str(recording_path)
    elif operation in {"beer_lambert_law", "peak_spectral_power"}:
        raw = adapter.to_optical_density(raw)
    actual = registry.execute(operation, OperationContext(adapter, raw, params, ExecutionService()))
    _assert_native(operation, actual, read_snirf(recording_path)[0])


@pytest.mark.parametrize("operation", list(_CASES.values()))
def test_cedalion_runtime_rejects(registry, operation, recording_path):
    adapter = CedalionAdapter()
    raw = adapter.read_run(recording_path)
    params = {}
    if operation == "snirf_reader":
        raw, params = None, {"filepath": str(recording_path.parent / "nonexistent.snirf")}
    elif operation == "optical_density":
        params["nonpositive_policy"] = "invalid"
    elif operation == "beer_lambert_law":
        raw = adapter.to_optical_density(raw)
        params["ppf"] = [6.0]
    elif operation == "channel_distance_computation":
        raw = [1.0, 2.0]
    elif operation == "extinction_coefficients":
        raw = [760.0, float("nan")]
    else:
        raw = adapter.to_optical_density(raw)
        params["window_length_s"] = 0.0
    with pytest.raises((ValueError, RuntimeError, FileNotFoundError)):
        registry.execute(operation, OperationContext(adapter, raw, params, ExecutionService()))


@pytest.mark.parametrize("template_id", _CASES)
def test_cedalion_template_execution(template_id, registry, tmp_path, recording_path):
    library = create_method_atom_library()
    operation = _CASES[template_id]
    ready = {"readiness_status": "ready"}
    target = library.create_atom(template_id, atom_id="measure", config_override=ready)
    atoms = [target]
    edges = []
    if operation in {"optical_density", "beer_lambert_law", "peak_spectral_power", "channel_distance_computation"}:
        reader = library.create_atom("cedalion_snirf_reader", atom_id="reader", config_override=ready)
        atoms.insert(0, reader)
        upstream = reader
        if operation in {"beer_lambert_law", "peak_spectral_power"}:
            optical = library.create_atom("cedalion_optical_density", atom_id="od", config_override=ready)
            atoms.insert(1, optical)
            edges.append(FlowEdge(id="raw", source=reader.id, source_handle="raw_data",
                                  target=optical.id, target_handle="raw_data"))
            upstream = optical
        source_port = next(port.name for port in upstream.ports if port.direction == "out")
        target_port = next(port.name for port in target.ports if port.direction == "in")
        edges.append(FlowEdge(id="input", source=upstream.id, source_handle=source_port,
                              target=target.id, target_handle=target_port))
    elif operation == "extinction_coefficients":
        target.config["observations"] = [float(w) for w in read_snirf(recording_path)[0].wavelengths]
    graph = FlowGraph(flow_id="agi-cedalion", flow_atoms=atoms, edges=edges)
    compiled = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)
    assert compiled.execution_dag.atom_map()[target.id].backend_id == "cedalion"
    observed = []
    service = ExecutionService(registry=registry, atom_observer=lambda op, _, params, value: observed.append(value))
    result = RunExecutionResult(run_id="cedalion", status="running")
    output = tmp_path / "outputs"
    service._execute_dag(RunContext(run_id="cedalion", data_path=str(recording_path)),
                         compiled.execution_dag.model_dump(), output, result)
    receipt = next(item for item in result.atom_results if item.atom_id == target.id)
    assert receipt.status == "completed", receipt.error
    assert receipt.provenance["backend_id"] == "cedalion"
    files = [item for item in receipt.artifacts if item["relative_path"]]
    assert files
    for artifact in files:
        assert artifact["atom_id"] == target.id
        assert hashlib.sha256((output / artifact["relative_path"]).read_bytes()).hexdigest() == artifact["checksum"]
    if operation != "snirf_reader":
        _assert_native(operation, observed[-1], read_snirf(recording_path)[0])
    assert any(json.loads((output / item["relative_path"]).read_bytes()) for item in files
               if item["relative_path"].endswith(".json"))


def test_cedalion_content_hash_includes_axis_and_geometry_changes():
    from types import SimpleNamespace

    from fnirs_flow.adapters.cedalion_adapter import _compute_recording_hash

    signal = xr.DataArray([[1., 2.]], dims=["channel", "time"], coords={"channel": ["S1D1"], "time": [0., 1.]})
    geo = xr.DataArray([[0., 0., 0.], [30., 0., 0.]], dims=["label", "axis"])
    base = SimpleNamespace(timeseries={"amp": signal}, geo3d=geo)
    axes = SimpleNamespace(timeseries={"amp": signal.assign_coords(time=[0., 2.])}, geo3d=geo)
    geometry = SimpleNamespace(timeseries={"amp": signal}, geo3d=geo + 1)
    assert len({_compute_recording_hash(record) for record in [base, axes, geometry]}) == 3
