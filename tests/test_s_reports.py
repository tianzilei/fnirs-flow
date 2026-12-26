"""Reports must describe the evaluated design and the data that actually ran."""

import json
import sys
from hashlib import sha256
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from fnirs_flow.data import discovery
from fnirs_flow.data import group_analysis as group
from fnirs_flow.data.participant_tables import detect_delimiter
from fnirs_flow.data.processed_hb_staging import _stage_table
from fnirs_flow.execution import analysis_methods as methods
from fnirs_flow.execution import artifact_writer as artifacts
from fnirs_flow.execution import group_model
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.execution_reports import write_dependency_provenance
from fnirs_flow.execution.python_atoms import invoke_python_atom
from tests.test_run_outcome_integrity import execute as execute


def test_cancellation_propagates_from_inside_operation(execute):
    with pytest.raises(ExecutionCancelledError, match="interrupted"):
        execute(Mock(side_effect=ExecutionCancelledError("interrupted")))
    before = {k for k in sys.modules if k.startswith("_fnirs_atom_")}
    with pytest.raises(RuntimeError, match="status 7"):
        invoke_python_atom("def run(ctx): raise SystemExit(7)", "run", None)
    assert before == {k for k in sys.modules if k.startswith("_fnirs_atom_")}


def test_no_invented_versions_and_model_defaults(tmp_path, monkeypatch):
    dag = dict(atoms=[dict(backend_id="mne_nirs", atom_id="a", operation="read_run")])
    monkeypatch.setattr(metadata, "version", Mock(side_effect=metadata.PackageNotFoundError("absent")))
    write_dependency_provenance(tmp_path, tmp_path, dag)
    assert json.loads((tmp_path / "environment_manifest.json").read_text())["backend_versions"] == {
        "mne_nirs": "not installed"
    }
    step = methods._step(dict(operation="first_level_glm", parameters=dict(noise_model="legacy")))
    assert step.settings["noise_model"] == "legacy"
    monkeypatch.setattr(methods, "_add_group_settings", Mock(side_effect=OSError("no longer mounted")))
    dest = tmp_path / "methods.txt"
    methods.write_execution_methods(dest, dag, [], [], tmp_path / "group.csv", "attempt")
    assert "could not be read" in dest.read_text()


def test_no_project_uri_for_external_paths_and_cleanup_after_failed_replace(tmp_path, monkeypatch):
    file = tmp_path / "external"
    file.write_bytes(b"sample")
    root = tmp_path / "out"
    root.mkdir()
    record = dict(artifact_id="x", artifact_type="test")
    item = artifacts.path_artifact_summary(file, root, **record)
    run = Obj(artifacts=[])
    artifacts.append_adapter_artifacts(
        run, None, [Obj(**record, path=file, step_id="step", sha256=item["checksum"])], root
    )
    for row in [item, *run.artifacts]:
        assert row["path"] == row["relative_path"] == row["uri"] == ""
        assert row["exists"] and row["checksum"] == sha256(b"sample").hexdigest()
    monkeypatch.setattr(artifacts.os, "link", Mock(side_effect=OSError("unsupported")))
    monkeypatch.setattr(Path, "replace", Mock(side_effect=OSError("disconnected")))
    with pytest.raises(OSError, match="disconnected"):
        artifacts._install_new_file(file, root / "result")
    assert not (root / "result").exists() and file.read_bytes() == b"sample"


def test_fallback_discovery_does_not_claim_missing_files(tmp_path, monkeypatch):
    from fnirs_flow.data.registry import BUILTIN_DATASETS

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setitem(sys.modules, "mne.datasets", None)
    entry = BUILTIN_DATASETS["mne-fnirs-motor"]
    result = discovery._discover_mne_dataset(entry, tmp_path)
    assert not result.files and Path(result.runtime_local_root) == tmp_path / "mne_data" / entry.folder_name
    empty = tmp_path / "empty.dat"
    empty.touch()
    assert detect_delimiter(empty) == ","


def test_unverified_absolute_signal_cannot_be_redirected_by_filename(tmp_path):
    root = tmp_path / "bound"
    root.mkdir()
    signal = root / "signal.txt"
    signal.write_bytes(b"unrelated")
    prior = tmp_path / "old" / signal.name
    table = tmp_path / "fnirs_signal_provenance.csv"

    def bind(digest):
        table.write_text(f"fnirs_record_id,fnirs_signal_path,input_sha256\nr,{prior},{digest}\n")
        _stage_table(table, tmp_path / "results.csv", root)

    for digest in ("", "0" * 64):
        with pytest.raises(ValueError, match="digest"):
            bind(digest)
    bind(sha256(signal.read_bytes()).hexdigest())
    assert "external-data://vendor-processed-hb/signal.txt" in (tmp_path / "results.csv").read_text()


def test_group_model_does_not_report_single_level_or_unrepresentable_slope(tmp_path):
    rows = [
        dict(participant_id=str(i), group="A", roi="M", beta=y * 1e210, x=i * 1e-190)
        for i, y in enumerate([1, 2, 4, 6])
    ]
    group_model.write_group_model_outputs(rows, "group", tmp_path, group_config={"design_type": "two_sample_t"})
    status = json.loads((tmp_path / "group_design_validation.json").read_text())
    assert status["status"] == "blocked" and "two group" in status["error"]
    design = group.build_group_design_matrix(rows, design_type="multiple_regression", covariates=["x"])
    with pytest.raises(ValueError, match="GROUP_GLM_NONFINITE"):
        group.fit_group_glm(design)


@pytest.mark.parametrize(
    "field,value",
    [
        ("random_seed", -0.25),
        ("permutation_count", False),
        ("permutation_chunk_size", 0),
        ("cluster_inference", "false"),
        ("cluster_alpha", 0),
        ("cluster_alpha", float("nan")),
    ],
)
def test_group_settings_do_not_change_on_coercion(tmp_path, field, value):
    rows = [dict(participant_id=str(i), roi="M", beta=y) for i, y in enumerate([1, 2, 4, 6])]
    group_model.write_group_model_outputs(
        rows, "group", tmp_path, group_config={"design_type": "one_sample_t", field: value}
    )
    status = json.loads((tmp_path / "group_design_validation.json").read_text())
    assert status["status"] == "blocked" and field in status["error"]
    assert not (tmp_path / "group_glm_results.csv").exists()
