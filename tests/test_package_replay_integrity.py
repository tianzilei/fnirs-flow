"""Import and replay must preserve record identity across every package index."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from fnirs_flow.exporters import package_importer as imp
from fnirs_flow.exporters.package_exporter import _portable_data_manifest
from tests.test_package_scientific_paths import CONTENT, OLD, SHORT


def archive(tmp_path, **members):
    source = tmp_path / "input.zip"
    with ZipFile(source, "w") as z:
        for name, obj in members.items():
            z.writestr(name + ".json", json.dumps(obj))
    return source


def get(root, name):
    return json.loads((root / (name + ".json")).read_bytes())


def test_import_lease_and_destination_contract(tmp_path, monkeypatch):
    package = archive(tmp_path, plan={})
    with pytest.raises(ValueError, match="directory"):
        imp.import_package(package, package)
    out = tmp_path / "out"
    out.mkdir()
    (out / "plan.json").symlink_to(package)
    with pytest.raises(ValueError, match="symlink"):
        imp.import_package(package, out)
    monkeypatch.setattr(imp, "try_open_file_lock", lambda path: None)
    with pytest.raises(ValueError, match="Another import"):
        imp.import_package(package, out)


@pytest.mark.parametrize("previous", [False, True])
def test_atomic_publication_error_keeps_original(tmp_path, monkeypatch, previous):
    package = archive(tmp_path, plan={"name": "new"})
    target = tmp_path / "output"
    if previous:
        target.mkdir()
        (target / "plan.json").write_text('{"name":"old"}')
    replace = imp.os.replace

    def publish(src, dst):
        if Path(src).name == "output" and Path(dst) == target:
            raise OSError("publication failed")
        return replace(src, dst)

    monkeypatch.setattr(imp.os, "replace", publish)
    with pytest.raises(OSError, match="publication"):
        imp.import_package(package, target)
    assert target.exists() == previous
    if previous:
        assert get(target, "plan")["name"] == "old"


def test_nonproject_can_keep_notes_but_imported_results_do_not_merge(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    (folder / "notes.txt").write_text("original")
    first = imp.import_package(archive(tmp_path, plan=dict(name="one")), folder)
    assert "previous_output_dir" not in first and (folder / "notes.txt").is_file()
    second = imp.import_package(archive(tmp_path, plan=dict(name="two")), folder)
    prior = Path(second["previous_output_dir"])
    assert get(prior, "plan")["name"] == "one" and get(folder, "plan")["name"] == "two"
    assert not (folder / "notes.txt").exists() and (prior / "notes.txt").read_text() == "original"


@pytest.mark.parametrize(
    "attempt,expected",
    [
        ({}, None),
        (dict(attempt_id="a", result={"attempt_id": "b"}), None),
        (dict(attempt_id="a", result={"attempt_id": "a", "runs": {}}), []),
        (dict(attempt_id="a", result={"attempt_id": "a", "runs": [dict(run_id="r"), None]}), ["r"]),
    ],
)
def test_import_records_are_evidence_only(tmp_path, attempt, expected):
    package = archive(tmp_path, action_attempt=attempt)
    out = tmp_path / "out"
    result = imp.import_package(package, out, relink_data=True, data_root=tmp_path)
    assert not result["relinked"]
    meta = get(out, "import_metadata")
    assert meta.get("execution", {}).get("record_ids") == expected
    assert imp.trust_atom(out, "a") == {"error": "plan.json not found"}
    assert not imp.fork_package(out, tmp_path / "copy", True)["read_only"]


@pytest.mark.parametrize("project_layout", [False, True])
def test_explicit_trust_applies_consistently_across_indexes(tmp_path, project_layout):
    atoms = [dict(atom_id="known", operation="bandpass_filter"), dict(atom_id="unknown", operation="external_op")]
    package = archive(
        tmp_path,
        plan=dict(method_atoms=atoms, output_atoms=None),
        flow=dict(nodes=atoms),
        execution_dag=dict(atoms=atoms),
        method_atom_manifest=dict(atoms=atoms),
    )
    out = tmp_path / "import"
    assert imp.import_package(package, out, project_layout=project_layout)["quarantined_atoms"] == ["unknown"]
    target = tmp_path / "fork"
    assert imp.fork_package(out, tmp_path / "closed")["read_only"]
    with pytest.raises(ValueError, match="exists"):
        imp.fork_package(out, tmp_path / "closed")
    assert imp.fork_package(out, target, True)["unforked"]
    root = target / "compiled" if project_layout else target
    assert get(root, "plan")["method_atoms"][1]["security_status"] == "quarantined"
    assert "error" in imp.trust_atom(root, "missing")
    trusted = imp.trust_atom(root, "unknown")
    assert trusted["status"] == "trusted"
    for file, key in [
        ("plan", "method_atoms"),
        ("execution_dag", "atoms"),
        ("flow", "nodes"),
        ("method_atom_manifest", "atoms"),
    ]:
        records = get(root, file)[key]
        assert records[1]["security_status"] == "trusted" and "security_status" not in records[0]
    assert not get(target, "import_metadata")["quarantined_atoms"]
    assert get(out, "import_metadata")["quarantined_atoms"] == ["unknown"]


def test_legacy_ids_and_unknown_operation_in_another_index(tmp_path):
    item = dict(id="shared", operation="bandpass_filter")
    package = archive(
        tmp_path, plan=dict(method_atoms=[item]), flow=dict(nodes=[dict(id="shared", operation="custom")])
    )
    root = tmp_path / "out"
    imp.import_package(package, root)
    assert get(root, "plan")["method_atoms"][0]["security_status"] == "quarantined"
    copy = tmp_path / "editable"
    imp.fork_package(root, copy, True)
    assert get(copy, "plan")["method_atoms"][0]["security_status"] == "quarantined"
    assert imp.trust_atom(copy, "shared")["status"] == "trusted"
    assert get(copy, "flow")["nodes"][0]["security_status"] == "trusted"


def test_minimal_fork_and_plan_without_other_indexes(tmp_path):
    root = tmp_path / "origin"
    root.mkdir()
    (root / "plan.json").write_text(json.dumps(dict(method_atoms=[None, dict(atom_id="x")])))
    clone = tmp_path / "copy"
    imp.fork_package(root, clone, True)
    assert imp.trust_atom(clone, "x")["status"] == "trusted"
    assert get(clone, "plan")["method_atoms"][1]["security_status"] == "trusted"


@pytest.mark.parametrize("indexed", [True, False])
def test_legacy_translation_does_not_discard_unindexed_receipts(tmp_path, indexed):
    source = tmp_path / "input.zip"
    with ZipFile(source, "w") as z:
        z.writestr(OLD, CONTENT)
        z.writestr("execution_summary.json", json.dumps(dict(relative_path=OLD)))
        z.writestr("provenance_log.json", "[]")
        if indexed:
            z.writestr("manifest.json", '{"files":{}}')
    root = tmp_path / "out"
    imp.import_package(source, root)
    assert get(root, "execution_summary")["relative_path"] == SHORT
    assert (root / SHORT).read_bytes() == CONTENT
    assert get(root, "provenance_log") == []


def test_rebind_input_and_mask_with_distinct_digests(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    with pytest.raises(FileNotFoundError):
        imp.relink_package_data(tmp_path, data)
    (data / "sample.txt").write_bytes(b"signal")
    record = dict(
        signal_uri="external-data://ds/sub/sample.txt",
        input_sha256=hashlib.sha256(b"signal").hexdigest(),
        fnirs_record_id="sub",
        artifact_mask_uri="external-data://ds/sub/mask.csv",
        artifact_mask_sha256=hashlib.sha256(b"mask").hexdigest(),
    )
    manifest = dict(data_branch="vendor_processed_hb", dataset_id="ds", runs=[record])
    file = tmp_path / "data_manifest.json"
    original = json.dumps(manifest)
    file.write_text(original)
    assert imp.relink_package_data(tmp_path, data)["missing_paths"] == [str(data.resolve() / "sub/mask.csv")]
    (data / "mask.csv").write_bytes(b"wrong")
    with pytest.raises(ValueError, match="SHA-256"):
        imp.relink_package_data(tmp_path, data)
    assert file.read_text() == original
    (data / "mask.csv").write_bytes(b"mask")
    assert not imp.relink_package_data(tmp_path, data, persist_binding=False)["missing_paths"]
    run = get(tmp_path, "data_manifest")["runs"][0]
    assert (
        run["signal_uri"] == "external-data://ds/sample.txt"
        and run["artifact_mask_uri"] == "external-data://ds/mask.csv"
    )
    (tmp_path / "plan.json").write_text("{}")
    file.write_text(json.dumps({**manifest, "local_root": str(data)}))
    with pytest.raises(ValueError, match="task or run"):
        imp.rerun_package(tmp_path, task_labels=["task"])


def test_unverified_basename_does_not_select_another_subject(tmp_path):
    record = dict(signal_uri="external-data://ds/sub01/trial.txt")
    (tmp_path / "trial.txt").write_bytes(b"sub02")
    result = imp._relink_manifest(dict(data_branch="vendor_processed_hb", runs=[record]), tmp_path)
    assert result["missing_paths"] == [str(tmp_path.resolve() / "sub01/trial.txt")]


@pytest.mark.parametrize(
    "run",
    [
        {},
        dict(path="external-data://ds/../bad"),
        dict(events_path="external-data://ds/../bad", relative_path="run.snirf"),
        dict(relative_path="run.snirf", size_bytes=10),
    ],
)
def test_no_missing_or_mismatched_run_can_be_bound(tmp_path, run):
    (tmp_path / "run.snirf").write_bytes(b"xx")
    source = tmp_path / "data_manifest.json"
    original = json.dumps(dict(subject_session_runs=[run]))
    source.write_text(original)
    with pytest.raises(ValueError):
        imp.relink_package_data(tmp_path, tmp_path)
    assert source.read_text() == original and not (tmp_path / "uri_bindings.json").exists()


def test_relink_regular_inputs_and_inventory(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    manifest = dict(
        dataset_id="ds",
        local_root="/old",
        files=[dict(path="/old/info.csv"), {}],
        subject_session_runs=[dict(path="/old/run.snirf", events_path="/old/onsets.tsv")],
        metadata_tables=[dict(path="info.csv"), {}],
    )
    portable = _portable_data_manifest(manifest)
    assert not portable["local_root"] and portable["requires_data_binding"]
    assert portable["subject_session_runs"][0]["events_uri"] == "external-data://ds/onsets.tsv"
    assert manifest["files"][0]["path"] == "/old/info.csv"
    assert _portable_data_manifest(dict(files=[dict(path="/unknown")]))["files"][0].get("uri") is None
    package = archive(tmp_path, data_manifest=portable, plan={})
    with pytest.raises(ValueError, match="directory"):
        imp.import_package(package, tmp_path / "out", True, data / "bad")
    with pytest.raises(ValueError, match="Missing package input"):
        imp.import_package(package, tmp_path / "out", True, data)
    for name in ["run.snirf", "onsets.tsv", "info.csv"]:
        (data / name).touch()
    assert not imp._relink_manifest(manifest, data)["missing_paths"]
    assert manifest["files"][0]["uri"] == manifest["metadata_tables"][0]["uri"] == "external-data://ds/info.csv"
    out = tmp_path / "out"
    assert imp.import_package(package, out, True, data)["relinked"]
    assert get(out, "data_manifest")["subject_session_runs"][0]["path"] == "external-data://ds/run.snirf"


def test_link_outside_binding_and_flattened_processed_export(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    private = tmp_path / "run.nirs"
    private.write_bytes(b"signal")
    (root / private.name).symlink_to(private)
    run = dict(relative_path=private.name)
    with pytest.raises(ValueError, match="outside"):
        imp._relink_manifest(dict(subject_session_runs=[run]), root)
    (root / "signal.txt").write_bytes(b"signal")
    legacy = dict(signal_uri="/previous/record/signal.txt", input_sha256=hashlib.sha256(b"signal").hexdigest())
    manifest = dict(data_branch="vendor_processed_hb", runs=[legacy])
    assert not imp._relink_manifest(manifest, root)["missing_paths"]
    assert legacy["signal_uri"] == "external-data://vendor-processed-hb/signal.txt"


def test_compiled_trust_from_project_directory_and_replay_requirements(tmp_path):
    root = tmp_path / "compiled"
    root.mkdir()
    with pytest.raises(FileNotFoundError, match="plan"):
        imp.rerun_package(root)
    write_plan = {"method_atoms": [{"atom_id": "x"}]}
    (root / "plan.json").write_text(json.dumps(write_plan))
    with pytest.raises(FileNotFoundError, match="manifest"):
        imp.rerun_package(root)
    (root / "data_manifest.json").write_text("{}")
    with pytest.raises(ValueError, match="binding"):
        imp.rerun_package(root)
    (root / "data_manifest.json").write_text(json.dumps(dict(local_root=str(tmp_path))))
    (root / "import_metadata.json").write_text(json.dumps(dict(quarantined_atoms=["x"])))
    with pytest.raises(ValueError, match="quarantined"):
        imp.rerun_package(root)
    assert imp.trust_atom(tmp_path, "x")["status"] == "trusted"
    assert get(root, "plan")["method_atoms"][0]["security_status"] == "trusted"


def test_replay_of_compiled_folder_respects_project_quarantine(tmp_path):
    source = archive(tmp_path, plan=dict(method_atoms=[dict(atom_id="a", operation="custom")]), data_manifest={})
    out = tmp_path / "out"
    imp.import_package(source, out, project_layout=True)
    root = out / "compiled"
    (root / "data_manifest.json").write_text(json.dumps(dict(local_root=str(tmp_path))))
    with pytest.raises(ValueError, match="quarantined"):
        imp.rerun_package(root)
    assert imp.trust_atom(out, "a")["status"] == "trusted"
    assert not get(out, "import_metadata")["quarantined_atoms"]
