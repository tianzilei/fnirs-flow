"""Reference and rejection cases for previously incomplete Atom routes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest

from fnirs_flow.adapters.nirs_spm_tools import (
    inspect_nirs_spm_headers,
    inventory_fnirs_filenames,
    split_probe_layout_csv,
)
from fnirs_flow.adapters.processed_hb_mne_bridge import regularize_processed_hb_time
from fnirs_flow.adapters.vendor_processed_hb import parse_vendor_processed_hb
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.data.group_analysis import build_group_design_matrix
from fnirs_flow.execution.processed_hb_outputs import write_processed_hb_derivatives
from fnirs_flow.execution.result_outputs import ROIResult, compute_group_statistics
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.data_paths import DATA_ROOT
from tests.test_vendor_processed_hb import _write

_TRACKING = {
    "max_duplicate_fraction": 0.0, "max_jitter_abs_s": .1, "max_jitter_relative": .2,
    "max_interpolation_deviation_s": .1, "target_sfreq_hz": 1.,
}


@pytest.mark.parametrize("sampling", [None, 10.0])
def test_regularization_preserves_exact_decimal_grid_endpoints(tmp_path, sampling):
    path = tmp_path / "sample_RE.TXT"
    time = np.arange(601) / 10
    _write(path, timestamps=time, points=len(time))
    recording, _ = parse_vendor_processed_hb(path)
    result = regularize_processed_hb_time(
        recording, max_duplicate_fraction=0, max_jitter_abs_s=0, max_jitter_relative=0,
        max_interpolation_deviation_s=0, target_sfreq_hz=sampling,
    )
    np.testing.assert_array_equal(result.timestamps_s, time)
    np.testing.assert_array_equal(result.hbo, recording.hbo)
    assert result.max_time_deviation_s == 0


def test_regularization_validates_signals_on_an_already_regular_grid(tmp_path):
    path = tmp_path / "sample_RE.TXT"
    _write(path)
    recording, _ = parse_vendor_processed_hb(path)
    with pytest.raises(ValueError, match="SIGNAL_SHAPE_INVALID"):
        empty = replace(recording, hbo=recording.hbo[:0], hbr=recording.hbr[:0], channels=())
        regularize_processed_hb_time(empty, **_TRACKING)
    with pytest.raises(ValueError, match="SIGNAL_NONFINITE"):
        regularize_processed_hb_time(replace(recording, hbr=recording.hbr * np.nan), **_TRACKING)


def test_regularization_rejects_all_duplicate_times_before_division(tmp_path):
    path = tmp_path / "sample_RE.TXT"
    _write(path)
    recording, _ = parse_vendor_processed_hb(path)
    with pytest.raises(ValueError, match="DUPLICATE_TIMESTAMP_FRACTION"):
        regularize_processed_hb_time(replace(recording, native_timestamps_s=np.ones(4)), **_TRACKING)


@pytest.mark.parametrize("operation", ["regularize_processed_hb_time"])
def test_dedicated_runtime_reference(operation, tmp_path):
    path = tmp_path / "signal_RE.TXT"
    _write(path, timestamps=[0., 1.04, 2., 3.])
    recording, _ = parse_vendor_processed_hb(path)
    regularized = regularize_processed_hb_time(recording, **_TRACKING)
    np.testing.assert_array_equal(regularized.timestamps_s, np.arange(4))
    np.testing.assert_allclose(regularized.hbo[0], [1., 1. + 1. / 1.04, 3., 4.])
    np.testing.assert_allclose(regularized.hbr[0] - regularized.hbo[0], 1.)
    np.testing.assert_array_equal(recording.native_timestamps_s, [0., 1.04, 2., 3.])


@pytest.mark.parametrize("operation", ["regularize_processed_hb_time", "write_processed_hb_derivatives", "omm_reader"])
def test_dedicated_runtime_rejects(operation, tmp_path):
    if operation == "omm_reader":
        from fnirs_flow.acquisition.signals import read_omm

        with pytest.raises((FileNotFoundError, ValueError)):
            read_omm(tmp_path / "missing.OMM")
    elif operation == "write_processed_hb_derivatives":
        target = tmp_path / "derivatives"
        with pytest.raises(ValueError, match="compliant"):
            write_processed_hb_derivatives(target, analysis_manifest={"sfreq": float("nan")})
        assert not target.exists()
    else:
        path = tmp_path / "signal_RE.TXT"
        _write(path)
        recording, _ = parse_vendor_processed_hb(path)
        invalid = replace(recording, native_timestamps_s=np.array([0., 1., 1., 3.]))
        with pytest.raises(ValueError, match="DUPLICATE_TIMESTAMP_FRACTION"):
            regularize_processed_hb_time(invalid, **_TRACKING)


_METADATA = (
    "participant_table_input",
    "participant_metadata_validate",
    "participant_label_projection",
    "participant_site_projection",
    "observation_pairing_projection",
)
_TOOLS = ("fnirs_filename_inventory", "nirs_spm_header_inspection", "probe_layout_split")


def _group_atom(template_id, tmp_path, *, invalid=False):
    lib = create_method_atom_library()
    current = {"readiness_status": "ready"}
    source = tmp_path / "input"
    source.mkdir()
    atoms, edges = [], []
    if template_id in _METADATA:
        table = source / "participants.tsv"
        pairing = template_id == "observation_pairing_projection" and not invalid
        table.write_text(
            ("participant_id\tgroup\tsite\tinclude\tsession\ttimepoint\tpair_id\n"
             "sub-01\tcontrol\tA\t1\tpre\tpre\tP1\n"
             "sub-01\tcontrol\tA\t1\tpost\tpost\tP1\n") if pairing else
            ("participant_id\tgroup\tsite\tinclude\n"
             "sub-01\tcontrol\tA\t1\nsub-02\tpatient\tB\t1\nsub-03\tpatient\tB\t0\n")
        )
        if invalid and template_id == "participant_metadata_validate":
            table.write_text("participant_id\tgroup\tsite\nsub-01\tcontrol\tA\nsub-01\tcase\tB\n")
        source_config = {
            **current, "path": str(table), "table_kind": "observation" if pairing else "participant",
        }
        if template_id == "participant_table_input":
            current.update(source_config)
        else:
            table_atom = lib.create_atom("participant_table_input", atom_id="source", config_override=source_config)
            atoms.append(table_atom)
            port = next(port for port in table_atom.ports if port.direction == "out")
            target_name = (
                "observation_table" if template_id == "observation_pairing_projection" else "participant_table"
            )
            if target_name == "observation_table":
                port.port_schema = "ObservationTable"
            edges.append(FlowEdge(id="table", source="source", source_handle=port.name,
                                  target="target", target_handle=target_name))
        if invalid and template_id == "participant_label_projection":
            current["label_column"] = "absent"
        if invalid and template_id == "participant_site_projection":
            current["site_column"] = "absent"
    elif template_id == "fnirs_filename_inventory":
        (source / "20260815001ABCDN.snirf").write_bytes(b"name only")
        current["path"] = str(source)
    elif template_id == "nirs_spm_header_inspection":
        file = source / "sample.TXT"
        file.write_text("[Data Line] 4\n[Text Info.]\n(1,1),(2,2)\nTime(sec) Task Mark Count CH1 CH2 CH3 CH4 CH5 CH6\n")
        current["path"] = str(file)
    elif template_id == "probe_layout_split":
        file = source / "layout.csv"
        file.write_text("layout,x,y,z\nT1,1,2,3\nR1,4,5,6\nCH1,7,8,9\n")
        current["path"] = str(file)
    atoms.append(lib.create_atom(template_id, atom_id="target", config_override=current))
    graph = FlowGraph(flow_id="agi-core", flow_atoms=atoms, edges=edges)
    project = tmp_path / "project"
    compiled = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), project)
    dag = compiled.execution_dag
    assert dag.atom_map()["target"].template_id == template_id
    results = ExecutionService().group_executor.execute_atoms(dag.model_dump(), project)
    return next(item for item in results if item.atom_id == "target"), project, dag.atom_map()["target"]


@pytest.mark.parametrize("template_id", _METADATA + _TOOLS)
def test_delegated_template_execution(template_id, tmp_path):
    result, project, node = _group_atom(template_id, tmp_path)
    assert result.status == "completed", result.error
    assert result.artifacts
    for artifact in result.artifacts:
        assert artifact["atom_id"] == node.atom_id
        path = project / artifact["relative_path"]
        assert path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == artifact["checksum"]
        if artifact["type"] == "ScientificResult":
            payload = json.loads(path.read_bytes())
            assert payload["template_definition_sha256"] == node.template_definition_sha256


@pytest.mark.parametrize("operation", _METADATA[1:])
def test_delegated_runtime_reference(operation, tmp_path):
    result, _, _ = _group_atom(operation, tmp_path)
    assert result.status == "completed", result.error
    output = result.output_handles
    if operation == "participant_metadata_validate":
        assert output["validation_report"]["is_valid"]
        assert output["validation_report"]["join_preview"]["duplicate_ids"] == []
    elif operation == "participant_label_projection":
        assert [row["label"] for row in output["labels"]] == ["control", "patient"]
    elif operation == "participant_site_projection":
        assert [row["site"] for row in output["rows"]] == ["A", "B"]
    else:
        rows = output["pairing_structure"]["rows"]
        assert {item["timepoint"] for item in rows} == {"pre", "post"}
        assert {item["pair_id"] for item in rows} == {"P1"}


@pytest.mark.parametrize("operation", [*_METADATA[1:], *_TOOLS, "group_design_matrix", "group_summary"])
def test_delegated_runtime_rejects(operation, tmp_path):
    if operation in _METADATA:
        result, _, _ = _group_atom(operation, tmp_path, invalid=True)
        assert result.status == "failed", result.output_handles
        assert result.error_code == "GROUP_EXECUTION_VALIDATION_ERROR"
    elif operation == "group_design_matrix":
        with pytest.raises(ValueError, match="group"):
            build_group_design_matrix([{"participant_id": "sub-01", "group": "control", "beta": 1.0}],
                                      design_type="two_sample_t")
    elif operation == "group_summary":
        with pytest.raises(ValueError, match="finite"):
            compute_group_statistics([ROIResult(subject="sub-01", roi="motor", beta=float("nan"))])
    else:
        implementations = {
            "fnirs_filename_inventory": inventory_fnirs_filenames,
            "nirs_spm_header_inspection": inspect_nirs_spm_headers,
            "probe_layout_split": split_probe_layout_csv,
        }
        with pytest.raises(ValueError, match="SOURCE_INVALID"):
            implementations[operation](tmp_path / "absent", tmp_path / "derivatives")


_GENERIC_BACKEND = (
    "bids_import", "ica_denoising", "signal_separation", "spline_motion_correction",
    "methods_report_generation", "methods_report", "reporting_checklist", "risk_register",
)


def _typed_generic(registry, operation, value=None, **config):
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.execution.operations import OperationContext

    return registry.execute(operation, OperationContext(MneNirsAdapter(), value, config))


@pytest.mark.parametrize("operation", _GENERIC_BACKEND)
def test_generic_runtime_reference(operation, tmp_path):
    from fnirs_flow.execution.operations import create_default_registry

    registry = create_default_registry()
    assert_generic_reference(lambda op, value=None, **config: _typed_generic(registry, op, value, **config),
                             operation, tmp_path)


def assert_generic_reference(execute, operation, tmp_path):

    if operation == "bids_import":
        mne = pytest.importorskip("mne")
        root = DATA_ROOT / "Sample/BIDS-NIRS-Tapping-master"
        relative = "sub-01/nirs/sub-01_task-tapping_nirs.snirf"
        if not (root / relative).exists():
            pytest.skip("Public BIDS-NIRS tapping fixture unavailable.")
        result = execute(operation, bids_dir=str(root), filepath=relative)
        reference = mne.io.read_raw_snirf(root / relative, preload=True, verbose="ERROR")
        assert result["metadata"]["relative_path"] == relative
        np.testing.assert_array_equal(result["raw_data"].get_data(), reference.get_data())
    elif operation == "ica_denoising":
        from sklearn.decomposition import FastICA

        seed = np.random.default_rng(109)
        sources = np.vstack((seed.laplace(size=2000), seed.uniform(-1., 1., size=2000)))
        observations = np.array([[2., 1.], [1., 3.]]) @ sources + np.array([[4.], [5.]])
        model = FastICA(n_components=2, random_state=0, whiten="unit-variance")
        scores = model.fit_transform(observations.T)
        correlation = np.abs(np.corrcoef(np.vstack((scores.T, sources)))[:2, 2:])
        assert np.all(correlation.max(axis=0) > .96)
        assert set(correlation.argmax(axis=0).tolist()) == {0, 1}
        actual = execute(operation, observations, n_components=2, exclude_components=[0])
        reference = model.mixing_[:, 1:] @ scores[:, 1:].T + observations.mean(axis=1, keepdims=True)
        np.testing.assert_allclose(actual, reference)
    elif operation == "signal_separation":
        seed = np.random.default_rng(277)
        functional, systemic = seed.standard_normal((2, 3000))
        kf, ks = -.6, .45
        hbo, hbr = functional + systemic + 2., kf * functional + ks * systemic + 3.
        actual = execute(operation, {"hbo": hbo[None, :], "hbr": hbr[None, :]}, kf=kf, ks=ks)
        assert actual["ks"] == [ks] and actual["ks_estimator"] == "explicit"
        np.testing.assert_allclose(actual["functional"]["hbo"][0], functional - functional[0], atol=1e-12)
        np.testing.assert_allclose(actual["systemic"]["hbo"][0], systemic - systemic[0], atol=1e-12)
        np.testing.assert_allclose(actual["functional"]["hbr"][0], kf * (functional - functional[0]), atol=1e-12)
        np.testing.assert_allclose(actual["systemic"]["hbr"][0], ks * (systemic - systemic[0]), atol=1e-12)
        estimated = execute(operation, {"hbo": hbo[None, :], "hbr": hbr[None, :]}, kf=kf, step=.05)
        assert estimated["ks"][0] == pytest.approx(ks, abs=.1)
        assert estimated["ks_estimator"] == "histogram_mutual_information"
    elif operation == "spline_motion_correction":
        x = np.arange(24.0)
        data = x[None, :].copy()
        mask = np.zeros(24, dtype=bool)
        mask[8:12] = True
        data[:, mask] = 50.0
        np.testing.assert_allclose(execute(operation, data, artifact_mask=mask), x[None, :])
    elif operation.startswith("methods_report"):
        result = execute(operation, outdir=str(tmp_path), plan={
            "flow_id": "verifiable-methods", "acquisition": {"sampling_rate": 16, "wavelengths": [760, 850]},
        }, qc_summary={"sci_threshold": .8})
        text = result.read_text()
        assert "16 Hz" in text and "760, 850" in text and "0.8" in text and "verifiable-methods" in text
    elif operation == "reporting_checklist":
        result = execute(operation, outdir=str(tmp_path), qc_report={"sci_mean": .9})
        checklist = json.loads(result.read_bytes())
        assert {"qc_summary", "analysis_model"}.issubset(checklist["required_sections"])
        assert checklist["qc_summary"]["sci_mean"] == .9
    else:
        result = execute(operation, outdir=str(tmp_path), validation_results={"risks": [{
            "risk_id": "fixture-01", "code": "TEST", "severity": "high", "domain": "qc",
            "affected_object": "atom:sample", "message": "Fixture signal clipped",
        }]})
        report = json.loads(result.read_bytes())
        assert report["risk_count"] == 1 and report["atom_risks"][0]["risk_id"] == "fixture-01"


@pytest.mark.parametrize("operation", _GENERIC_BACKEND)
def test_generic_runtime_rejects(operation, tmp_path):
    from fnirs_flow.execution.operations import create_default_registry

    registry = create_default_registry()
    args = {"outdir": str(tmp_path)}
    signal = None
    if operation == "ica_denoising":
        signal = [[1., 1., 1.], [2., 2., 2.]]
        args["n_components"] = 2
    elif operation == "signal_separation":
        signal = {"hbo": [[1., 2., 3., 4.]], "hbr": [[2., 4., 6., 8.]]}
    elif operation == "spline_motion_correction":
        signal = [[1., 2., 3., 4.]]
        args["artifact_mask"] = [True, False, False, False]
    else:
        args["bids_dir"] = str(tmp_path / "outside")
    with pytest.raises(ValueError):
        _typed_generic(registry, operation, signal, **args)


@pytest.mark.parametrize("template_id", ["dataset_discovery", "package_export"])
def test_project_template_execution(template_id, tmp_path):
    import zipfile

    from fnirs_flow.data.discovery import discover_dataset
    from fnirs_flow.exporters.package_exporter import export_package
    from fnirs_flow.exporters.package_verifier import verify_package

    configuration = {"readiness_status": "ready"}
    if template_id == "dataset_discovery":
        configuration["dataset_id"] = "agi-bids"
    atom = create_method_atom_library().create_atom(template_id, atom_id="project-task", config_override=configuration)
    flow = FlowGraph(flow_id="agi-project", flow_atoms=[atom])
    project = tmp_path / "project"
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), project)
    node = compiled.execution_dag.atom_map()[atom.id]
    assert node.template_id == template_id and len(node.template_definition_sha256) == 64
    if template_id == "dataset_discovery":
        root = tmp_path / "dataset"
        nirs = root / "sub-01" / "nirs"
        nirs.mkdir(parents=True)
        (nirs / "sub-01_task-tapping_nirs.snirf").write_bytes(b"")
        manifest = discover_dataset(node.parameters["dataset_id"], project, local_root=root)
        assert manifest.subject_session_runs[0].relative_path == "sub-01/nirs/sub-01_task-tapping_nirs.snirf"
        serialized = json.loads((project / "compiled" / "data_manifest.json").read_bytes())
        assert serialized["dataset_id"] == node.parameters["dataset_id"]
        assert serialized["subject_session_runs"][0]["relative_path"] == manifest.subject_session_runs[0].relative_path
        proof, = json.loads((project / "compiled" / "discovery_atom_artifacts.json").read_bytes())
        assert proof["template_definition_sha256"] == node.template_definition_sha256
        for name, checksum in proof["artifacts"].items():
            assert hashlib.sha256((project / "compiled" / name).read_bytes()).hexdigest() == checksum
    else:
        package = export_package(project, tmp_path / "out.zip", exclude_raw_data=node.parameters["exclude_raw_data"])
        assert verify_package(package).valid
        with zipfile.ZipFile(package) as archive:
            content = json.loads(archive.read("plan.json"))
            assert "project-task" in json.dumps(content)
            assert node.template_definition_sha256 in json.dumps(content)


@pytest.mark.parametrize("template_id", ["group_summary", "group_design_matrix", "atom_group_level_glm"])
def test_group_model_template_execution(template_id, tmp_path):
    import csv

    from fnirs_flow.data.participant_tables import read_participant_table, write_participant_table_artifacts
    from fnirs_flow.execution.artifact_writer import collect_group_result_artifacts
    from fnirs_flow.execution.group_executor import extract_group_config, finalize_group_model_atoms
    from fnirs_flow.execution.models import RunExecutionResult

    table_path = tmp_path / "participants.tsv"
    table_path.write_text(
        "participant_id\tgroup\n" +
        "".join(f"sub-{i:02d}\t{'a' if i <= 3 else 'b'}\n" for i in range(1, 7))
    )
    library = create_method_atom_library()
    target = library.create_atom(template_id, atom_id="target", config_override={
        "readiness_status": "ready",
        "design_type": "two_sample_t",
    })
    flow = FlowGraph(flow_id="group-model", flow_atoms=[target])
    project = tmp_path / "project"
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), project)
    dag = compiled.execution_dag.model_dump()
    node = compiled.execution_dag.atom_map()[target.id]
    assert node.template_id == template_id and len(node.template_definition_sha256) == 64
    # Participant metadata and run results are inputs supplied by earlier execution stages.
    write_participant_table_artifacts(read_participant_table(table_path), project / "compiled")
    service = ExecutionService()
    receipts = service.group_executor.execute_atoms(dag, project)
    runs = [
        RunExecutionResult(run_id=f"sub-{i:02d}_task-test", status="completed",
                           roi_results=[{"roi_name": "motor", "effect_beta_mean": beta}])
        for i, beta in enumerate([1.0, 1.1, .9, 3.0, 3.1, 2.9], start=1)
    ]
    service.group_executor.generate_summary(runs, project, group_config=extract_group_config(compiled.plan, dag))
    finalize_group_model_atoms(receipts, project)
    receipt = next(item for item in receipts if item.atom_id == "target")
    assert receipt.status == "completed", receipt.error
    artifacts = [art for art in collect_group_result_artifacts(project) if art["step_id"] == node.operation]
    assert artifacts
    for artifact in artifacts:
        assert hashlib.sha256((project / artifact["relative_path"]).read_bytes()).hexdigest() == artifact["checksum"]
    directory = project / "derivatives" / "group"
    if template_id == "atom_group_level_glm":
        with (directory / "group_glm_results.csv").open(newline="") as stream:
            estimates = {row["term"]: float(row["estimate"]) for row in csv.DictReader(stream)}
        assert estimates == pytest.approx({"group[a]": 1, "group[b]": 3})
    elif template_id == "group_design_matrix":
        assert json.loads((directory / "group_design_spec.json").read_bytes())["rank"] == 2
    else:
        assert json.loads((directory / "group_summary.json").read_bytes())["summaries"][0]["mean_beta"] == 2


@pytest.mark.parametrize("template_id", ["brainstorm_digitize_import", "omm_reader"])
def test_dedicated_template_execution(template_id, tmp_path):

    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult

    if template_id == "brainstorm_digitize_import":
        source = tmp_path / "head.pos"
        source.write_text("3\n1 T1 0 0 0\n2 R1 3 0 0\n3 R2 0 3 0\n")
    else:
        directory = DATA_ROOT / "References/atom_design_sources/2026-10-19/downloads"
        sources = sorted(
            file for file in directory.rglob("*")
            if file.suffix.lower() == ".omm" and not file.name.startswith("._")
        )
        if not sources:
            pytest.skip("No public Shimadzu OMM recording on this host.")
        source = sources[0]
    template = create_method_atom_library().create_atom(
        template_id, atom_id="target", config_override={"path": str(source), "readiness_status": "ready"},
    )
    flow = FlowGraph(flow_id="verify-acquisition", flow_atoms=[template])
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path / "project")
    node = compiled.execution_dag.atom_map()["target"]
    assert node.template_id == template_id and len(node.template_definition_sha256) == 64
    run = RunExecutionResult(run_id="fixture", status="running")
    output = tmp_path / "outputs"
    ExecutionService()._execute_dag(
        RunContext(run_id=run.run_id, data_path=str(source)), compiled.execution_dag.model_dump(), output, run
    )
    atom, = run.atom_results
    assert atom.status == "completed", atom.error
    assert atom.provenance["backend_id"] == "core"
    assert atom.artifacts
    for artifact in atom.artifacts:
        content = (output / artifact["relative_path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == artifact["checksum"]


def _write_nirx_fixture(folder):
    from scipy.io import savemat

    folder.mkdir()
    (folder / "measurement.hdr").write_text(
        '[GeneralInfo]\nNIRStar="15.2"\nDevice="NIRScout"\n'
        'Date="Tue, Jan 01, 2019"\nTime="12:30:00.000"\n'
        '[ImagingParameters]\nWavelengths=760,850\nSamplingRate=8.0\n'
        '[DataStructure]\nS-D-Key=1-1:1\n'
    )
    (folder / "measurement.inf").write_text("[Subject Demographics]\nname=Fixture\ngender=\nage=\n")
    for name in ("measurement.set", "measurement.tpl", "measurement_config.txt", "measurement.dat"):
        (folder / name).write_bytes(b"")
    channels = 2. * np.arange(16)[None, :] + np.array([[2.], [1.]])
    for index, data in enumerate(channels, start=1):
        np.savetxt(folder / f"measurement.wl{index}", data[:, None])
    (folder / "measurement.evt").write_text("2 1\n")
    savemat(folder / "probeInfo.mat", {
        "probeInfo": {"probes": {
            "index_c": np.array([[1, 1]]), "coords_s3": np.array([[1., 2., 6.]]),
            "coords_d3": np.array([[2., 2., 6.]]), "coords_c3": np.array([[1.5, 2., 6.]]),
        }},
    })
    return channels


@pytest.mark.parametrize("operation", ["hitachi_reader", "nirx_reader"])
def test_vendor_backend_reference(operation, tmp_path):
    from fnirs_flow.execution.operations import create_default_registry

    registry = create_default_registry()
    assert_vendor_reference(lambda op, **config: _typed_generic(registry, op, **config), operation, tmp_path)


def assert_vendor_reference(execute, operation, tmp_path):
    import csv

    if operation == "nirx_reader":
        folder = tmp_path / "nirx"
        known = _write_nirx_fixture(folder)
        raw = execute(operation, filepath=str(folder))
        assert raw.info["sfreq"] == 8 and raw.n_times == 16
        assert [raw.info["chs"][i]["loc"][9] for i in range(2)] == [760, 850]
        assert raw.get_channel_types() == ["fnirs_cw_amplitude", "fnirs_cw_amplitude"]
        np.testing.assert_array_equal(raw.get_data(), known)
        np.testing.assert_allclose(raw.annotations.onset, [.25])
    else:
        path = DATA_ROOT / (
            "References/NIRS_SPM_v4_r1/NIRS_SPM_v4_r1/Sample_data/NIRS_data_file/Hitachi_ETG4000_SampleData.csv"
        )
        if not path.is_file():
            pytest.skip("Public NIRS-SPM Hitachi fixture unavailable.")
        with path.open(encoding="latin-1", newline="") as source:
            rows = csv.reader(source)
            header = next(row for row in rows if row and row[0].startswith("Sampling Period"))
            next(row for row in rows if row and row[0] == "Probe1")
            samples = np.array([[float(value) for value in next(rows)[1:3]] for _ in range(4)])
        raw = execute(operation, filepath=str(path))
        assert raw.info["sfreq"] == 1 / float(header[1])
        assert raw.ch_names[:2] == ["S1_D1 695", "S1_D1 830"]
        assert raw.get_channel_types()[:2] == ["fnirs_cw_amplitude", "fnirs_cw_amplitude"]
        np.testing.assert_allclose(raw.get_data(picks=[0, 1], stop=4), samples.T)


@pytest.mark.parametrize("operation", ["hitachi_reader", "nirx_reader"])
def test_vendor_backend_rejects(operation, tmp_path):
    from fnirs_flow.execution.operations import create_default_registry

    registry = create_default_registry()
    if operation == "nirx_reader":
        folder = tmp_path / "incomplete"
        _write_nirx_fixture(folder)
        (folder / "measurement.wl2").unlink()
        with pytest.raises(RuntimeError, match="one nosatflags|wl2"):
            _typed_generic(registry, operation, filepath=str(folder))
    else:
        with pytest.raises((FileNotFoundError, OSError)):
            _typed_generic(registry, operation, filepath=str(tmp_path / "no-recording.csv"))


def _study_design_plan(tmp_path, weights):
    atom = create_method_atom_library().create_atom("study_design", atom_id="design", config_override={
        "readiness_status": "ready",
        "conditions": ["rest", "task"],
        "contrasts": [{"name": "task minus rest", "conditions": ["rest", "task"], "weights": weights}],
    })
    flow = FlowGraph(flow_id="agi-design", flow_atoms=[atom])
    return compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)


def test_study_design_compiles_numeric_contrast(tmp_path):
    compiled = _study_design_plan(tmp_path, [-1., 1.])
    assert compiled.plan["study_design"]["conditions"] == ["rest", "task"]
    assert compiled.plan["study_design"]["contrasts"][0]["weights"] == [-1., 1.]
    assert len(compiled.execution_dag.atom_map()["design"].template_definition_sha256) == 64
    persisted = json.loads((tmp_path / "compiled" / "plan.json").read_bytes())
    assert persisted["study_design"] == compiled.plan["study_design"]


def test_study_design_rejects_misaligned_weights(tmp_path):
    with pytest.raises(ValueError, match="distinct declared conditions"):
        _study_design_plan(tmp_path, [1.])


@pytest.mark.parametrize("template_id", ["study_design", "nirs_spm_surface_projection"])
def test_remaining_delegated_template_execution(template_id, tmp_path, monkeypatch):
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256

    output = tmp_path / "outputs"
    service = ExecutionService()
    if template_id == "study_design":
        from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
        from tests.test_atom_agi_native import _raw

        compiled = _study_design_plan(tmp_path, [-1., 1.])
        monkeypatch.setattr(MneNirsAdapter, "read_run", lambda *_: _raw(count=16))
        run = RunExecutionResult(run_id="design", status="running")
        service._execute_dag(RunContext(run_id=run.run_id, data_path="example.snirf"),
                             compiled.execution_dag.model_dump(), output, run)
        result, = run.atom_results
        assert result.output_handles["design_spec"] == compiled.plan["study_design"]
    else:
        input_csv, root = _projection_reference(tmp_path)
        atom = create_method_atom_library().create_atom(template_id, atom_id="projection", config_override={
            "path": str(input_csv), "reference_dir": str(root), "readiness_status": "ready",
            "head_coordinate_columns": {"x": "head_x", "y": "head_y", "z": "head_z"},
        })
        flow = FlowGraph(flow_id="agi-projection", flow_atoms=[atom])
        compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)
        result, = service.group_executor.execute_atoms(compiled.execution_dag.model_dump(), output)
        assert result.output_handles["validation"]["max_distance_mm"] == pytest.approx(0., abs=1e-9)
        assert result.provenance["source_sha256"] == hashlib.sha256(input_csv.read_bytes()).hexdigest()
        assert len(result.provenance["reference_checksums"]) == 18
    assert result.status == "completed", result.error
    node = compiled.execution_dag.atom_map()[result.atom_id]
    assert node.template_id == template_id and result.artifacts
    for record in result.artifacts:
        path = output / record["relative_path"]
        assert record["atom_id"] == node.atom_id
        assert hashlib.sha256(path.read_bytes()).hexdigest() == record["checksum"]
    proof = json.loads(path.read_bytes()) if template_id == "study_design" else result.provenance
    assert proof["backend_id"] == ("mne_nirs" if template_id == "study_design" else "core")
    assert proof["template_definition_sha256"] == node.template_definition_sha256
    assert proof["compiled_parameters_sha256"] == canonical_json_sha256(node.parameters)


def test_scientific_artifact_preserves_each_execution(tmp_path):
    from fnirs_flow.execution.artifact_writer import write_scientific_result

    node = {"atom_id": "same", "template_id": "evidence", "template_definition_sha256": "a" * 64}
    first = write_scientific_result({"result": 1}, node, tmp_path / "run", tmp_path, "stats")
    second = write_scientific_result({"result": 2}, node, tmp_path / "run", tmp_path, "stats")
    assert first["relative_path"] != second["relative_path"]
    for record in (first, second):
        assert hashlib.sha256((tmp_path / record["relative_path"]).read_bytes()).hexdigest() == record["checksum"]


@pytest.mark.parametrize("operation", ["nirs_spm_surface_projection"])
def test_projection_stage_rejection(operation, tmp_path):
    from fnirs_flow.adapters.nirsspm_projection import run_nirsspm_surface_projection_csv

    path = tmp_path / "already_projected.csv"
    path.write_text("head_x,head_y,head_z,coordinate_stage\n1,2,3,mni_cortex\n")
    with pytest.raises(ValueError, match="NIRS_SPM_DOUBLE_PROJECTION"):
        run_nirsspm_surface_projection_csv(path, tmp_path / "projection")


def _projection_reference(tmp_path):

    from scipy.io import loadmat
    from scipy.spatial import KDTree

    from fnirs_flow.acquisition.reference_data import resolve_nirsspm_reference_dir

    try:
        root = resolve_nirsspm_reference_dir(DATA_ROOT / "References/NIRS_SPM_v4_r1")
    except FileNotFoundError:
        pytest.skip("Original NIRS-SPM reference surfaces unavailable.")
    source = root / "nfri_functions" / "mat" / "nfri_mni_estimation"
    if not (source / "CrtSrfMNISm0017.mat").is_file():
        pytest.skip("Original multi-brain reference surfaces unavailable.")
    point = np.array([30., 40., 100.])  # Example head point in ProjectionBS_f.

    def load_cloud(path, suffix):
        arrays = loadmat(path)
        return np.column_stack([arrays[axis + suffix].ravel() for axis in ("xall", "yall", "zall")])

    # Independent nearest-neighbour and perpendicular-distance evaluation of the published formula.
    projections = []
    for index in range(1, 18):
        cloud = load_cloud(source / f"CrtSrfMNISm{index:04d}.mat", "M")
        tree = KDTree(cloud)
        _, order = tree.query(point, k=max(200, int(len(cloud) * .05 + .5)))
        closest = cloud[order]
        axis = np.mean(closest[:200], axis=0) - point
        near = closest[:int(len(cloud) * .05 + .5)]
        distances = np.linalg.norm(np.cross(near - point, axis), axis=1) / np.linalg.norm(axis)
        survivors = near[distances <= max(1, np.ceil(distances.min()))][:3]
        projections.append(survivors.mean(axis=0))
    edge = load_cloud(source / "BrainSurfEdgeMNI.mat", "BEM")
    _, closest = KDTree(edge).query(np.mean(projections, axis=0), k=3)
    expected = edge[closest].mean(axis=0)

    input_csv = tmp_path / "head.csv"
    input_csv.write_text(
        "label,coordinate_stage,head_x,head_y,head_z,projected_mni_x,projected_mni_y,projected_mni_z\n"
        f"example,mni_head,30,40,100,{expected[0]},{expected[1]},{expected[2]}\n"
    )
    return input_csv, root


def test_nirsspm_surface_against_published_mesh_and_formula(tmp_path):
    from fnirs_flow.adapters.nirsspm_projection import run_nirsspm_surface_projection_csv

    input_csv, root = _projection_reference(tmp_path)
    output = run_nirsspm_surface_projection_csv(input_csv, tmp_path / "native", reference_dir=root)
    assert output["output_handles"]["validation"]["max_distance_mm"] == pytest.approx(0., abs=1e-9)
