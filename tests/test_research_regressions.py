"""Counterexamples from the research MethodAtom audit, using synthetic data."""

import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from scipy.io import savemat
from scipy.sparse import csc_matrix

from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.acquisition_handlers import edge_inputs
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.execution.spm_dcm import read_spm_dcm_result
from fnirs_flow.execution.spm_optical_sensitivity import spm_optical_sensitivity
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.registry.atom_templates import create_method_atom_library
from fnirs_flow.settings import Settings
from fnirs_flow.validation.graph import validate_graph

library = create_method_atom_library()
registry = create_default_registry()


def run_atom(op, raw=None, **params):
    return registry.execute(op, OperationContext(SimpleNamespace(backend_id="mne_nirs"), raw, params))


def new(tid, aid, **params):
    return library.create_atom(tid, atom_id=aid, config_override={"readiness_status": "ready", **params})


@pytest.mark.parametrize("labelled", [False, True])
def test_batch_identity(tmp_path, labelled):
    root = tmp_path
    rng = np.random.default_rng(13)

    signals = {s: rng.normal(size=(5, 30)) for s in ["A", "B", "C"]}
    names = list("VWXYZ")

    nodes = [
        new("atom_resting_connectivity", "fc"),
        new(
            "atom_normative_connectome",
            "refs",
            observations=[np.corrcoef(signals[k]).tolist() for k in ["A", "B"]],
            reference_ids=["A", "B"],
            node_names=names,
        ),
        new("atom_functional_connectivity_similarity", "score", node_names=names, subject_id="C"),
    ]
    edges = [
        FlowEdge(id=source, source=source, target="score", source_handle="output_data", target_handle=target)
        for source, target in [("fc", "input_data"), ("refs", "reference")]
    ]
    graph = FlowGraph(flow_id="fc_audit", flow_atoms=nodes, edges=edges)
    dag = compile_flow(
        graph.model_dump(mode="json", by_alias=True, exclude_none=True), Path(root)
    ).execution_dag.model_dump()
    for s in ["C", "A"]:
        raw = signals[s].copy()
        if labelled:
            mne = pytest.importorskip("mne")
            raw = mne.io.RawArray(raw, mne.create_info(names, 10, "hbo"), verbose=False)
            raw.reorder_channels(names[::-1])
        result = RunExecutionResult(run_id=s, status="running")
        run = RunContext(run_id=s, subject=s, data_path=s + ".snirf")
        out = Path(root) / "outputs"
        with patch.object(MneNirsAdapter, "read_run", return_value=raw):
            ExecutionService()._execute_dag(run, dag, out, result)
        a = next(i for i in result.atom_results if i.atom_id == "score")
        if s == "A":
            assert a.status == "failed" and "subject_id" in a.error
        else:
            assert a.status == "completed", a.error
            val = json.loads((out / a.artifacts[0]["relative_path"]).read_text())["result"]
            assert val["subject_id"] == s
            reference = run_atom(
                "normative_connectome", [np.corrcoef(signals[k]) for k in ("A", "B")],
                node_names=names, reference_ids=["A", "B"],
            )
            expected = run_atom(
                "functional_connectivity_similarity", np.corrcoef(signals[s]),
                reference=reference, node_names=names, subject_id=s,
            )
            np.testing.assert_allclose(val["similarity"], expected["similarity"])


@pytest.mark.parametrize(
    ("template", "handle"), [("atom_optical_density", "input_data"), ("optical_density", "raw_data")]
)
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_reader_identity_and_cache_lineage(tmp_path, template, handle, order):
    root = tmp_path
    path = root / "demo.snirf"
    path.write_bytes(b"mock")
    nodes = []
    edges = []
    for i in order:
        nodes.append(
            library.create_atom(
                "snirf_reader", atom_id=f"r{i}", config_override={"readiness_status": "ready", "recording_index": i}
            )
        )
        nodes.append(library.create_atom(template, atom_id=f"od{i}", config_override={"readiness_status": "ready"}))
        edges.append(
            FlowEdge(id=f"e{i}", source=f"r{i}", target=f"od{i}", source_handle="raw_data", target_handle=handle)
        )
    graph = FlowGraph(flow_id="reader_audit", flow_atoms=nodes, edges=edges)
    from fnirs_flow.infrastructure.preprocessing_cache import cached_signal

    seen = []

    def read(self, path, recording_index=None, **ignored):
        return cached_signal({}, lambda: SimpleNamespace(index=recording_index))

    def od(self, raw, *args, **kwargs):
        seen.append(raw.index)
        return cached_signal({}, lambda: raw)

    dag = compile_flow(
        graph.model_dump(mode="json", by_alias=True, exclude_none=True), Path(root)
    ).execution_dag.model_dump()
    result = RunExecutionResult(run_id="demo", status="running")
    run = RunContext(run_id="demo", subject="sample", data_path=str(path))
    with patch.object(MneNirsAdapter, "read_run", read), patch.object(MneNirsAdapter, "to_optical_density", od):
        ExecutionService(runtime_settings=Settings(preprocessing_cache=True))._execute_dag(
            run, dag, Path(root) / "outputs", result
        )
    assert all(a.status == "completed" for a in result.atom_results), result.atom_results
    assert sorted(seen) == [0, 1]
    keys = [a.provenance["preprocessing_cache"]["key"] for a in result.atom_results if a.atom_id.startswith("od")]
    assert len(set(keys)) == 2


def test_parcel_metadata():
    rng = np.random.default_rng(37)
    obj = dict(
        source_indices=np.arange(4),
        hbo=rng.normal(size=(4, 24)),
        hbr=rng.normal(size=(4, 24)),
        unit="M",
        summed_mm=[1.0, 2.0, 3.0, 4.0],
    )
    out = run_atom("cortical_parcellation", obj, parcel_labels=list("WXYZ"), weighting="uniform", chromophore="hbr")
    edge = {"target": "top", "target_handle": "input_data", "source": "p", "source_handle": "haemoglobin"}
    inputs = edge_inputs("top", [edge], {"p": out})
    with pytest.raises(ValueError, match="chromophore"):
        run_atom("higher_order_connectivity", _inputs=inputs, chromophore="hbo")
    net = run_atom("higher_order_connectivity", _inputs=inputs, chromophore="hbr")
    assert net["nodes"] == list("WXYZ")
    np.testing.assert_allclose(net["hofc"], run_atom("higher_order_connectivity", obj["hbr"])["hofc"])
    fc = run_atom("resting_connectivity", _inputs=inputs)
    assert fc["node_names"] == list("WXYZ") and fc["chromophore"] == "hbr"
    params = dict(node_names=fc["node_names"], reference_ids=["A", "B"])
    ref = run_atom("normative_connectome", [fc, fc], **params)
    assert ref["chromophore"] == "hbr"
    other = dict(fc, chromophore="hbo")
    with pytest.raises(ValueError, match="chromophore"):
        run_atom("normative_connectome", [fc, other], **params)
    with pytest.raises(ValueError, match="chromophore"):
        run_atom("functional_connectivity_similarity", other, reference=ref, subject_id="C")


def test_dot_identity():
    mne = pytest.importorskip("mne")

    def one(w, amp):
        names = [f"S1_D1 {w}", f"S2_D2 {w}"]
        info = mne.create_info(names, 10, "fnirs_od")
        for ch in info["chs"]:
            ch["loc"][9] = w
        raw = mne.io.RawArray(np.array([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]]) * amp, info, verbose=False)
        raw.info["subject_info"] = {"his_id": f"ID-{w}"}
        metadata = dict(
            channel_names=names,
            brain_mask=[True, True],
            mni_mm=[[1, 0, 0], [0, 1, 0]],
            wavelength_nm=w,
            covered=[True, True],
            summed_mm=[1.0, 1.0],
            inverse_per_mm=np.eye(2),
        )
        return run_atom("dot_absorption_reconstruction", raw, inverse=metadata, alignment_id="same")

    a, b = one(760, 1), one(850, 2)
    assert a["sample_grid"] == b["sample_grid"]
    with pytest.raises(ValueError, match="subject"):
        run_atom(
            "dot_spectral_unmixing",
            a,
            second_image=b,
            wavelengths_nm=[760, 850],
            extinction_per_mm_molar=[[1.0, 2.0], [3.0, 1.0]],
        )


def test_constant_products():
    x = np.tile([1.0, 1.0, -1.0, -1.0, 2.0, 2.0, -2.0, -2.0], 3)
    y = np.tile([1.0, -1.0, 1.0, -1.0, 1.0, -1.0, 1.0, -1.0], 3)
    arr = np.vstack((x, y, 1 / (x * y)))
    for op in ("higher_order_connectivity", "triplet_cofluctuation"):
        with pytest.raises(ValueError, match="triplet product"):
            run_atom(op, arr)
    x = np.tile([1.0, 2.0, -1.0, -2.0], 3)
    with pytest.raises(ValueError, match="edge products"):
        run_atom("edge_centric_connectivity", np.vstack((x, 1 / x, np.arange(len(x)))))


def test_spm_axes_and_single_region(tmp_path):
    root = tmp_path
    p = dict(
        method="spm_precomputed_mmc",
        dcm_model_path=root / "model.mat",
        position_path=root / "pos.mat",
        green_function_path=root / "G.mat",
    )
    dcm = {"Y": {"P": {"wav": 760.0, "rois": [1, 2]}}, "options": {"rs": 0.4}, "xY": {"name": "M1", "xyz": [0, 0, 0]}}
    savemat(p["dcm_model_path"], {"DCM": dcm})
    xyz = np.array([[0, 2], [0, 0], [0, 0]])
    for orientation, gshape in [("normal", (1, 2, 1)), ("normal", (2, 1, 1)), ("transposed", (1, 2, 1))]:
        g = {"xyz": xyz, "s": np.array([2.0, 4.0]).reshape(gshape), "d": np.array([[3.0, 5.0], [3.0, 5.0]])}
        pr = {
            "s": {"label": [1]},
            "d": {"label": [1, 2], "xyzH": xyz if orientation == "normal" else xyz.T},
            "ch_sd": [[1, 1, 1], [2, 1, 2]],
        }
        savemat(p["green_function_path"], {"G": g})
        savemat(p["position_path"], {"R": pr})
        if orientation == "transposed":
            with pytest.raises(ValueError, match="xyzH"):
                spm_optical_sensitivity(p)
        else:
            spm_optical_sensitivity(p)
            pr["ch_sd"] = np.asarray(pr["ch_sd"]).T
            savemat(p["position_path"], {"R": pr})
            with pytest.raises(ValueError, match="ch_sd"):
                spm_optical_sensitivity(p)
    for a in [np.array([[1.0]]), csc_matrix([[1.0]])]:
        savemat(
            root / "post.mat",
            dict(
                posterior=dict(A=a, B=0.0, C=1.0),
                posterior_covariance=np.eye(3),
                free_energy=1,
                spm_version="test",
                spm_revision="test",
                engine_version="test",
            ),
        )
        np.testing.assert_array_equal(read_spm_dcm_result(root / "post.mat", (1, 1))["connection_matrix"], [[1.0]])
        with pytest.raises(ValueError, match="posterior"):
            read_spm_dcm_result(root / "post.mat", (2, 2))


def test_frozen_encoder_matches_official_and_rejects_stale_geometry():
    mne = pytest.importorskip("mne")
    pytest.importorskip("mtrenirs.models")
    from mtrenirs.models import MtReNIRS
    from mtrenirs.models.preprocessing import normalize_run

    p = dict(channel_names=list("abcd"), channel_types=["hbo"] * 4)
    xyz = [[-0.03, 0.08, 0.05], [-0.01, 0.085, 0.055], [0.03, 0.08, 0.05], [0.01, 0.085, 0.055]]
    x = np.random.default_rng(834).normal(size=(4, 200))
    m = run_atom("montage_harmonization", x, positions_m=xyz, **p)
    model = MtReNIRS.from_pretrained(
        "mtrenirs-10s",
        device="cpu",
        ch_types=p["channel_types"],
        ch_pos_1005=m["positions_1005_m"],
        ch_pos_1005_valid=np.ones(4, dtype=bool),
    )
    for spikes in [False, True]:
        if spikes:
            x[1, 23] = 50
        got = run_atom("mtrenirs_embedding", x, sfreq=10, montage=m, **p)["embeddings"]
        ref = model.embed(normalize_run(x), pool="none")[0].cpu().numpy()
        np.testing.assert_allclose(got, ref, atol=1e-6, rtol=1e-6)
    info = mne.create_info(list("abcd"), 10, "hbo")
    for c, v in zip(info["chs"], xyz[::-1]):
        c["loc"][:3] = v
    y = mne.io.RawArray(x, info, verbose="ERROR")
    with pytest.raises(ValueError, match="geometry"):
        run_atom("mtrenirs_embedding", y, montage=m)
    with pytest.raises(ValueError, match="geometry"):
        run_atom("mtrenirs_embedding", x, sfreq=10, montage=m, positions_m=xyz[::-1], **p)
    y.info["chs"][0]["coord_frame"] = 1
    with pytest.raises(ValueError, match="head coordinates"):
        run_atom("montage_harmonization", y)


def test_fc_reorders_each_labelled_matrix_and_normalizes_ids():
    rng = np.random.default_rng(127)
    cohort = [np.corrcoef(rng.normal(size=(5, 60))) for _ in range(3)]
    names = list("ABCDE")
    rows = [dict(node_names=names[::-1], connectivity_matrix=m[::-1, ::-1]) for m in cohort]
    ref = run_atom("normative_connectome", rows[:2], node_names=names, reference_ids=["X ", "Y"])
    ref2 = run_atom("normative_connectome", cohort[:2], node_names=names, reference_ids=["X", "Y"])
    np.testing.assert_allclose(ref["mean_z_off_diagonal"], ref2["mean_z_off_diagonal"])
    args = dict(reference=ref, subject_id="Z", node_names=names)
    op = "functional_connectivity_similarity"
    np.testing.assert_allclose(
        run_atom(op, rows[-1], **args)["similarity"], run_atom(op, cohort[-1], **args)["similarity"]
    )
    with pytest.raises(ValueError, match="exclude"):
        run_atom(op, rows[-1], reference=ref, _run_subject=" X ")
    with pytest.raises(ValueError, match="distinct"):
        run_atom("normative_connectome", rows[:2], node_names=names, reference_ids=["X ", "X"])
    with pytest.raises(ValueError, match="missing"):
        run_atom(op, {**rows[-1], "node_names": list("ABCDE")[:-1] + ["F"]}, **args)


def test_graph_clustering_is_signed_and_normalized():
    pytest.importorskip("networkx")
    matrix = np.array([[1.0, 0.1, -0.2], [0.1, 1.0, -0.6], [-0.2, -0.6, 1.0]])
    for sign in (1.0, -1.0):
        matrix[0, 1] = matrix[1, 0] = 0.1 * sign
        for tid in ("graph_theory", "atom_graph_theory_metrics"):
            template = library.get(tid)
            result = run_atom(template.operation, matrix, threshold=0.0)
            expected = np.cbrt(0.1 * sign * 0.2 * 0.6) / 0.6
            assert result["clustering"][0] == pytest.approx(expected)
            assert result["weight_normalization"] == "max_abs"
            assert run_atom(template.operation, matrix, threshold=0.15)["n_edges"] == 2


@pytest.mark.parametrize("op", ["homological_scaffold", "persistence_summary"])
def test_reject_invalid_h1_and_frames(op):
    row = dict(birth=2.0, death=1.0, edge_ids=[0, 1, 2])
    model = dict(nodes=list("abcd"), frame_indices=[0], h1=[[row]])
    with pytest.raises(ValueError, match="boundary"):
        run_atom(op, model, thresholds=[1.5])
    row["edge_ids"] = [0, 1, 3]
    run_atom(op, model, thresholds=[1.5])
    with pytest.raises(ValueError, match="frames"):
        run_atom(op, {**model, "frame_indices": [0, 1]}, thresholds=[1.5])


def test_disallow_ignored_parameters():
    with pytest.raises(ValueError, match="parent_graph"):
        run_atom(
            "causal_morph",
            np.random.default_rng(2).laplace(size=(48, 3)),
            independent_samples=True,
            random_state=7,
            node_names=list("abc"),
            causal_order=[2, 1, 0],
        )
    with pytest.raises(ValueError, match="spatial_priors"):
        run_atom("dcm_fnirs", method="spm_deterministic")
    for op in ["dcm_fnirs", "sensitivity_analysis"]:
        with pytest.raises(ValueError, match="only once"):
            run_atom(op, spatial_priors='{"M1":[0,0,0]}', _inputs={"spatial_priors": {}})


def test_positive_bounds_and_blank_fields():
    from fnirs_flow.flow.research_parameters import POSITIVE, parameter_specs, typed_parameters

    assert typed_parameters(dict(lambda2_scalp=None, lambda2_brain=0)) == {"lambda2_brain": 0}
    for field in POSITIVE:
        assert parameter_specs([field])[field]["exclusiveMinimum"] == 0
        with pytest.raises(ValueError, match="positive"):
            typed_parameters({field: 0})
    for value in (1.5, 2**32, True):
        with pytest.raises(ValueError):
            typed_parameters({"random_state": value})


def test_primary_observations_and_conditionally_required_scalp():
    from fnirs_flow.flow.research_parameters import CONFIGURABLE_OBSERVATIONS

    for op in CONFIGURABLE_OBSERVATIONS:
        node = new("atom_" + op, "from_config", observations="[1,2]")
        assert not next(port for port in node.ports if port.name == "input_data").required
        graph = FlowGraph(flow_id="inputs", flow_atoms=[node])
        errors, warnings, risks = validate_graph(graph)
        assert not errors and not warnings
        assert not any(r.code == "ATOM_REQUIRED_INPUT_UNCONNECTED" for r in risks)
        graph.flow_atoms[0].config["observations"] = None
        assert any("observations" in e for e in validate_graph(graph)[0])
    reach = new("atom_cortical_reachability", "cov", observations={"brain_mask": [True, False]})
    inv = new("atom_dot_spatial_inverse", "inv", lambda1=0.01, lambda2_brain=0.02)
    edge = FlowEdge(id="e", source="cov", source_handle="output_data", target="inv", target_handle="input_data")
    graph = FlowGraph(flow_id="inputs", flow_atoms=[reach, inv], edges=[edge])
    assert any("lambda2_scalp" in e for e in validate_graph(graph)[0])
    graph.flow_atoms[1].config["lambda2_scalp"] = 0
    assert not validate_graph(graph)[0]
    graph.flow_atoms[1] = new("atom_cortical_reachability", "inv", observations=[1])
    assert any("observations" in e for e in validate_graph(graph)[0])


def test_large_project_array_roundtrip(tmp_path):
    from fnirs_flow.application.models import FlowUpdate

    path = tmp_path / "sensitivity.npy"
    np.save(path, np.full((32, 10000), 0.01))
    assert path.stat().st_size > 1_000_000
    ref = dict(array_file=path.name, sha256=sha256(path.read_bytes()).hexdigest())
    obs = dict(
        sensitivity_mm=ref,
        wavelength_nm=760,
        channel_names=list(map(str, range(32))),
        brain_mask=[True] * 10000,
        mni_mm=[[i, 1, 2] for i in range(10000)],
    )
    atom = new("atom_cortical_reachability", "cov", observations=obs, minimum_sensitivity_mm=0)
    flow = FlowGraph(flow_id="large", flow_atoms=[atom])
    saved = FlowUpdate(flow=flow.model_dump(mode="json", by_alias=True, exclude_none=True))
    reopened = FlowUpdate.model_validate_json(saved.model_dump_json())
    dag = compile_flow(reopened.flow, tmp_path).execution_dag.model_dump()
    args = FlowGraph.model_validate(reopened.flow).flow_atoms[0].config
    assert dag and run_atom("cortical_reachability", _project_dir=tmp_path, **args)["covered"].all()
    for name in ("../" + path.name, str(path), "absent.npy"):
        with pytest.raises(ValueError, match="project"):
            run_atom("cortical_reachability", observations={**ref, "array_file": name}, _project_dir=tmp_path)
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        run_atom("cortical_reachability", _project_dir=tmp_path, **args)


def test_report_whitelists_settings_and_digests():
    from fnirs_flow.execution.analysis_methods import _step
    from fnirs_flow.reporting.analysis_methods import _describe

    tuning = dict(lambda1=0.27, lambda2_brain=0.03, lambda2_scalp=0.4)
    params = dict(
        **tuning,
        observations={"array_file": "private.npy", "sha256": "ab" * 32},
        subject_id="private",
        reference_ids=["private1", "private2"],
        alignment_id="private",
    )
    step = _step(dict(atom_id="inv", operation="dot_spatial_inverse", parameters=params, origin="evidence_derived"))
    assert "regularized" in _describe(step)[0]
    assert tuning.items() <= step.settings.items()
    assert step.settings["observations_sha256"] == "ab" * 32 and step.settings["reference_ids_count"] == 2
    assert "private" not in str(step.settings)


@pytest.mark.parametrize("connection", [1.0, csc_matrix([[1.0]])])
def test_single_region_prepared_input(connection):
    from fnirs_flow.execution.spm_dcm import _prepared_model

    settings = dict(
        IS="spm_int",
        f="spm_fx_fnirs",
        g="spm_gx_state_fnirs",
        ns=12,
        pE=dict(A=connection, B=0.0, C=1.0),
        pC=np.eye(3),
        hE=0.0,
        hC=1.0,
    )
    series = np.arange(12.0)
    model = dict(M=settings, Y=dict(y=series, X0=np.ones(12), Q=1.0), U=dict(u=series))
    assert _prepared_model(model) == (1, 1)
    settings["pE"]["A"] = np.array([1.0, 2.0])
    with pytest.raises(ValueError, match="dimensions"):
        _prepared_model(model)


def test_project_file_numeric_payload_and_boundaries(tmp_path):
    from fnirs_flow.execution.research_files import load_research_parameters

    def load(path):
        descriptor = {"array_file": path.name, "sha256": sha256(path.read_bytes()).hexdigest()}
        return load_research_parameters(dict(_project_dir=tmp_path, observations=descriptor))["observations"]

    path = tmp_path / "data.npy"
    values = np.asfortranarray(np.arange(12.0).reshape(3, 4))
    np.save(path, values)
    np.testing.assert_array_equal(load(path), values)
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ValueError, match="payload"):
        load(path)
    np.save(path, np.array([{"name": "bad"}], dtype=object))
    with pytest.raises(ValueError, match="payload"):
        load(path)
    np.save(path, np.array([np.nan]))
    with pytest.raises(ValueError, match="finite"):
        load(path)
    doc = tmp_path / "model.json"
    doc.write_text('{"nodes":["left","right"]}')
    assert load(doc) == {"nodes": ["left", "right"]}
    sub = tmp_path / "other"
    sub.mkdir()
    (sub / "linked.json").symlink_to(doc)
    with pytest.raises(ValueError, match="project"):
        load_research_parameters(dict(_project_dir=sub, observations=dict(array_file="linked.json", sha256="1" * 64)))


def test_raw_arrays_require_an_explicit_common_sample_identity():
    inverse = dict(
        channel_names=["a", "b"],
        brain_mask=[True, True],
        mni_mm=[[1, 0, 0], [0, 1, 0]],
        wavelength_nm=760,
        covered=[True, True],
        summed_mm=[1.0, 1.0],
        inverse_per_mm=np.eye(2),
    )
    x = np.arange(16.0).reshape(2, 8)

    def image(w, **params):
        return run_atom(
            "dot_absorption_reconstruction",
            x,
            inverse={**inverse, "wavelength_nm": w},
            channel_names=inverse["channel_names"],
            **params,
        )

    with pytest.raises(ValueError, match="alignment_id"):
        image(760)
    first = image(760, alignment_id="sample-set-1")
    second = image(850, alignment_id="sample-set-2")
    for other in (second, {**second, "alignment_sha256": None}):
        with pytest.raises(ValueError, match="alignment"):
            run_atom(
                "dot_spectral_unmixing",
                first,
                second_image=other,
                wavelengths_nm=[760, 850],
                extinction_per_mm_molar=[[1.0, 2.0], [3.0, 1.0]],
            )
