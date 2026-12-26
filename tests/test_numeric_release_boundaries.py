"""Exercise optional command contracts and exported scientific evidence."""

import gzip
import hashlib
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow import cli_parser
from fnirs_flow.execution import meta_handlers
from fnirs_flow.execution.method_details import method_details
from fnirs_flow.exporters import reports
from fnirs_flow.flow.research_parameters import validate_research_config
from fnirs_flow.processed_hb.contracts import audit_events
from fnirs_flow.processed_hb.io import ProcessedHbParseError, read_vendor_processed_hb
from fnirs_flow.recommendation.calibration import CalibrationMetrics, evaluate_release_gates
from fnirs_flow.reporting.analysis_methods import _describe
from tests.test_processed_hb_reader_edges import BODY, COLUMNS, LABELS


def test_optional_command_only_succeeds_after_complete_analysis(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli_parser, "__file__", str(tmp_path / "cli_parser.py"))
    assert "run-processed-hb" not in cli_parser.build_parser().format_help()
    module = tmp_path / "processed_hb/pipeline.py"
    module.parent.mkdir()
    module.touch()
    args = cli_parser.build_parser().parse_args(
        [
            "run-processed-hb",
            "--provenance",
            "sources",
            "--population",
            "subjects",
            "--events",
            "times",
            "--outdir",
            str(tmp_path),
            "--solver",
            "ar1",
            "--record-id",
            "participant1",
        ]
    )
    outcome = {}

    def invoke(**kwargs):
        assert kwargs["solver"] == "ar1" and kwargs["record_ids"] == ["participant1"]
        if not outcome:
            raise ValueError("unusable event times")
        return {"counts": outcome}

    monkeypatch.setitem(
        sys.modules, "fnirs_flow.processed_hb.pipeline", SimpleNamespace(run_fixed_event_processed_hb_analysis=invoke)
    )
    assert args.func(args) == 1
    assert "unusable event times" in capsys.readouterr().out
    for failed, partial, status in ((1, 0, 1), (0, 1, 1), (0, 0, 0)):
        outcome.update(failed_records=failed, partial_records=partial)
        assert args.func(args) == status
        first = capsys.readouterr().out.splitlines()[0]
        assert first == ("Processed-Hb analysis incomplete" if status else "Processed-Hb analysis complete")


def test_nonfinite_or_boolean_calibration_metrics_fail_closed():
    for value in (True, np.nan, 1.001):
        metrics = CalibrationMetrics(0, 0, 0, 0, value, value, True)
        result = evaluate_release_gates(metrics)
        assert not result.passed and len(result.failures) == 2
        assert all("finite ratio" in msg for msg in result.failures)


def test_reports_retain_parameters_failures_and_risk_state(tmp_path):
    clean = reports.generate_validation_report([], [], [], tmp_path).read_text()
    assert "## Errors" not in clean and "## Warnings" not in clean and "No risks identified" in clean
    plan = {"preprocessing_atoms": [{"atom_id": "temporal", "parameters": {"cutoff": 0.033}}]}
    assert '"cutoff": 0.033' in reports.generate_analysis_plan(plan, tmp_path).read_text()
    report = reports.generate_validation_report(["missing event"], ["short window"], [], tmp_path).read_text()
    assert "missing event" in report and "short window" in report and "No risks identified" in report
    text, citation = _describe(SimpleNamespace(operation="roi_term_decoding", settings={"tested_terms": 4}))
    assert citation == "neurosynth" and "separate corrections" in text
    details = method_details(
        None,
        0,
        "hb_stimulus_inference",
        {"score_mode": "cbsi", "short_references": [2, 3], "min_projection_sd": 0, "private": "secret"},
        {},
    )
    assert details == {"score_mode": "cbsi", "n_short_regressed": 2, "min_projection_sd": 0}


def test_repeated_timestamps_and_infinite_window_end_are_rejected(tmp_path):
    path = tmp_path / "case_RE.TXT"
    path.write_text(LABELS + COLUMNS + BODY.replace("1\tB", "0\tB"))
    with pytest.raises(ProcessedHbParseError, match="duplicates=1"):
        read_vendor_processed_hb(path)
    with pytest.raises(ValueError, match="non-finite"):
        audit_events([{"onset": "1e308", "duration": "1e308"}], first_time_s=0, last_time_s=10)


def test_sensitivity_can_take_geometry_from_an_edge():
    atom = SimpleNamespace(operation="sensitivity_analysis", config={})
    validate_research_config(atom, {"spatial_priors"})


def test_compressed_exclusions_match_the_original_tsv(tmp_path):
    import pandas as pd

    excluded = pd.DataFrame({"id": ["example"], "reason": ["€" * 360000]})
    local = tmp_path / "local"
    audit = {}
    path = meta_handlers._write_exclusions(tmp_path, excluded, {"_local_dir": str(local)}, audit)
    raw = gzip.decompress(path.read_bytes())
    assert path.parent == local and not (tmp_path / "excluded.tsv").exists()
    assert raw.decode() == excluded.to_csv(sep="\t", index=False)
    assert audit["local_exclusions"] == {"file": path.name, "rows": 1, "tsv_sha256": hashlib.sha256(raw).hexdigest()}


def test_approximate_roi_coordinates_are_identified(monkeypatch):
    from fnirs_flow.analysis import meta_roi

    monkeypatch.setattr(meta_roi, "select", lambda *a: {"roi": {"approximate_mni": True}})
    result = meta_handlers.roi_analysis_selection(SimpleNamespace(parameters={"_inputs": {"studyset": object()}}))
    assert "approximate MNI" in result["warnings"][0]


def test_scope_and_unknown_operation_prevent_dispatch():
    from fnirs_flow.execution.operations import OperationRegistry, OperationSpec

    registry = OperationRegistry()
    registry.register(OperationSpec("aggregate", execution_scope="group"))
    assert registry.validate_execution("missing") == ["Unknown operation: missing"]
    assert registry.validate_execution("aggregate") == ["Operation aggregate requires scope group, got run"]
    assert not registry.validate_execution("aggregate", scope="group")


def test_studyset_annotations_are_only_required_for_features(tmp_path):
    from fnirs_flow.execution.project_inputs import project_run

    for name in ("studies", "analyses", "coordinates"):
        (tmp_path / f"{name}.parquet").touch()
    params = {"studyset_path": ".", "release": "r"}
    dag = {"atoms": [dict(atom_id="source", operation="studyset_import", parameters=params)]}
    assert project_run(dag, tmp_path) == "reference"
    params["feature_group"] = "words"
    with pytest.raises(ValueError, match="annotations.parquet"):
        project_run(dag, tmp_path)
