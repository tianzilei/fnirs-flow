"""End-to-end project data export and its failure boundaries."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.flow.serialization import load_canonical_flow
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from fnirs_flow.infrastructure.uri import ProjectURI
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.test_atom_agi_partial import _projection_reference

_DATA = Path(__file__).resolve().parents[1] / "Sample/BIDS-NIRS-Tapping-master"


def _report_flow(kind="methods_md", *, connect=True):
    library = create_method_atom_library()
    producer = library.create_atom(
        "methods_report",
        atom_id="report",
        config_override={
            "plan": {"flow_id": "approved-analysis", "acquisition": {"sampling_rate": 8, "wavelengths": [760, 850]}},
            "qc_summary": {"sci_threshold": 0.8},
            "readiness_status": "ready",
        },
    )
    exporter = library.create_atom(
        "atom_data_export",
        atom_id="export",
        config_override={
            "artifact_type": kind,
            "readiness_status": "ready",
        },
    )
    return FlowGraph(
        flow_id="typed-project-export",
        flow_atoms=[producer, exporter],
        edges=[
            FlowEdge(
                id="report-to-export",
                source="report",
                source_handle="methods_md",
                target="export",
                target_handle="input_data",
            )
        ]
        if connect
        else [],
    )


def _compile(flow, project, *, missing=False):
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), project)
    rows = []
    for subject in ("01", "02"):
        recording = _DATA / f"sub-{subject}/nirs/sub-{subject}_task-tapping_nirs.snirf"
        if not recording.is_file():
            pytest.skip("Public tapping fixture unavailable.")
        path = project / "absent.snirf" if missing and subject == "02" else recording
        rows.append(
            {
                "subject": subject,
                "task": "tapping",
                "path": str(path),
                "events_path": str(recording.with_name(recording.name.replace("_nirs.snirf", "_events.tsv"))),
            }
        )
    (project / "compiled" / "data_manifest.json").write_text(json.dumps({"subject_session_runs": rows}))
    return compiled


def _execute(project):
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(project), attempt_id="typed-derivative"))
    (stage,) = [run for run in result.run_results if run.run_id == "project"]
    (export,) = stage.atom_results
    return result, export


def _artifact_path(project, uri):
    location = ProjectURI(uri)
    assert location.authority == "outputs"
    return project.joinpath(*location.path.parts[1:])


@pytest.mark.parametrize("template_id", ["atom_data_export"])
def test_project_export_template_execution(template_id, tmp_path):
    compiled = _compile(_report_flow(), tmp_path)
    result, export = _execute(tmp_path)
    assert result.successful_runs == result.total_runs == 2
    assert result.failed_runs == 0 and export.status == "completed", export.error
    node = compiled.execution_dag.atom_map()["export"]
    assert node.template_id == template_id
    manifest_path = _artifact_path(tmp_path, export.output_handles["manifest"])
    manifest = json.loads(manifest_path.read_bytes())
    assert manifest["attempt_id"] == result.attempt_id
    assert manifest["artifact_type"] == "methods_md"
    assert manifest["producer"]["output_port"] == "methods_md"
    source_node = compiled.execution_dag.atom_map()["report"]
    assert manifest["producer"]["template_definition_sha256"] == source_node.template_definition_sha256
    assert manifest["exporter"]["template_definition_sha256"] == node.template_definition_sha256
    assert manifest["exporter"]["compiled_parameters_sha256"] == canonical_json_sha256(node.parameters)
    assert [row["run_id"] for row in manifest["files"]] == ["sub-01_task-tapping", "sub-02_task-tapping"]
    log = json.loads((tmp_path / "logs/artifact_manifest.json").read_bytes())
    logged = {artifact["artifact_id"]: artifact for artifact in log["artifacts"]}
    for file, uri in zip(manifest["files"], export.output_handles["output_data"], strict=True):
        exported = _artifact_path(tmp_path, uri)
        source = _artifact_path(tmp_path, file["source_uri"])
        assert exported.read_bytes() == source.read_bytes()
        assert hashlib.sha256(exported.read_bytes()).hexdigest() == file["sha256"]
        assert "8 Hz" in exported.read_text() and "760, 850" in exported.read_text()
        assert logged[file["source_artifact_id"]]["sha256"] == file["sha256"]
    for artifact in export.artifacts:
        assert logged[artifact["artifact_id"]]["sha256"] == artifact["checksum"]
    provenance = json.loads((tmp_path / "logs/provenance_log.json").read_bytes())
    assert any(
        item["step_id"] == "project/export" and item["parameters"]["status"] == "completed" for item in provenance
    )
    _, retry = _execute(tmp_path)
    assert retry.output_handles == export.output_handles


def test_project_export_copies_group_projection_csv(tmp_path):
    source, root = _projection_reference(tmp_path)
    flow = _report_flow("surface_projection_csv")
    library = create_method_atom_library()
    flow.flow_atoms[0] = library.create_atom(
        "nirs_spm_surface_projection",
        atom_id="report",
        config_override={
            "path": str(source),
            "reference_dir": str(root),
            "readiness_status": "ready",
            "head_coordinate_columns": {"x": "head_x", "y": "head_y", "z": "head_z"},
        },
    )
    flow.edges[0].source_handle = "nirsspm_projected_mni"
    _compile(flow, tmp_path)
    result, export = _execute(tmp_path)
    assert result.failed_runs == 0 and export.status == "completed", export.error
    (output,) = export.output_handles["output_data"]
    manifest = json.loads(_artifact_path(tmp_path, export.output_handles["manifest"]).read_bytes())
    (item,) = manifest["files"]
    assert item["run_id"] == "group"
    assert _artifact_path(tmp_path, output).read_bytes() == _artifact_path(tmp_path, item["source_uri"]).read_bytes()


def test_project_export_copies_channel_csv_from_real_glm(tmp_path):
    import csv

    from fnirs_flow.application.flow_use_cases import load_example_flow

    flow = load_canonical_flow(load_example_flow("demo_task_glm_real.json"))
    library = create_method_atom_library()
    output = library.create_atom(
        "atom_data_export",
        atom_id="export",
        config_override={
            "artifact_type": "channel_csv",
            "readiness_status": "ready",
        },
    )
    flow.flow_atoms.append(output)
    flow.edges.append(
        FlowEdge(
            id="channel-to-export",
            source="channel_output",
            source_handle="channel_results",
            target=output.id,
            target_handle="input_data",
        )
    )
    _compile(flow, tmp_path)
    result, export = _execute(tmp_path)
    assert result.successful_runs == 2 and export.status == "completed", [r.failed_error for r in result.run_results]
    manifest = json.loads(_artifact_path(tmp_path, export.output_handles["manifest"]).read_bytes())
    for file, uri in zip(manifest["files"], export.output_handles["output_data"], strict=True):
        exported = _artifact_path(tmp_path, uri)
        assert exported.read_bytes() == _artifact_path(tmp_path, file["source_uri"]).read_bytes()
        with exported.open(newline="") as stream:
            row = next(csv.DictReader(stream))
        assert row["source_atom_id"] == "channel_output"


def test_project_export_group_summary_uses_current_attempt(tmp_path):
    import csv

    from fnirs_flow.application.flow_use_cases import load_example_flow

    flow = load_canonical_flow(load_example_flow("demo_task_glm_real.json"))
    roi = flow.get_atom("roi_output")
    roi.config["roi_mapping"] = {"motor": [0, 1]}
    library = create_method_atom_library()
    group = library.create_atom(
        "group_summary", atom_id="custom-group-id", config_override={"readiness_status": "ready"}
    )
    export = library.create_atom(
        "atom_data_export",
        atom_id="export",
        config_override={
            "artifact_type": "group_summary_csv",
            "readiness_status": "ready",
        },
    )
    flow.flow_atoms.extend([group, export])
    flow.edges.extend(
        [
            FlowEdge(
                id="roi-to-group",
                source=roi.id,
                source_handle="roi_results",
                target=group.id,
                target_handle="roi_results",
            ),
            FlowEdge(
                id="group-to-export",
                source=group.id,
                source_handle="group_csv",
                target=export.id,
                target_handle="input_data",
            ),
        ]
    )
    _compile(flow, tmp_path)
    result, exported = _execute(tmp_path)
    assert result.successful_runs == 2 and exported.status == "completed", exported.error
    (uri,) = exported.output_handles["output_data"]
    with _artifact_path(tmp_path, uri).open(newline="") as stream:
        row = next(csv.DictReader(stream))
    assert row["roi"] == "motor" and int(row["n_subjects"]) == 2

    # A later run without ROI mapping can still produce channel results. The old group CSV cannot qualify it.
    roi.config.pop("roi_mapping")
    _compile(flow, tmp_path)
    result, retry = _execute(tmp_path)
    assert result.successful_runs == 2 and retry.status == "failed"
    assert "DATA_EXPORT_ARTIFACT_AMBIGUOUS" in retry.error


@pytest.mark.parametrize(
    ("kind", "connect", "code"),
    [
        (None, True, "DATA_EXPORT_TYPE_INVALID"),
        ("channel_csv", True, "DATA_EXPORT_INPUT_TYPE_MISMATCH"),
        ("methods_md", False, "DATA_EXPORT_INPUT_REQUIRED"),
    ],
)
def test_project_export_rejects_bad_contract(kind, connect, code, tmp_path):
    flow = _report_flow(kind, connect=connect)
    if not connect:
        flow.flow_atoms.pop(0)
    with pytest.raises(ValueError, match=code):
        compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)


def test_project_export_rejects_partial_run(tmp_path):
    _compile(_report_flow(), tmp_path, missing=True)
    result, export = _execute(tmp_path)
    assert result.successful_runs == 1 and result.skipped_runs == 1
    assert result.failure_ids == ["project"] and export.status == "failed"
    assert "DATA_EXPORT_INCOMPLETE_RUNS" in export.error
    assert not (tmp_path / "derivatives/exports").exists()


def test_project_export_rejects_changed_source(tmp_path, monkeypatch):
    _compile(_report_flow(), tmp_path)
    write_outputs = ExecutionService._write_run_outputs

    def write_then_change_source(self, run, output):
        write_outputs(self, run, output)
        if run.run_id == "sub-02_task-tapping":
            derivative = next(artifact for artifact in run.artifacts if artifact["type"] == "ScientificReport")
            _artifact_path(output, derivative["uri"]).write_text("Changed after receipt")

    monkeypatch.setattr(ExecutionService, "_write_run_outputs", write_then_change_source)
    result, export = _execute(tmp_path)
    assert result.successful_runs == 2 and result.failure_ids == ["project"]
    assert result.failed_runs == 0
    assert export.status == "failed" and "DATA_EXPORT_CHECKSUM_MISMATCH" in export.error
    assert not list((tmp_path / "derivatives/exports").iterdir())


def test_project_export_rejects_unattributed_derivative(tmp_path, monkeypatch):
    _compile(_report_flow(), tmp_path)
    write_outputs = ExecutionService._write_run_outputs

    def write_without_attribution(self, run, output):
        write_outputs(self, run, output)
        (report,) = run.atom_results
        for artifact in report.artifacts:
            artifact.pop("source_atom_ids", None)

    monkeypatch.setattr(ExecutionService, "_write_run_outputs", write_without_attribution)
    _, export = _execute(tmp_path)
    assert export.status == "failed" and "DATA_EXPORT_ARTIFACT_AMBIGUOUS" in export.error


def test_project_export_retry_requires_exact_published_members(tmp_path):
    _compile(_report_flow(), tmp_path)
    _, export = _execute(tmp_path)
    destination = _artifact_path(tmp_path, export.output_handles["manifest"]).parent
    (destination / "extra.txt").write_text("An unrelated file")
    _, retry = _execute(tmp_path)
    assert retry.status == "failed" and "DATA_EXPORT_CHECKSUM_MISMATCH" in retry.error


def test_project_package_preserves_atom_receipt_bytes(tmp_path):
    from zipfile import ZipFile

    from fnirs_flow.exporters.package_exporter import export_package
    from fnirs_flow.exporters.package_verifier import verify_package

    project = tmp_path / "project"
    _compile(_report_flow(), project)
    result, export = _execute(project)
    assert export.status == "completed"
    package = export_package(project, tmp_path / "portable.zip")
    assert verify_package(package).valid
    checksummed = [
        item
        for item in result.artifacts
        if item["type"]
        in {
            "ScientificResult",
            "ScientificReport",
            "ExportedFile",
            "DataExportManifest",
        }
    ]
    assert checksummed
    missing = next(item["relative_path"] for item in checksummed if item["type"] == "ScientificResult")
    incomplete = tmp_path / "incomplete.zip"
    with ZipFile(package) as archive, ZipFile(incomplete, "w") as partial:
        for item in checksummed:
            assert hashlib.sha256(archive.read(item["relative_path"])).hexdigest() == item["checksum"]
        for path in archive.namelist():
            if path != missing:
                partial.writestr(path, archive.read(path))
    result = verify_package(incomplete)
    assert not result.valid and missing in result.missing_files


@pytest.mark.parametrize(
    ("kind", "producer", "port", "config", "expected"),
    [
        ("checklist_json", "reporting_checklist", "report", {"qc_report": {"sci_mean": 0.9}}, "sci_mean"),
        (
            "risk_register_json",
            "risk_register",
            "risk_report",
            {"validation_results": {"risks": []}},
            '"risk_count": 0',
        ),
        (
            "methods_section_md",
            "atom_methods_report",
            "output_data",
            {"plan": {"flow_id": "checked-plan"}},
            "checked-plan",
        ),
    ],
)
def test_project_export_other_report_types(kind, producer, port, config, expected, tmp_path):
    library = create_method_atom_library()
    flow = _report_flow(kind)
    flow.flow_atoms[0] = library.create_atom(
        producer,
        atom_id="report",
        config_override={
            **config,
            "readiness_status": "ready",
        },
    )
    flow.edges[0].source_handle = port
    _compile(flow, tmp_path)
    _, export = _execute(tmp_path)
    assert export.status == "completed", export.error
    for uri in export.output_handles["output_data"]:
        assert expected in _artifact_path(tmp_path, uri).read_text()


def test_project_export_channel_json_and_roi_formats(tmp_path):
    import csv

    from fnirs_flow.application.flow_use_cases import load_example_flow

    flow = load_canonical_flow(load_example_flow("demo_task_glm_real.json"))
    flow.get_atom("roi_output").config["roi_mapping"] = {"motor": [0, 1]}
    library = create_method_atom_library()
    types = (
        ("channel_json", "channel_output", "channel_results"),
        ("roi_csv", "roi_output", "roi_results"),
        ("roi_json", "roi_output", "roi_results"),
    )
    for kind, source, port in types:
        atom = library.create_atom(
            "atom_data_export",
            atom_id=kind,
            config_override={
                "artifact_type": kind,
                "readiness_status": "ready",
            },
        )
        flow.flow_atoms.append(atom)
        flow.edges.append(
            FlowEdge(id=f"export-{kind}", source=source, source_handle=port, target=atom.id, target_handle="input_data")
        )
    _compile(flow, tmp_path)
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path), attempt_id="table-exports"))
    assert not result.failure_ids
    (stage,) = [run for run in result.run_results if run.run_id == "project"]
    assert {item.atom_id for item in stage.atom_results} == {kind for kind, _, _ in types}
    for export in stage.atom_results:
        assert export.status == "completed", export.error
        for uri in export.output_handles["output_data"]:
            path = _artifact_path(tmp_path, uri)
            if path.suffix == ".json":
                row = json.loads(path.read_bytes())[0]
            else:
                with path.open(newline="") as stream:
                    row = next(csv.DictReader(stream))
            assert row["source_atom_id"] == ("channel_output" if export.atom_id == "channel_json" else "roi_output")
