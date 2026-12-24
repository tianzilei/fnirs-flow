"""Independent checks of the network, inverse imaging and geometry MethodAtoms."""

from __future__ import annotations

import csv
import json
from itertools import combinations

import numpy as np
import pytest

from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.registry.atom_templates import create_method_atom_library
from fnirs_flow.registry.methodatom_library import PACKAGE_LIBRARY_DIR


class Backend:
    backend_id = "mne_nirs"


@pytest.fixture(scope="module")
def execute():
    registry = create_default_registry()

    def run(op, raw=None, **params):
        return registry.execute(op, OperationContext(Backend(), raw, params))

    return run


def test_research_templates_and_evidence():
    def rows(name):
        with (PACKAGE_LIBRARY_DIR / (name + ".csv")).open(newline="") as stream:
            return list(csv.DictReader(stream))

    sources = {r["source_id"]: r for r in rows("sources")}
    links = {r["evidence_ref"]: r for r in rows("atom_evidence_links") if r["target_object_type"] == "method_atom"}
    library = create_method_atom_library()
    registry = create_default_registry()
    found = set()
    for template in library.all():
        if "research" not in template.tags:
            continue
        op = template.operation
        assert op not in found
        found.add(op)
        assert registry.get(op).handler_factory_for("mne_nirs")
        assert all(v is None for v in template.default_config.values())
        assert set(template.default_config) <= set(template.parameter_specs)
        excluded = template.metadata.get("excluded_evidence_refs", [])
        assert template.evidence_refs or excluded
        for ref in [*template.evidence_refs, *excluded]:
            link = links[ref]
            assert (link["review_verdict"] == "CONFIRMED") == (ref in template.evidence_refs)
            assert link["target_object_id"] == "ATOM_" + op
            source = sources[link["source_id"]]
            assert source["source_path_or_url"].startswith("https://")
            if link["link_id"].startswith("EVLINK_REVIEW_"):
                assert source["doi"] and source["year"].isdigit() and source["content_level"] == "full_text"
            else:
                assert source["year"] == "2026"
    assert len(found) == 24
    for op in found:
        assert sum(a.operation == op for a in library.all()) == 1
    for tid in ["atom_dcm_fnirs", "atom_sensitivity_analysis"]:
        (port,) = library.get(tid).input_ports
        assert port.name == "spatial_priors" and not port.required


def test_triangle_hofc_edge_and_signed_closure(execute):
    x = np.random.default_rng(43).normal(size=(5, 30))
    z = np.array([(row - row.mean()) / row.std() for row in x])
    products = np.array([z[i] * z[j] for i, j in combinations(range(5), 2)])
    efc = execute("edge_centric_connectivity", x)
    np.testing.assert_allclose(efc["connectivity_matrix"], np.corrcoef(products))
    full = execute("triplet_cofluctuation", x)
    expected = []
    for i, j, k in combinations(range(5), 3):
        a, b, c = z[[i, j, k]]
        t = a * b * c
        w = np.abs((t - t.mean()) / t.std()) * np.where((a * b > 0) & (a * c > 0), 1, -1)
        expected.append(np.where((w > 0) & (w > np.minimum.reduce([a * b, b * c, a * c])), w, 0))
    hofc = execute("higher_order_connectivity", x)
    np.testing.assert_allclose(hofc["hofc"], np.mean(expected, axis=1))
    part = execute("triplet_cofluctuation", x, frame_indices="[1,4,6]")
    np.testing.assert_allclose(part["weights"], full["weights"][[1, 4, 6]])
    result = execute("simplicial_complex", full)
    np.testing.assert_allclose(np.where(~result["included"] & (full["weights"] > 0), full["weights"], 0).T, expected)
    for bad in [[1, 1], [-1], [40], [1.5]]:
        with pytest.raises(ValueError, match="frame_indices"):
            execute("triplet_cofluctuation", x, frame_indices=bad)
    with pytest.raises(ValueError, match="constant"):
        execute("higher_order_connectivity", np.ones((3, 40)))


def test_signed_persistence_essential_and_zero_length(execute):
    obj = dict(
        nodes=list("abc"),
        frame_indices=[0, 1, 2],
        edges=[[2, 1, -1]] * 3,
        triples=[[0, 1, 2]],
        weights=[[-3], [0], [-1]],
    )
    complex_ = execute("simplicial_complex", obj)
    intervals = execute("persistent_homology", complex_)
    first, second, third = intervals["h1"]
    assert first[0]["birth"] == -1 and first[0]["death"] == -3
    assert second[0]["death"] is None and third == []
    scaffold = execute("homological_scaffold", intervals)
    np.testing.assert_array_equal(scaffold["scaffold"], 2 * (np.ones((3, 3)) - np.eye(3)))
    summary = execute("persistence_summary", intervals, thresholds=[2, 1, -1, -2, -3, -4])["frames"]
    np.testing.assert_array_equal(summary[0]["betti1"], [0, 0, 1, 1, 0, 0])
    assert summary[0]["finite_entropy_nats"] == 0 and summary[1]["finite_entropy_nats"] is None
    complex_["included"][1, 0] = True
    with pytest.raises(ValueError, match="violating"):
        execute("persistent_homology", complex_)


def test_fisher_reference_and_no_self_comparison(execute):
    rng = np.random.default_rng(23)
    matrices = np.array([np.corrcoef(rng.normal(size=(6, 40))) for _ in range(4)])
    names = list("abcdef")
    ref = execute("normative_connectome", matrices[:3], reference_ids=list("xyz"), node_names=names)
    out = execute("functional_connectivity_similarity", matrices[-1], node_names=names, subject_id="u", reference=ref)
    for i in range(6):
        vals = np.arctanh(np.delete(matrices[:, i], i, axis=1))
        assert out["similarity"][i] == pytest.approx(np.corrcoef(vals[-1], vals[:3].mean(axis=0))[0, 1])
    for subject, nodes in [("x", names), ("u", names[::-1])]:
        with pytest.raises(ValueError, match="node order"):
            execute(
                "functional_connectivity_similarity", matrices[-1], node_names=nodes, subject_id=subject, reference=ref
            )


def sensitivity(wavelength=760):
    return dict(
        sensitivity_mm=[[1.0, 0.5, 0, 1], [0.1, 0.9, 0, 1], [2.0, 0.4, 0, 1]],
        mni_mm=[[0, 0, 0], [3, 4, 0], [10, 10, 10], [0, 1, 1]],
        wavelength_nm=wavelength,
        channel_names=["a", "b", "c"],
        brain_mask=[True, True, True, False],
    )


def test_adjoint_fluences_and_mask(execute):
    obj = sensitivity()
    a = np.array(obj.pop("sensitivity_mm"))
    obj.update(source_fluence=a, detector_fluence=np.ones_like(a), reciprocal_fluence=[[1, 3]] * 3)
    out = execute("dot_adjoint_sensitivity", obj, voxel_volume_mm3=2)
    np.testing.assert_allclose(out["sensitivity_mm"], a)
    np.testing.assert_array_equal(
        execute("cortical_reachability", out, minimum_sensitivity_mm=0)["covered"], [True, True, False, False]
    )
    with pytest.raises(ValueError, match="No brain"):
        execute("cortical_reachability", out, minimum_sensitivity_mm=10)
    obj["reciprocal_fluence"] = [[0, 3]] * 3
    with pytest.raises(ValueError, match="reciprocal"):
        execute("dot_adjoint_sensitivity", obj, voxel_volume_mm3=2)


def test_dot_forward_inverse_parcels_and_priors(execute):
    # Compare the channel-space solve with an independent augmented least-squares system.
    measured = np.array([[0.3, 0.2], [0.1, 0.2], [0.05, 0.15]])
    images = []
    for wave in [760, 850]:
        cov = execute("cortical_reachability", sensitivity(wave), minimum_sensitivity_mm=0)
        inv = execute("dot_spatial_inverse", cov, lambda1=0.2, lambda2_brain=0.1, lambda2_scalp=0.4)
        a = cov["sensitivity_mm"]
        s = np.sum(a * a, axis=0)
        scale = np.sqrt(s + np.r_[[0.1 * s[:3].max()] * 3, 0.4 * s[3]])
        penalty = 0.2 * np.linalg.norm(a / scale, 2)
        expected = np.linalg.lstsq(
            np.vstack([a, penalty * np.diag(scale)]), np.vstack([np.eye(3), np.zeros((4, 3))]), rcond=None
        )[0]
        np.testing.assert_allclose(inv["inverse_per_mm"], expected, atol=1e-12)
        with pytest.raises(ValueError, match="channel names"):
            execute("dot_absorption_reconstruction", measured, inverse=inv, channel_names=list("aab"))
        image = execute(
            "dot_absorption_reconstruction",
            measured[::-1],
            inverse=inv,
            channel_names=list("cba"),
            alignment_id="shared-grid",
        )
        np.testing.assert_allclose(image["absorption_per_mm"], expected[:2] @ measured)
        images.append(image)
    ext = np.array([[1.0, 2.0], [3.0, 1.0]])
    with pytest.raises(ValueError, match="order"):
        execute(
            "dot_spectral_unmixing",
            images[1],
            second_image=images[0],
            wavelengths_nm=[760, 850],
            extinction_per_mm_molar=ext,
        )
    conc = execute(
        "dot_spectral_unmixing",
        images[0],
        second_image=images[1],
        wavelengths_nm=[760, 850],
        extinction_per_mm_molar=ext,
    )
    np.testing.assert_allclose(conc["hbo"] + 2 * conc["hbr"], images[0]["absorption_per_mm"])
    with pytest.raises(ValueError, match="sampling rate"):
        execute(
            "dot_spectral_unmixing",
            images[0],
            second_image={**images[1], "sample_grid": [10, 0, "None"]},
            wavelengths_nm=[760, 850],
            extinction_per_mm_molar=ext,
        )
    out = execute(
        "cortical_parcellation", conc, parcel_labels=["A", "A", "B", ""], chromophore="hbo", weighting="sensitivity"
    )
    np.testing.assert_allclose(out["haemoglobin"][0], np.average(conc["hbo"], axis=0, weights=[3.1, 1.8]))
    assert out["uncovered"] == ["B"]
    activation = execute("dot_activation_map", conc, chromophore="hbo", sample_contrast=[1, -1])
    np.testing.assert_allclose(activation["activation"], conc["hbo"][:, 0] - conc["hbo"][:, 1])
    activation["activation"] = [0.6, 1.0]
    error = execute("source_localization_error", activation, true_peak_mm=[0, 0, 0])
    assert error == {"peak_error_mm": 5.0, "containment_diameter_50_mm": 10.0}
    prior = execute("dot_spatial_priors", activation, region_sources={"motor": [1, 2], "visual": [0]})
    assert prior["spatial_priors"] == {"visual": [0, 0, 0], "motor": [3, 4, 0]}
    with pytest.raises(ValueError, match="covered"):
        execute("dot_spatial_priors", activation, region_sources={"outside": [2]})


def test_spm_reorders_priors_and_uses_selected_green_nodes(execute, tmp_path):
    from scipy.io import savemat

    from fnirs_flow.execution.spm_dcm import ordered_dot_priors

    coords = {"a": [1, 2, 3], "b": [4, 5, 6]}
    np.testing.assert_array_equal(ordered_dot_priors([{"name": "b"}, {"name": "a"}], coords), [[4, 5, 6], [1, 2, 3]])
    with pytest.raises(ValueError, match="labels"):
        ordered_dot_priors({"name": "b"}, coords)
    data = {
        "dcm_model_path": {
            "DCM": {
                "Y": {"P": {"wav": 760.0, "rois": 1.0}},
                "options": {"rs": 0.4},
                "xY": {"name": "M1", "xyz": [0, 0, 0]},
            }
        },
        "position_path": {"R": {"s": {"label": 1}, "d": {"label": 1, "xyzH": [0, 0, 0]}, "ch_sd": [1, 1, 1]}},
        "green_function_path": {"G": {"s": [2.0, 4.0], "d": [3.0, 5.0], "xyz": [[0, 2], [0, 0], [0, 0]]}},
    }
    params = {"method": "spm_precomputed_mmc", "_project_dir": str(tmp_path)}
    for name, content in data.items():
        params[name] = name + ".mat"
        savemat(tmp_path / params[name], content)
    out = execute("sensitivity_analysis", _inputs={"spatial_priors": {"M1": [2, 0, 0]}}, **params)
    assert out["sensitivity_map"]["regions"][0]["node_indices"].tolist() == [2]
    assert "ordered_dot_xyz_mm" in out["sensitivity_map"]["source_sha256"]
    with pytest.raises(ValueError, match="spm_deterministic"):
        execute("dcm_fnirs", method="spm_prepared_fisher", _inputs={"spatial_priors": coords})


def test_scalp_and_pca_geometry(execute):
    target = np.array([[10.0, 0, 0], [0, 10.0, 0], [0, 0, 10.0], [-10.0, 0, 0]])
    source = target[:, [1, 2, 0]] + 5
    registered = execute(
        "scalp_pointcloud_registration", dict(scalp_mm=source, measured_fiducials_mm=source, atlas_fiducials_mm=target)
    )
    np.testing.assert_allclose(registered["scalp_mm"], target, atol=1e-10)
    mean = np.vstack([target * 0.9, target * 0.6])
    fit = execute(
        "pca_head_model_warping",
        registered,
        mean_vertices_mm=mean,
        modes_mm=[mean / 9],
        tissues=["scalp"] * 4 + ["cortex"] * 4,
        min_separation_mm=1.0,
    )
    np.testing.assert_allclose(fit["vertices_mm"][:4], target, atol=1e-6)
    assert fit["requires_mesh_qc"]


def test_causalmorph_reproducible_orthogonal_and_rejects_cycles(execute):
    x = np.random.default_rng(431).normal(size=(120, 3))
    x[:, 2] += x[:, 1] ** 2
    p = dict(
        node_names=list("abc"),
        random_state=84,
        independent_samples=True,
        parent_graph=[[0, 0, 0], [0, 0, 0], [1, 1, 0]],
        causal_order=[0, 1, 2],
    )
    out = execute("causal_morph", x, **p)
    assert out["synthetic_residual_nodes"] == ["c"]
    np.testing.assert_array_equal(out["transformed"], execute("causal_morph", x, **p)["transformed"])
    np.testing.assert_array_equal(out["transformed"][:, :2], x[:, :2])
    assert not np.allclose(out["transformed"][:, 2], x[:, 2])
    with pytest.raises(ValueError, match="independent_samples"):
        execute("causal_morph", x, **{**p, "independent_samples": False})
    with pytest.raises(ValueError, match="lower triangular"):
        execute("causal_morph", x, **{**p, "causal_order": [2, 1, 0]})


def test_optional_directed_fit(execute):
    pytest.importorskip("lingam")
    x = np.random.default_rng(85).laplace(size=(500, 2))
    x[:, 1] += 2 * x[:, 0]
    out = execute("direct_lingam", x, node_names=["A", "B"], independent_samples=True, random_state=5)
    assert out["causal_order"] == [0, 1]
    assert out["adjacency_target_by_source"][1, 0] == pytest.approx(2.0, abs=0.25)


def test_optional_official_embeddings(execute):
    pytest.importorskip("mtrenirs.models")
    pytest.importorskip("mtrenirs.alignment")
    p = dict(channel_names=list("abcd"), channel_types=["hbo"] * 4)
    x = np.random.default_rng(8).normal(size=(4, 200))
    montage = execute(
        "montage_harmonization",
        x,
        positions_m=[[-0.03, 0.08, 0.05], [-0.01, 0.085, 0.055], [0.03, 0.08, 0.05], [0.01, 0.085, 0.055]],
        **p,
    )
    out = execute("mtrenirs_embedding", x, sfreq=10, montage=montage, **p)
    assert out["embeddings"].shape == (2, 4, 128)
    with pytest.raises(ValueError, match="10 Hz"):
        execute("mtrenirs_embedding", x, sfreq=12, montage=montage, **p)


def test_compiled_topology_run_and_artifact_lineage(tmp_path, monkeypatch):
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowEdge, FlowGraph

    x = np.random.default_rng(1).normal(size=(5, 12))
    monkeypatch.setattr(MneNirsAdapter, "read_run", lambda *args: x.copy())
    names = ["triplet_cofluctuation", "simplicial_complex", "persistent_homology", "homological_scaffold"]
    library = create_method_atom_library()
    atoms = [library.create_atom("atom_" + n, atom_id=n, config_override={"readiness_status": "ready"}) for n in names]
    edges = [
        FlowEdge(id=f"edge{i}", source=a.id, source_handle="output_data", target=b.id, target_handle="input_data")
        for i, (a, b) in enumerate(zip(atoms, atoms[1:]))
    ]
    graph = FlowGraph(flow_id="signed", flow_atoms=atoms, edges=edges)
    dag = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path).execution_dag
    result = RunExecutionResult(run_id="example", status="running")
    output = tmp_path / "outputs"
    ExecutionService()._execute_dag(
        RunContext(run_id="example", data_path="fixture.snirf"), dag.model_dump(), output, result
    )
    assert [a.status for a in result.atom_results] == ["completed"] * 4, [
        (a.atom_id, a.error) for a in result.atom_results
    ]
    docs = [json.loads((output / a.artifacts[0]["relative_path"]).read_text()) for a in result.atom_results]
    assert docs[-1]["result"]["frame_count"] == 12
    for prev, current in zip(result.atom_results, docs[1:]):
        assert current["lineage"]["input_artifacts"][0]["sha256"] == prev.artifacts[0]["checksum"]


def test_shared_graph_algorithms_keep_existing_interfaces(execute):
    x = np.random.default_rng(31).normal(size=(5, 12))
    fc = execute("pearson", x)
    for operation in ("resting_connectivity", "connectivity_analysis", "correlation_analysis"):
        np.testing.assert_allclose(execute(operation, x), fc)
    assert execute("graph_theory", fc, threshold=0.2) == execute("graph_theory_metrics", fc, threshold=0.2)


def test_edge_statistics_span_time_blocks(execute):
    data = np.random.default_rng(21).normal(size=(6, 71_101))
    z = (data - data.mean(axis=1, keepdims=True)) / data.std(axis=1, keepdims=True)
    expected = np.corrcoef([z[i] * z[j] for i, j in combinations(range(6), 2)])
    result = execute("edge_centric_connectivity", data)
    np.testing.assert_allclose(result["connectivity_matrix"], expected, atol=1e-12)


def test_optional_tapping_recordings(execute):
    """Exercise long recordings and an independent target. No clinical reference is estimated."""
    import os
    from pathlib import Path

    dataset = os.environ.get("FNIRS_RESEARCH_TAPPING_DIR")
    if not dataset:
        pytest.skip("Optional BIDS-NIRS tapping example is not configured.")
    mne = pytest.importorskip("mne")
    paths = sorted(Path(dataset).glob("sub-*/nirs/*_task-tapping_nirs.snirf"))
    assert len(paths) >= 5
    ids = [p.parents[1].name for p in paths[:5]]
    matrices = []
    names = []
    for path in paths[:5]:
        raw = mne.io.read_raw_snirf(path, preload=True, verbose="ERROR")
        od = mne.preprocessing.nirs.optical_density(raw, verbose="ERROR")
        # Some NumPy/Accelerate builds set spurious flags inside MNE's GEMM.
        # Check every sample by independently projecting the Hb result back to OD.
        from mne.preprocessing.nirs._beer_lambert_law import _load_absorption

        with np.errstate(divide="ignore", over="ignore", invalid="ignore"):
            hb = mne.preprocessing.nirs.beer_lambert_law(od, ppf=6.0)
        assert np.isfinite(hb.get_data()).all()
        waves = np.array([ch["loc"][9] for ch in od.info["chs"]]).reshape(-1, 2)
        assert np.all(waves == waves[0])
        lengths = mne.preprocessing.nirs.source_detector_distances(od.info)[::2]
        design = lengths[:, None, None] * 6.0 * _load_absorption(waves[0])
        recover = np.einsum("pwc,pct->pwt", design, hb.get_data().reshape(-1, 2, hb.n_times)) * 1e3
        np.testing.assert_allclose(recover.reshape(-1, hb.n_times), od.get_data(), atol=1e-12, rtol=1e-10)
        hb.filter(0.01, 0.2, verbose="ERROR")
        hbo = hb.copy().pick("hbo")
        if not names:
            names = hbo.ch_names
        assert hbo.ch_names == names
        tri = execute("higher_order_connectivity", hb, chromophore="hbo")
        efc = execute("edge_centric_connectivity", hb, chromophore="hbo")
        assert np.isfinite(tri["hofc"]).all() and np.isfinite(efc["connectivity_matrix"]).all()
        weights = execute(
            "triplet_cofluctuation", hb, chromophore="hbo", frame_indices=np.linspace(0, hb.n_times - 1, 8, dtype=int)
        )
        intervals = execute("persistent_homology", execute("simplicial_complex", weights))
        assert execute("homological_scaffold", intervals)["frame_count"] == 8
        matrices.append(execute("resting_connectivity", hbo))
    ref = execute("normative_connectome", matrices[:-1], reference_ids=ids[:-1], node_names=names)
    score = execute(
        "functional_connectivity_similarity", matrices[-1], reference=ref, node_names=names, subject_id=ids[-1]
    )
    assert len(score["similarity"]) == len(names) and np.isfinite(score["similarity"]).all()
