"""Regression coverage for scientific results on short-path filesystems."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from zipfile import ZipFile

import pytest

from fnirs_flow.execution.artifact_writer import publish_scientific_document, write_scientific_result
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.exporters.package_importer import import_package
from fnirs_flow.exporters.package_verifier import verify_package
from fnirs_flow.infrastructure.scientific_paths import compact_scientific_paths

RECORD = "sub-02_task-tapping"
ROOT = f"derivatives/scientific/{RECORD}"
CONTENT = b'{"atom_id":"a","result":1}'
DIGEST = sha256(CONTENT).hexdigest()
OLD = f"{ROOT}/f99f5ba2a976bce2-{DIGEST}_result.json"
SHORT = f"{ROOT}/{DIGEST[:16]}_result.json"


def test_windows_staging_path_and_prefix_collision():
    digest = "9e124d419cd46095ece53d4f68c421af307ba5fb02533e43d2c5b8c956a6c107"
    source = f"{ROOT}/f99f5ba2a976bce2-{digest}_result.json"
    short = compact_scientific_paths([source])[source]
    assert short == f"{ROOT}/9e124d419cd46095_result.json"
    base = PureWindowsPath(
        r"C:\Users\Researcher\Documents\fnirs-flow\projects\5cbdca48f878\workspace"
        r"\outputs\attempts\attempt-20261212T044439673948-1788074f\results"
    )
    assert len(str(base / short)) < 260 <= len(str(base / source))
    assert len(short) == 71
    other = f"{ROOT}/{'a' * 16}-{digest[:16]}{'b' * 48}_result.json"
    names = [source, other, short.upper()]
    mapping = compact_scientific_paths(names)
    assert mapping == compact_scientific_paths(reversed(names))
    assert len({name.casefold() for name in (*mapping.values(), short)}) == 3


def test_new_result_names_preserve_full_identity_and_existing_bytes(tmp_path):
    def emit(root: Path):
        return write_scientific_result({"v": 1}, {"atom_id": "model"}, root / RECORD, root, "stats")

    first = emit(tmp_path / "first")
    digest = first["checksum"]
    assert first["relative_path"] == f"{ROOT}/{digest[:16]}_result.json"
    assert first["artifact_id"].endswith(digest)
    existing = tmp_path / first["relative_path"]
    existing.parent.mkdir(parents=True)
    existing.write_text("different result")
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(emit, [tmp_path] * 8))
    assert existing.read_text() == "different result"
    assert {r["relative_path"] for r in records} == {f"{ROOT}/{digest[:20]}_result.json"}
    assert sha256((tmp_path / records[0]["relative_path"]).read_bytes()).hexdigest() == digest


def test_document_on_filesystem_without_hard_links(tmp_path, monkeypatch):
    def unsupported(*args):
        raise OSError("no links")

    monkeypatch.setattr("fnirs_flow.execution.artifact_writer.os.link", unsupported)
    document = tmp_path / "report.md"
    document.write_bytes(b"report")
    expected = f"{ROOT}/documents/{sha256(b'report').hexdigest()[:16]}-report.md"
    for _ in range(2):
        assert publish_scientific_document(document, RECORD, tmp_path) == tmp_path / expected
    assert (tmp_path / expected).read_bytes() == b"report"


def _legacy_files() -> dict[str, bytes]:
    files = {name: b"{}" for name in (
        "plan.json", "execution_dag.json", "adapter_manifest.json", "risk_register.json",
        "reproducibility_manifest.json",
    )}
    files[OLD] = CONTENT
    uri = f"project://outputs/{OLD}"
    files["artifact_manifest.json"] = json.dumps({"artifacts": [{"uri": uri, "sha256": DIGEST}]}).encode()
    files["execution_summary.json"] = json.dumps({"relative_path": OLD.replace("/", "\\")}).encode()
    files["provenance_log.json"] = json.dumps([{"uri": f"project://outputs/attempts/a/results/{OLD}"}]).encode()
    return files


def test_legacy_zip_verified_before_compact_extraction(tmp_path):
    files = _legacy_files()
    files["history/attempts.jsonl"] = b'{"relative_path":"' + OLD.encode() + b'"}\n'
    manifest = {
        "profile": "reproducibility_package", "schema_version": "1.0.0",
        "files": {name: {"sha256": sha256(data).hexdigest()} for name, data in files.items()},
    }
    manifest["files"]["manifest.json"] = {"sha256": ""}
    files["manifest.json"] = json.dumps(manifest).encode()
    original = tmp_path / "original.zip"
    with ZipFile(original, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    assert verify_package(original).valid
    original_hash = sha256(original.read_bytes()).hexdigest()
    root = tmp_path / "imported"
    extracted = import_package(original, root)["extracted_files"]
    assert SHORT in extracted and OLD not in extracted
    assert (root / SHORT).read_bytes() == CONTENT
    assert sha256(original.read_bytes()).hexdigest() == original_hash
    index = json.loads((root / "manifest.json").read_bytes())
    assert index["scientific_paths"] == {OLD: SHORT}
    assert json.loads((root / "history/attempts.jsonl").read_bytes())["relative_path"] == SHORT
    for name, entry in index["files"].items():
        if name != "manifest.json":
            assert sha256((root / name).read_bytes()).hexdigest() == entry["sha256"]

    bad = tmp_path / "bad.zip"
    with ZipFile(bad, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, b"{}" if name == OLD else data)
    with pytest.raises(ValueError, match="Checksum mismatch"):
        import_package(bad, root)
    assert (root / SHORT).read_bytes() == CONTENT


def test_legacy_export_updates_references_and_honors_both_exclusion_names(tmp_path):
    root = tmp_path / "source"
    for name, data in _legacy_files().items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    package = export_package(root, tmp_path / "short.zip", attempt_history=[{"relative_path": OLD}])
    assert verify_package(package).valid
    with ZipFile(package) as archive:
        assert OLD not in archive.namelist()
        assert archive.read(SHORT) == CONTENT
        assert json.loads(archive.read("execution_summary.json"))["relative_path"] == SHORT
        assert json.loads(archive.read("history/attempts.jsonl"))["relative_path"] == SHORT
        assert json.loads(archive.read("provenance_log.json"))[0]["uri"] == f"project://outputs/attempts/a/results/{SHORT}"
        assert json.loads(archive.read("artifact_manifest.json"))["artifacts"] == [
            {"uri": f"project://outputs/{SHORT}", "sha256": DIGEST},
        ]
    assert (root / OLD).read_bytes() == CONTENT
    for exclusion in (OLD, Path(SHORT).name):
        package = export_package(root, tmp_path / "excluded.zip", exclude_members=[exclusion])
        assert verify_package(package).valid
        with ZipFile(package) as archive:
            assert SHORT not in archive.namelist()
            assert json.loads(archive.read("manifest.json"))["excluded_members"][0]["name"] == SHORT
