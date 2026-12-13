"""Plain-text methods are generated from execution evidence and shipped with results."""

import json
import zipfile
from hashlib import sha256

import pytest

from fnirs_flow.domain.artifacts import ProvenanceRecord
from fnirs_flow.execution.analysis_methods import (
    METHODS_FILE,
    PROCESSED_METHODS_FILE,
    plan_methods_text,
    saved_methods_file,
    write_execution_methods,
)
from fnirs_flow.execution.method_details import method_details, provenance_offset
from fnirs_flow.execution.models import AtomExecutionResult, ExecutionRequest, RunExecutionResult
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.exporters.package_exporter import export_package


def _result(name, status="completed", **settings):
    return AtomExecutionResult(
        atom_id=name, status=status,
        provenance={"backend_id": "mne_nirs", "method_settings": settings},
    )


def test_executed_methods_use_effective_settings_and_omit_failed_procedures(tmp_path):
    dag = {"atoms": [
        {"atom_id": "glm", "operation": "first_level_glm", "category": "analysis",
         "parameters": {"noise_model": "ols"}},
        {"atom_id": "motion", "operation": "motion_correction", "parameters": {"method": "tddr"}},
        {"atom_id": "filter", "operation": "filtering", "parameters": {"l_freq": 0.02}},
        {"atom_id": "hb", "operation": "mbll_conversion", "parameters": {"ppf": 6}},
        {"atom_id": "short", "operation": "short_channel_regression"},
        {"atom_id": "roi", "operation": "roi_output", "category": "output"},
        {"atom_id": "other", "operation": "custom", "parameters": {
            "method": "example", "observations": [[12345]], "token": "secret",
            "config": {"root": "/Users/private/signal", "alpha": 0.02},
        }, "evidence_refs": ["EQ_internal", "PMID:123", "doi:10.1016/j.neuroimage.2018.09.025"]},
    ]}
    cached = _result("filter", h_freq=0.15, phase="zero")
    cached.provenance["preprocessing_cache"] = {"status": "hit"}
    runs = [
        RunExecutionResult(run_id="one", status="completed", atom_results=[
            _result("glm", noise_model="ar1"), _result("motion"), cached,
            _result("hb", ppf=[5.1, 6.2]), _result("short", applied=False), _result("roi", n_rois=0), _result("other"),
        ]),
        RunExecutionResult(run_id="two", status="failed", atom_results=[
            _result("motion"), _result("filter", "failed"), _result("hb", "skipped"),
        ], skipped_steps=["short", "glm"]),
    ]
    path = tmp_path / "methods.txt"
    write_execution_methods(path, dag, runs, [], None, "run-123")
    report = path.read_text(encoding="utf-8")
    assert "1 completed, 1 failed" in report
    assert "0.02 to 0.15 Hz" in report and "1 cached" in report
    assert "ppf = [5.1, 6.2]" in report
    assert "AR(1)" in report and "noise_model = ols" not in report
    assert "filter failed" in report and "hb skipped" in report
    assert "no short channels" in report and "Gagnon" not in report
    assert "returned no regions" in report and "averaged within" not in report
    assert report.count("temporal derivative distribution repair") == 1
    assert report.index("Signal processing and quality control") < report.index("Statistical analysis")
    assert report.count("https://doi.org/10.1016/j.neuroimage.2018.09.025") == 1
    assert "https://pubmed.ncbi.nlm.nih.gov/123/" in report and "EQ_internal" not in report
    assert "alpha = 0.02" in report
    for fragment in ("/Users/", "secret", "12345", "##", "<br>", "**", "]("):
        assert fragment not in report
    write_execution_methods(path, dag, [RunExecutionResult(run_id="empty", status="skipped")], [], None, "next")
    assert "Fishburn" not in path.read_text(encoding="utf-8")


def test_method_details_only_use_provenance_from_current_call():
    class Adapter:
        provenance = ProvenanceRecord()

    adapter = Adapter()
    adapter.provenance.log("short_channel_regression", {"applied": True})
    offset = provenance_offset(adapter)
    assert not method_details(adapter, offset, "short_channel_regression", None, {})
    adapter.provenance.log("short_channel_regression", {"applied": False, "source_file": "sensitive"})
    assert method_details(adapter, offset, "short_channel_regression", None, {}) == {"applied": False}


def test_reports_follow_the_selected_branch_without_using_a_stale_derivative(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    manifest = compiled / "data_manifest.json"
    for filename in (METHODS_FILE, PROCESSED_METHODS_FILE):
        report = tmp_path / filename
        report.parent.mkdir(parents=True)
        report.write_text("report")
    manifest.write_text('{"data_branch": "vendor_processed_hb"}')
    assert saved_methods_file(tmp_path) == tmp_path / PROCESSED_METHODS_FILE
    manifest.write_text('{}')
    assert saved_methods_file(tmp_path) == tmp_path / METHODS_FILE
    (tmp_path / METHODS_FILE).unlink()
    assert saved_methods_file(tmp_path) is None
    (tmp_path / METHODS_FILE).symlink_to(tmp_path / PROCESSED_METHODS_FILE)
    assert saved_methods_file(tmp_path) is None


def test_group_description_uses_recorded_model_outputs_and_correction(tmp_path):
    (tmp_path / "group_design_spec.json").write_text(json.dumps({
        "design_type": "two_sample_t", "covariance": "hc3", "permutation_count": 300,
    }))
    (tmp_path / "group_glm_results.csv").write_text("coefficient\n1\n")
    (tmp_path / "group_contrasts.json").write_text('[{"name":"difference","weights":[0, 1]}]')
    correction = tmp_path / "multiple_comparison_results.csv"
    correction.write_text("correction_method,family_scope\nfdr_bh,features_x_contrasts\n")
    path = tmp_path / "methods.txt"
    write_execution_methods(path, {}, [], [], tmp_path / "group_summary.csv", "one")
    text = path.read_text(encoding="utf-8")
    assert "two sample t" in text and "permutation_count = 300" in text
    assert "weights = [0, 1]" in text
    assert "Benjamini & Hochberg, 1995" in text and "10.1111/j.2517-6161.1995.tb02031.x" in text
    correction.write_text("correction_method,family_scope\nnone,features_x_contrasts\n")
    write_execution_methods(path, {}, [], [], tmp_path / "group_summary.csv", "two")
    assert "Benjamini" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("profile", ["submission_package", "reviewer_package", "reproducibility_package"])
def test_package_preserves_methods_and_checksum_for_each_profile(tmp_path, profile):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    for filename in ("plan.json", "adapter_manifest.json", "reproducibility_manifest.json", "risk_register.json"):
        (compiled / filename).write_text("{}")
    (compiled / "execution_dag.json").write_text(json.dumps({
        "atoms": [{"atom_id": "m", "operation": "tddr", "category": "preprocessing"}],
    }))
    (compiled / "data_manifest.json").write_text(json.dumps({"subject_session_runs": [{"subject": "01"}]}))
    plan = plan_methods_text(compiled)
    assert "Planned" in plan and "Fishburn" in plan
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path)))
    report = (tmp_path / METHODS_FILE).read_bytes()
    assert b"Fishburn" not in report and b"skipped" in report
    assert any(item["type"] == "AnalysisMethodsText" for item in result.artifacts)
    records = json.loads((tmp_path / "logs/artifact_manifest.json").read_text())["artifacts"]
    assert any(item["sha256"] == sha256(report).hexdigest() for item in records)
    package = export_package(tmp_path, tmp_path / "output.zip", profile_id=profile)
    with zipfile.ZipFile(package) as archive:
        assert archive.read(METHODS_FILE) == report
        files = json.loads(archive.read("manifest.json"))["files"]
        assert files[METHODS_FILE]["sha256"] == sha256(report).hexdigest()
        assert "methods.txt" not in archive.namelist()
    excluded = export_package(tmp_path, tmp_path / "excluded.zip", profile_id=profile, exclude_members=[METHODS_FILE])
    with zipfile.ZipFile(excluded) as archive:
        assert not any(path.endswith("methods.txt") for path in archive.namelist())


def _execute(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir(exist_ok=True)
    for name in ("plan", "adapter_manifest", "reproducibility_manifest", "risk_register"):
        (compiled / f"{name}.json").write_text("{}")
    (compiled / "execution_dag.json").write_text(json.dumps({
        "atoms": [{"atom_id": "filter", "operation": "filtering", "parameters": {"h_freq": 0.2}}],
    }))
    (compiled / "data_manifest.json").write_text(json.dumps({"subject_session_runs": [{"subject": "01"}]}))
    return ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path)))


def test_report_follows_the_execution_digest_and_plan(tmp_path):
    from fnirs_flow.exporters.package_verifier import verify_package

    _execute(tmp_path)
    report = tmp_path / METHODS_FILE
    original = report.read_bytes()
    source = export_package(tmp_path, tmp_path / "archive.zip")
    with zipfile.ZipFile(source) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    for content in (None, b"changed"):
        broken = tmp_path / "broken.zip"
        with zipfile.ZipFile(broken, "w") as archive:
            for name, data in members.items():
                if name == METHODS_FILE:
                    if content is None:
                        continue
                    data = content
                if name == "manifest.json" and content:
                    manifest = json.loads(data)
                    manifest["files"][METHODS_FILE]["sha256"] = sha256(content).hexdigest()
                    data = json.dumps(manifest).encode()
                archive.writestr(name, data)
        assert not verify_package(broken).valid
        if content:
            report.write_bytes(content)
        else:
            report.unlink()
        with pytest.raises(ValueError, match="methods.txt"):
            export_package(tmp_path, tmp_path / "wrong.zip")
        package = export_package(tmp_path, tmp_path / "omit.zip", exclude_members=[METHODS_FILE])
        assert verify_package(package).valid
    report.write_bytes(original)
    with pytest.raises(ValueError, match="different attempts"):
        saved_methods_file(tmp_path, run_id="another-run")
    dag = tmp_path / "compiled/execution_dag.json"
    dag.write_text(dag.read_text().replace("0.2", "0.13"))
    assert "0.13" in plan_methods_text(dag.parent)
    with pytest.raises(ValueError, match="plan changed"):
        export_package(tmp_path, tmp_path / "wrong.zip")


@pytest.mark.parametrize("failure", ["temporary", "replace"])
def test_unwritable_report_preserves_summary_and_drops_previous_text(tmp_path, monkeypatch, failure):
    from pathlib import Path

    from fnirs_flow.execution import method_files

    _execute(tmp_path)
    assert (tmp_path / METHODS_FILE).exists()
    replace = Path.replace

    def fail(*args, **kwargs):
        raise OSError("report storage unavailable")

    def replace_other(path, target):
        return fail() if target.name == "methods.txt" else replace(path, target)

    if failure == "temporary":
        monkeypatch.setattr(method_files, "NamedTemporaryFile", fail)
    else:
        monkeypatch.setattr(Path, "replace", replace_other)
    result = _execute(tmp_path)
    summary = json.loads((tmp_path / "logs/execution_summary.json").read_bytes())
    assert summary["methods"]["status"] == "failed"
    assert summary["attempt_id"] == result.attempt_id
    assert not (tmp_path / METHODS_FILE).exists()
    assert not any(item["type"] == "AnalysisMethodsText" for item in result.artifacts)
    with zipfile.ZipFile(export_package(tmp_path, tmp_path / "failed.zip")) as archive:
        assert not any(name.endswith("methods.txt") for name in archive.namelist())
    path = tmp_path / PROCESSED_METHODS_FILE
    path.parent.mkdir(parents=True)
    path.write_text("old")
    manifest = {"fnirs_flow_version": "test"}
    rows = dict(runs=[], provenance=[], events=[], designs=[], estimates=[], contrasts=[])
    paths = {}
    method_files.publish_processed_methods(manifest, rows, {}, tmp_path / "compiled", path.parent, paths)
    assert manifest["methods"]["status"] == "failed" and not paths and not path.exists()


def test_reader_honors_record_selection_and_bound_path():
    from types import SimpleNamespace

    from fnirs_flow.execution.builtin_handlers import read_recording

    backend = SimpleNamespace(read_run=lambda path, *, recording_index: (path, recording_index))
    assert read_recording(backend, "bound", {"path": "other", "recording_index": 2}) == ("bound", 2)
    for index in (-1, True, "1"):
        with pytest.raises(ValueError, match="recording_index"):
            read_recording(backend, "bound", {"recording_index": index})
    with pytest.raises(ValueError, match="SNIRF"):
        read_recording(backend, "bound", {"hardware_format": "unavailable"})
    with pytest.raises(ValueError, match="does not support"):
        read_recording(SimpleNamespace(read_run=lambda path: path), "bound", {"recording_index": 7})


def test_reports_do_not_disclose_observations_or_unused_settings(tmp_path):
    dag = {"atoms": [
        {"atom_id": "cv", "operation": "subject_wise_cross_validation",
         "parameters": {"groups": ["private-s1", "private-s2"] * 4, "n_splits": 2}},
        {"atom_id": "effect", "operation": "cohens_d", "parameters": {"groups": [[1.186, 2.732], [3.475, 7.581]]}},
        {"atom_id": "hb", "operation": "beer_lambert_law", "backend_id": "mne_nirs",
         "parameters": {"spectrum": "unused_spectrum", "ppf": 6}},
    ]}
    (tmp_path / "execution_dag.json").write_text(json.dumps(dag))
    runs = [RunExecutionResult(run_id="one", status="completed", atom_results=[
        _result("cv"), _result("effect"), _result("hb", ppf=6),
    ])]
    report = tmp_path / "methods.txt"
    write_execution_methods(report, dag, runs, [], None, "test")
    for text in (plan_methods_text(tmp_path), report.read_text()):
        assert not any(secret in text for secret in ("private-s", "1.186", "7.581", "unused_spectrum"))
        assert "n_groups = 2" in text and "n_splits = 2" in text
    dag["atoms"][-1]["backend_id"] = "cedalion"
    (tmp_path / "execution_dag.json").write_text(json.dumps(dag))
    assert "unused_spectrum" in plan_methods_text(tmp_path)


def test_subject_indicators_and_private_metadata_stay_out_of_shared_outputs(tmp_path):
    from fnirs_flow.execution.group_model import write_group_model_outputs

    _execute(tmp_path)
    group = tmp_path / "derivatives/group"
    group.mkdir(exist_ok=True)
    rows = [dict(participant_id=f"private-{i}", group=["A", "B"][i % 2], timepoint=label,
                 beta=0.34*i + j*0.6 + (j*i*i)*.015, roi="M1", email="fake@example.invalid")
            for i in range(8) for j, label in enumerate(("pre", "post"))]
    write_group_model_outputs(rows, "group", group, group_config={
        "design_type": "mixed_effects", "factors": ["group"], "within_subject_factors": ["timepoint"],
        "random_effects": ["participant_id"],
    })
    report = tmp_path / "methods.txt"
    write_execution_methods(report, {}, [], [], group / "group_summary.csv", "recorded")
    text = report.read_text()
    assert "fixed-effect indicators" in text and "private-" not in text
    table = group / "analysis_table.csv"
    assert "email" not in table.read_text()
    table.write_text("participant_id,group,email,beta\nsub-1,A,fake@example.invalid,2.5\n")
    for name in ("participant_table_preview.json", "participant_table.snapshot"):
        (group / name).write_text('["fake@example.invalid"]')
    with zipfile.ZipFile(export_package(tmp_path, tmp_path / "group.zip")) as archive:
        assert b"sub-1,A,2.5" in archive.read("derivatives/group/analysis_table.csv")
        assert not any(b"@example.invalid" in archive.read(name) for name in archive.namelist())


@pytest.mark.parametrize("method", ["linear", "joint_ols"])
def test_constant_short_channels_do_not_trigger_a_regression_citation(tmp_path, method):
    import mne
    import numpy as np

    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

    info = mne.create_info(["S1_D1 hbo", "S1_D1 hbr", "S2_D2 hbo", "S2_D2 hbr"], 10.0, ["hbo", "hbr"] * 2)
    for i, ch in enumerate(info["chs"]):
        ch["loc"][3:6] = [0, 0, 0]
        ch["loc"][6:9] = [.008 if i < 2 else .03, 0, 0]
    data = np.vstack([np.ones(50), np.zeros(50), np.arange(50), np.sin(np.arange(50))])
    raw = mne.io.RawArray(data, info, verbose=False)
    adapter = MneNirsAdapter()
    params = dict(method=method, require_short_channels=False)
    value = adapter.apply_short_channel_regression(raw, **params)
    details = method_details(adapter, 0, "short_channel_regression", value, params)
    assert not details["applied"] and details["n_usable_short"] == 0
    runs = [RunExecutionResult(run_id="one", status="completed", atom_results=[_result("short", **details)])]
    dag = {"atoms": [{"atom_id": "short", "operation": "short_channel_regression"}]}
    report = tmp_path / "methods.txt"
    write_execution_methods(report, dag, runs, [], None, "test")
    assert "no usable short-channel signals" in report.read_text() and "Gagnon" not in report.read_text()


def test_only_fitted_channels_and_nonempty_regions_are_reported(tmp_path):
    from types import SimpleNamespace

    import numpy as np

    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

    adapter = MneNirsAdapter()
    data = np.vstack((np.sin(np.arange(40)), np.cos(np.arange(40))))
    data[1, 5] = np.nan
    raw = SimpleNamespace(get_data=lambda: data, info={"sfreq": 1.0}, ch_names=["a", "b"])
    design = {"design_matrix": np.column_stack([np.arange(40), np.ones(40)]), "conditions": ["task"],
              "regressor_names": ["task", "constant"]}
    result = adapter.fit_first_level_glm(raw, design, nonfinite_policy="drop_channels")
    glm = method_details(adapter, 0, "first_level_glm", result, {})
    assert glm["nonfinite_channels"] == 1 and glm["included_channels"] == 1
    for mapping in ({"empty": [2]}, {"empty": [2], "motor": [0]}):
        roi = adapter.roi_output({"channels": [{"channel_idx": 0, "task_beta": 0.1}]}, roi_mapping=mapping,
                                 atlas="custom")
        settings = method_details(adapter, 0, "roi_output", roi, {})
        assert settings["empty_regions"] == 1
        dag = {"atoms": [{"atom_id": "glm", "operation": "first_level_glm"},
                         {"atom_id": "roi", "operation": "roi_output"}]}
        run = RunExecutionResult(run_id="one", status="completed",
                                 atom_results=[_result("glm", **glm), _result("roi", **settings)])
        report = tmp_path / "methods.txt"
        write_execution_methods(report, dag, [run], [], None, "test")
        text = report.read_text()
        assert "fitted to 1 of 2 channels" in text and "1 channel with nonfinite samples" in text
        assert ("no region with an estimable mean" if len(mapping) == 1 else "1 of 2 regions") in text


def test_processed_counts_separate_availability_eligibility_and_qc():
    from fnirs_flow.reporting.processed_methods import processed_methods

    available = dict(discovery_status="available", analysis_included=True, event_primary_eligible=True)
    runs = [available, dict(available, analysis_included=False), dict(available, event_primary_eligible=False),
            dict(available, discovery_status="missing")]
    result = dict(calculation_status="success", solver_effective="ols", chromophore="hbo",
                  model_id="glm", contrast_id="A", statistic_type="t", weights_json=[1])
    for passed in range(3):
        entries = [dict(result, qc_status="pass" if i < passed else "fail") for i in range(2)]
        rows = dict(runs=runs, provenance=[], events=[], designs=[], estimates=entries, contrasts=entries)
        text = processed_methods({"fnirs_flow_version": "test"}, rows, {})
        assert "3 recordings" in text and "4 selected" in text and "1 was missing" in text
        assert "2 available recordings were excluded" in text
        for label in ("coefficient", "contrast"):
            assert f"2 calculated {label} estimates, {passed} passed quality control" in text
