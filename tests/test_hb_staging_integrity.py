import json
from hashlib import sha256

import pytest
from pydantic import BaseModel

from fnirs_flow.data.processed_hb_staging import _INPUTS
from fnirs_flow.data.processed_hb_staging import stage_processed_hb_inputs as stage
from fnirs_flow.execution import processed_hb_pipeline as pipeline
from fnirs_flow.execution.processed_hb_inputs import read_record_window_config as read
from fnirs_flow.execution.processed_hb_outputs import object_dict
from tests.test_processed_hb_windows import _project


def test_binding_and_cohort_staging(tmp_path):
    compiled = tmp_path / "compiled"
    with pytest.raises(ValueError, match="Missing frozen"):
        stage(tmp_path, compiled)
    root = tmp_path / "data"
    root.mkdir()
    (root / "s").write_bytes(b"signal")
    (root / "mask").write_bytes(b"mask")
    (root / "sub").mkdir()
    (root / "sub" / "w").write_bytes(b"{}")
    local = tmp_path / "design.json"
    local.write_text('{"window":"baseline"}')
    (tmp_path / _INPUTS[0]).write_text(
        f"fnirs_record_id,fnirs_signal_uri,artifact_mask_uri\nr,external-data://old/s,{root}/mask\nq,s,missing\n"
    )
    (tmp_path / _INPUTS[1]).write_text(
        f"fnirs_record_id,fnirs_signal_path,window_set_uri,artifact_mask_uri\nr,{root}/s,design.json,\nq,s,absent.json,\n"
    )
    for name in _INPUTS[2:]:
        (tmp_path / name).write_text("id\n1\n")
    a, b = stage(tmp_path, compiled, root).runs
    assert a.input_sha256 == sha256(b"signal").hexdigest()
    assert a.window_set_uri == f"frozen_inputs/windows/{a.window_set_sha256}.json"
    assert read(a.window_set_uri, a.window_set_sha256, compiled)[0] == local.read_bytes()
    assert b.window_set_uri == "external-data://vendor-processed-hb/absent.json"
    assert read("external-data://old/sub/w", "", compiled, root)[0] == b"{}"
    assert read("sub/w", "", compiled, root)[0] == b"{}"
    with pytest.raises(FileNotFoundError):
        read("frozen_inputs/windows/../../design.json", "", compiled)
    assert a.artifact_mask_uri.endswith("/mask")
    assert a.artifact_mask_sha256 == sha256(b"mask").hexdigest()
    assert b.artifact_mask_uri.endswith("/missing") and not b.artifact_mask_sha256
    local.write_text(json.dumps({"file": "/Users/private/data.txt"}))
    with pytest.raises(ValueError, match="portable"):
        stage(tmp_path, compiled, root)
    assert read(a.window_set_uri, a.window_set_sha256, compiled)[0] != local.read_bytes()


def test_known_window_identity_prevents_basename_substitution(tmp_path, monkeypatch):
    root = tmp_path / "dataset"
    root.mkdir()
    (root / "design.json").write_bytes(b"right")
    (tmp_path / "design.json").write_bytes(b"wrong")
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    monkeypatch.chdir(tmp_path)
    digest = sha256(b"right").hexdigest()
    assert read("design.json", digest, compiled, root) == (b"right", digest)
    with pytest.raises(ValueError, match="mismatch"):
        read("design.json", "0" * 64, compiled, root)


def test_publish_rejects_link_before_overwriting_files(tmp_path):
    target = tmp_path / "target"
    stage = tmp_path / "stage"
    for d in (target, stage):
        d.mkdir()
        (d / "analysis_manifest.json").write_text("{}")
    link = target / "design_matrices"
    link.symlink_to(tmp_path, target_is_directory=True)
    (stage / "design_matrices").mkdir()
    (stage / "design_matrices" / "matrix").write_text("bad")
    with pytest.raises(ValueError, match="link"):
        pipeline._publish_files(stage, target)
    assert not (tmp_path / "matrix").exists()
    (stage / "design_matrices" / "matrix").unlink()
    (stage / "design_matrices").rmdir()
    (target / "analysis_manifest.json").write_text(
        json.dumps({"output_artifact_sha256": {"design_matrices/matrix": "stale"}})
    )
    with pytest.raises(ValueError, match="link"):
        pipeline._publish_files(stage, target)


def test_parser_warnings_and_missing_total_preserve_actual_inputs(tmp_path):
    _project(tmp_path, [(20, 30)])
    compiled = tmp_path / "compiled"
    signal = tmp_path / "signal.txt"
    lines = signal.read_text().splitlines()
    lines[0] = "Points=339"
    for i in range(2, len(lines)):
        lines[i] = "\t".join(v for k, v in enumerate(lines[i].split("\t")) if k not in (6, 9))
    signal.write_text("\n".join(lines))
    file = compiled / "data_manifest.json"
    data = json.loads(file.read_text())
    run = data["runs"][0]
    assert run["artifact_mask_sha256"] == sha256((tmp_path / "mask.csv").read_bytes()).hexdigest()
    run["input_sha256"] = sha256(signal.read_bytes()).hexdigest()
    file.write_text(json.dumps(data))
    result = pipeline.run_processed_hb(compiled, tmp_path)
    from pathlib import Path

    root = Path(result["derivatives"])
    assert result["successful_record_pairs"] == 1
    assert "HEADER_POINT_COUNT_MISMATCH" in (root / "exclusion_manifest.csv").read_text()
    assert "unavailable" in (root / "input_provenance.csv").read_text()


def test_design_write_failure_after_parse_has_only_one_provenance_row(tmp_path, monkeypatch):
    _project(tmp_path, [(20, 30)])

    def failed(*args):
        raise OSError("DESIGN_WRITE_FAILED")

    monkeypatch.setattr(pipeline, "write_design_matrix", failed)
    result = pipeline.run_processed_hb(tmp_path / "compiled", tmp_path)
    from pathlib import Path

    root = Path(result["derivatives"])
    assert result["successful_record_pairs"] == 0
    assert len((root / "input_provenance.csv").read_text().splitlines()) == 2
    assert "DESIGN_WRITE_FAILED" in (root / "exclusion_manifest.csv").read_text()


def test_model_or_mapping_output():
    class Event(BaseModel):
        onset: float

    assert object_dict(Event(onset=3)) == object_dict({"onset": 3})


def test_stages_existing_and_new_window_hashes_without_cohort_leakage(tmp_path):
    compiled = tmp_path / "compiled"
    content = b'{"windows":[]}'
    digest = sha256(content).hexdigest()
    (tmp_path / "window.json").write_bytes(content)
    (tmp_path / _INPUTS[0]).write_text("fnirs_record_id,fnirs_signal_path\na,a.txt\nb,\n")
    (tmp_path / _INPUTS[1]).write_text(
        f"fnirs_record_id,window_set_path,window_set_sha256\na,window.json,{digest}\nb,missing.json,\n"
    )
    for name in _INPUTS[2:]:
        (tmp_path / name).write_text("id\n1\n")
    a, b = stage(tmp_path, compiled).runs
    assert a.window_set_sha256 == digest and a.window_set_uri.endswith(digest + ".json")
    assert not b.window_set_sha256 and b.window_set_uri.endswith("/missing.json")


def test_run_without_window_inputs_does_not_freeze_old_features(tmp_path):
    from pathlib import Path

    result, features, _ = _project(tmp_path, ["empty"])
    assert features
    compiled = tmp_path / "compiled"
    preset = compiled / "processed_hb_preset.json"
    data = json.loads(preset.read_text())
    del data["windows"]
    preset.write_text(json.dumps(data))
    result = pipeline.run_processed_hb(compiled, tmp_path)
    root = Path(result["derivatives"])
    assert not (root / "processed_hb_window_features" / "channel_window_features.csv.gz").exists()
    assert result["successful_record_pairs"] == 1
