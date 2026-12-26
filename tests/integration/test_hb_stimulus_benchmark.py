"""Compare the compiled timing graph with the local, marker-blind benchmark."""

import json

import pytest


@pytest.mark.real_data
def test_optional_compiled_tapping_matches_benchmark(tmp_path):
    import os
    from pathlib import Path

    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.models import ExecutionRequest
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowEdge, FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    if not os.getenv("FNIRS_RESEARCH_TAPPING_DIR"):
        pytest.skip("Set FNIRS_RESEARCH_TAPPING_DIR to the BIDS-NIRS-Tapping root.")
    pytest.importorskip("mne")

    path = Path(os.environ["FNIRS_RESEARCH_TAPPING_DIR"]) / "sub-01/nirs/sub-01_task-tapping_nirs.snirf"
    library = create_method_atom_library()
    specs = [
        ("raw", "snirf_reader", {"preload": True}),
        ("od", "optical_density", {}),
        ("filter", "bandpass_filter", {"l_freq": 0.01, "h_freq": 0.2}),
        ("hb", "beer_lambert_law", {"ppf": 6.0}),
        ("timing", "hb_stimulus_inference", {"durations": [5.0], "score_mode": "cbsi", "short_regression": "nearest"}),
    ]
    atoms = [library.create_atom(t, atom_id=i, config_override={"readiness_status": "ready", **p}) for i, t, p in specs]
    links = [
        ("raw_data", "raw_data"),
        ("od_data", "input_data"),
        ("filtered_data", "od_data"),
        ("haemoglobin", "haemoglobin"),
    ]
    edges = [
        FlowEdge(id=f"e{n}", source=atoms[n].id, target=atoms[n + 1].id, source_handle=a, target_handle=b)
        for n, (a, b) in enumerate(links)
    ]
    graph = FlowGraph(flow_id="hb_tapping", name="Tapping", flow_atoms=atoms, edges=edges)
    compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)
    (tmp_path / "data_manifest.json").write_text(
        json.dumps({"subject_session_runs": [{"subject": "01", "task": "tapping", "path": str(path.resolve())}]})
    )
    out = tmp_path / "run"
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path), outdir=str(out)))
    assert result.successful_runs == 1, result.run_results[0].failed_error
    artifact = json.loads(next(out.rglob("*hb_stimulus_candidates.json")).read_text())
    blind = _marker_blind_onsets(path)
    assert blind and blind == [r["onset_s"] for r in artifact["candidates"]]
    assert len(artifact["short_references"]) == 20
    methods = (out / "derivatives/reports/methods.txt").read_text()
    assert "Pinti et al." in methods and "Cui et al." in methods and "Gagnon et al." in methods


def _marker_blind_onsets(path):
    """Detect timing without allowing the task markers into preprocessing."""
    import mne
    from mne.preprocessing.nirs import beer_lambert_law, optical_density

    from fnirs_flow.adapters.hb_stimulus import infer_recording

    raw = mne.io.read_raw_snirf(path, preload=True, verbose="ERROR")
    raw.annotations.delete(
        [i for i, label in enumerate(raw.annotations.description) if not label.lower().startswith("bad")]
    )
    od = optical_density(raw)
    od.filter(0.01, 0.2, verbose="ERROR")
    hb = beer_lambert_law(od, ppf=6.0)
    result = infer_recording(
        hb,
        support_mode="auto",
        score_mode="cbsi",
        durations=(5,),
        min_projection_sd=1.5,
        short_regression="nearest",
        max_short_distance_mm=25,
        neighborhood_size=5,
        min_score=0.5,
        min_fraction=0.5,
        min_separation_s=10,
        baseline_s=8,
        hrf_model="glover",
        polarity="positive",
    )
    return [row["onset_s"] for row in result["candidates"]]
