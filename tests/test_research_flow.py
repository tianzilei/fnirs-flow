"""Cross-branch wiring and numerical checks for research MethodAtoms."""

from __future__ import annotations

import json
import os
from itertools import combinations
from pathlib import Path

import numpy as np
import pytest


def test_compiled_dot_branches_and_graph(tmp_path, monkeypatch):
    mne = pytest.importorskip("mne")
    pytest.importorskip("networkx")
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowEdge, FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    wavelengths = [760, 850]
    labels = [f"S{i}_D{i} {w}" for i in range(1, 4) for w in wavelengths]
    info = mne.create_info(labels, 10, "fnirs_od")
    for ch in info["chs"]:
        ch["loc"][9] = float(ch["ch_name"].split()[1])
    od = np.random.default_rng(11).normal(size=(6, 20))
    raw = mne.io.RawArray(od, info, verbose=False)
    monkeypatch.setattr(MneNirsAdapter, "read_run", lambda *args: raw.copy())
    atoms, edges = [], []
    library = create_method_atom_library()

    def add(tid, name, **kwargs):
        config = {"readiness_status": "ready", **kwargs}
        atoms.append(library.create_atom(tid, atom_id=name, config_override=config))
        return name

    def link(a, b, target="input_data", source="output_data"):
        edges.append(FlowEdge(id=f"edge{len(edges)}", source=a, source_handle=source, target=b, target_handle=target))

    branches = []
    for index, wave in enumerate(wavelengths):
        model = dict(
            channel_names=labels[index::2],
            wavelength_nm=wave,
            mni_mm=np.eye(3).tolist(),
            brain_mask=[True] * 3,
            source_fluence=np.eye(3).tolist(),
            detector_fluence=np.ones((3, 3)).tolist(),
            reciprocal_fluence=np.ones((3, 2)).tolist(),
        )
        forward = add(
            "atom_dot_adjoint_sensitivity", f"model{wave}", observations=json.dumps(model), voxel_volume_mm3=1
        )
        reach = add("atom_cortical_reachability", f"coverage{wave}", minimum_sensitivity_mm=0)
        inverse = add("atom_dot_spatial_inverse", f"inverse{wave}", lambda1=0.5, lambda2_brain=0.1)
        image = add("atom_dot_absorption_reconstruction", f"image{wave}")
        link(forward, reach)
        link(reach, inverse)
        link(inverse, image, "inverse")
        branches.append(image)
    mix = add("atom_dot_spectral_unmixing", "mix", wavelengths_nm=wavelengths, extinction_per_mm_molar=[[1, 2], [3, 1]])
    link(branches[0], mix)
    link(branches[1], mix, "second_image")
    parcel = add(
        "atom_cortical_parcellation", "parcels", parcel_labels=["a", "b", "c"], chromophore="hbo", weighting="uniform"
    )
    link(mix, parcel)
    fc = add("connectivity_analysis", "fc", method="pearson")
    link(parcel, fc, "haemoglobin", "haemoglobin")
    graph_node = add("graph_theory", "network", threshold=0)
    link(fc, graph_node, "connectivity_matrix", "connectivity_matrix")
    graph = FlowGraph(flow_id="imaging", flow_atoms=atoms, edges=edges)
    dag = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path).execution_dag
    result = RunExecutionResult(run_id="example", status="running")
    output = tmp_path / "outputs"
    ExecutionService()._execute_dag(
        RunContext(run_id="example", data_path="fixture.snirf"), dag.model_dump(), output, result
    )
    assert [a.status for a in result.atom_results] == ["completed"] * 12, [
        (a.atom_id, a.error) for a in result.atom_results
    ]
    docs = {a.atom_id: json.loads((output / a.artifacts[0]["relative_path"]).read_text()) for a in result.atom_results}
    assert len(docs[mix]["lineage"]["input_artifacts"]) == 2
    assert docs[graph_node]["result"]["n_nodes"] == 3
    expected = (2 * od[1::2] - od[::2]) / (5 * 1.25)
    np.testing.assert_allclose(docs[parcel]["result"]["haemoglobin"], expected)


def test_signed_filtrations_against_gudhi():
    gudhi = pytest.importorskip("gudhi")
    from fnirs_flow.execution.network_topology import _cycles, _triplet_indices

    rng = np.random.default_rng(6)
    for n in range(3, 10):
        tri, boundary = _triplet_indices(n)
        pairs = list(combinations(range(n), 2))
        for i in range(30):
            edges = rng.normal(size=len(pairs))
            weights = rng.normal(size=len(tri))
            if i % 2:
                edges, weights = edges.round(1), weights.round(1)
            mask = weights <= edges[boundary].min(axis=1)
            tree = gudhi.SimplexTree()
            for j, pair in enumerate(pairs):
                tree.insert(pair, filtration=-edges[j])
            for t in np.flatnonzero(mask):
                tree.insert(tri[t], filtration=-weights[t])
            tree.persistence(homology_coeff_field=2, persistence_dim_max=True)
            check = sorted(map(tuple, tree.persistence_intervals_in_dimension(1)))
            out = _cycles(n, edges, weights, boundary, mask)
            result = sorted((-h["birth"], np.inf if h["death"] is None else -h["death"]) for h in out)
            assert result == check


def test_named_dot_priors_on_spm_reference(monkeypatch):
    from fnirs_flow.execution import spm_dcm
    from fnirs_flow.execution.operations import OperationContext, create_default_registry
    from fnirs_flow.infrastructure.matlab import loadmat

    if not os.environ.get("FNIRS_SPM_DCM_REFERENCE_DIR"):
        pytest.skip("Optional official fNIRS DCM example is not configured.")
    root = Path(os.environ["FNIRS_SPM_DCM_REFERENCE_DIR"]).resolve()
    files = dict(
        dcm_model_path=str(root / "DCM_fully_connected.mat"),
        position_path=str(root / "ME/POS.mat"),
        green_function_path=str(root / "greens/est_G.mat"),
    )
    model = loadmat(files["dcm_model_path"], simplify_cells=True)["DCM"]
    priors = {r["name"]: r["xyz"].tolist() for r in reversed(model["xY"])}
    registry = create_default_registry()

    class Backend:
        backend_id = "mne_nirs"

    def execute(op, **kwargs):
        return registry.execute(
            op, OperationContext(Backend(), None, {**files, "_inputs": {"spatial_priors": priors}, **kwargs})
        )

    sensitivity = execute("sensitivity_analysis", method="spm_precomputed_mmc")["sensitivity_map"]
    for region, expected in zip(sensitivity["regions"], model["M"]["A"], strict=True):
        np.testing.assert_array_equal(region["node_indices"], expected["node_h"])
        np.testing.assert_array_equal(region["sensitivity_values"], np.stack([expected["S1"], expected["S2"]], axis=-1))
    if not os.environ.get("FNIRS_SPM_ROOT"):
        return

    class Staged(Exception):
        pass

    def inspect_staged_files(directory, script, variables, **kwargs):
        coords = loadmat(directory / "dot_priors.mat")["xyz"]
        np.testing.assert_array_equal(coords, [r["xyz"] for r in model["xY"]])
        assert "spm_dcm_fnirs_estimate" in script
        raise Staged

    monkeypatch.setattr(spm_dcm, "run_spm_script", inspect_staged_files)
    runs = dict(
        zip(model["Y"]["P"]["fname"]["nirs"], [str(root / mode / "NIRS.mat") for mode in ("ME", "MI")], strict=True)
    )
    with pytest.raises(Staged):
        execute("dcm_fnirs", method="spm_deterministic", nirs_paths=runs)
