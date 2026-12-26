"""Use real ZIP records to compare declared, verified and imported evidence."""

import hashlib
import json
import stat
from io import BytesIO
from zipfile import ZipFile, ZipInfo

import pytest

from fnirs_flow.execution.method_files import PROCESSED_METHODS_FILE
from fnirs_flow.exporters import package_importer as imp
from fnirs_flow.exporters import package_policy as policy
from fnirs_flow.exporters import package_verifier as verify


def pack(tmp_path, payload=None, **updates):
    package = tmp_path / "data.zip"
    if payload is None:
        payload = {"plan.json": b"{}", "execution_dag.json": b"{}", "risk_register.json": b"{}"}
    index = {name: {"sha256": hashlib.sha256(data).hexdigest()} for name, data in payload.items()}
    index["manifest.json"] = {"sha256": ""}
    manifest = dict(schema_version="1.0", profile="submission_package", files=index)
    manifest.update(updates)
    with ZipFile(package, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
        for name, data in payload.items():
            z.writestr(name, data)
    return package


def test_command_diagnostics_and_integrity(tmp_path, capsys):
    package = pack(tmp_path)
    assert verify.verify_and_print(package) == 0
    report = capsys.readouterr().out
    assert "PASS" in report and "submission_package" in report and "Schema Version: 1.0" in report
    assert imp.check_package_integrity(package)["valid"]
    package = pack(tmp_path, {"plan.json": b"{}"}, schema_version="")
    with ZipFile(package, "a") as z:
        z.writestr("execution_dag.json", b"{}")
    assert verify.verify_and_print(package) == 1
    report = capsys.readouterr().out
    assert "MISSING] risk_register.json" in report and "WARNING]" in report and "schema_version" in report
    assert not imp.check_package_integrity(package)["valid"]
    invalid = package.rename(tmp_path / "data.bin")
    assert ".zip" in verify.verify_package(invalid).errors[0]


def test_mismatch_breaks_all_integrity_checks(tmp_path, capsys):
    bad = {"manifest.json": {"sha256": ""}, "plan.json": {"sha256": "a" * 64}}
    source = pack(tmp_path, profile="", files=bad)
    assert verify.verify_and_print(source) == 1
    assert "CHECKSUM] plan.json" in capsys.readouterr().out
    with pytest.raises(ValueError, match="Checksum mismatch"):
        imp.import_package(source, tmp_path / "out")
    assert not imp.check_package_integrity(source)["valid"]


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("size_policy", [], "size_policy"),
        ("files", [], "files field"),
        ("files", {"plan.json": []}, "must be an object"),
        ("files", {"absent.txt": {}}, "missing file"),
    ],
)
def test_import_invalid_manifest_fields(tmp_path, field, value, message):
    package = pack(tmp_path, **{field: value})
    with pytest.raises(ValueError, match=message):
        imp.import_package(package, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert not verify.verify_package(package).valid


@pytest.mark.parametrize(
    "change", ["absent_digest", "undeclared", "absent_extra", "bad_profile", "excluded_but_present"]
)
def test_validity_requires_complete_file_evidence(tmp_path, change):
    digest = hashlib.sha256(b"{}").hexdigest()
    index = {name: dict(sha256=digest) for name in ["plan.json", "execution_dag.json", "risk_register.json"]}
    index["manifest.json"] = {"sha256": ""}
    options = {}
    if change == "absent_digest":
        index["plan.json"] = {}
    if change == "undeclared":
        del index["execution_dag.json"]
    if change == "absent_extra":
        index["derivatives/results.csv"] = {"sha256": digest}
    if change == "bad_profile":
        options["profile"] = "typo"
    if change == "excluded_but_present":
        options["excluded_members"] = [{"name": "plan.json"}]
    result = verify.verify_package(pack(tmp_path, files=index, **options))
    assert not result.valid and (result.errors or result.missing_files or result.checksum_mismatches)


def test_explicitly_excluded_processed_methods(tmp_path):
    summary = dict(data_branch="vendor_processed_hb", methods=dict(status="published", sha256="a" * 64))
    package = pack(
        tmp_path,
        {"plan.json": b"{}", "execution_summary.json": json.dumps(summary).encode()},
        profile="",
        excluded_members=[dict(name=PROCESSED_METHODS_FILE)],
    )
    assert verify.verify_package(package).valid


@pytest.mark.parametrize(
    "name", ["../other", "/rooted", "C:/run.csv", "._plan.json", "bad\\name", "../nested/", "a/./b", "a//b"]
)
def test_member_location_must_be_unambiguous(tmp_path, name):
    package = pack(tmp_path)
    with ZipFile(package, "a") as z:
        z.writestr(name, b"")
    with pytest.raises(ValueError, match="Unsafe zip entry"):
        imp.import_package(package, tmp_path / "out")
    assert "Unsafe zip entry" in verify.verify_package(package).errors[0]


@pytest.mark.parametrize("name", ["file", "folder/"])
def test_links_are_never_extracted(tmp_path, name):
    source = pack(tmp_path)
    with ZipFile(source, "a") as z:
        item = ZipInfo(name)
        item.create_system = 3
        item.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(item, "example")
    assert "Symbolic links" in verify.verify_package(source).errors[0]
    with pytest.raises(ValueError, match="Symbolic links"):
        imp.import_package(source, tmp_path / "out")


def test_directory_and_mixed_case_files(tmp_path):
    package = pack(tmp_path)
    with ZipFile(package, "a") as z:
        z.writestr("extra/", "")
    assert verify.verify_package(package).valid
    assert imp.import_package(package, tmp_path / "out")["read_only"]
    with ZipFile(package, "a") as z:
        z.writestr("PLAN.json", "{}")
    with pytest.raises(ValueError, match="duplicate"):
        imp.import_package(package, tmp_path / "next")
    assert not verify.verify_package(package).valid


def test_limits_before_loading(tmp_path, monkeypatch):
    package = pack(tmp_path)
    for module in [imp, verify]:
        monkeypatch.setattr(module, "ABSOLUTE_MAX_PACKAGE_BYTES", 1)
    assert "absolute limit" in verify.verify_package(package).errors[0]
    with pytest.raises(ValueError, match="absolute limit"):
        imp.import_package(package, tmp_path / "out")
    with ZipFile(package) as z:
        with pytest.raises(ValueError, match="absolute limit"):
            policy.validate_archive_size(z, policy.ABSOLUTE_MAX_PACKAGE_BYTES + 1)
        with monkeypatch.context() as m:
            m.setattr(policy, "MAX_PACKAGE_FILES", 1)
            with pytest.raises(ValueError, match="too many"):
                policy.validate_archive_size(z, 1)
        item = z.getinfo("plan.json")
        item.file_size = policy.ABSOLUTE_MAX_PACKAGE_BYTES + 1
        with pytest.raises(ValueError, match="extracted size"):
            policy.validate_archive_size(z, 1)
        item.file_size = 2
        item.compress_size = 0
        with pytest.raises(ValueError, match="compressed size"):
            policy.validate_archive_size(z, 1)


def test_manifest_bound_checks_untrusted_length(tmp_path, monkeypatch):
    package = pack(tmp_path)
    with ZipFile(package) as z:
        monkeypatch.setattr(policy, "MAX_MANIFEST_BYTES", 16)
        with pytest.raises(ValueError, match="1 MiB"):
            policy.read_package_manifest(z)
        z.getinfo("manifest.json").file_size = 4
        monkeypatch.setattr(z, "open", lambda info: BytesIO(b"x" * 17))
        with pytest.raises(ValueError, match="1 MiB"):
            policy.read_package_manifest(z)


@pytest.mark.parametrize("manifest", ["[]", '{"files":{},"files":{}}', '{"files":{},"size":NaN}'])
def test_index_must_be_an_unambiguous_json_object(tmp_path, manifest):
    source = tmp_path / "invalid.zip"
    with ZipFile(source, "w") as z:
        z.writestr("manifest.json", manifest)
    with pytest.raises(ValueError, match="manifest.json"):
        imp.import_package(source, tmp_path / "out")


def test_quick_check_still_requires_a_runnable_dag(tmp_path):
    package = pack(tmp_path, {"plan.json": b"{}"}, profile="")
    assert verify.verify_package(package).valid
    assert imp.check_package_integrity(package)["issues"] == ["Missing required file: execution_dag.json"]
    package.write_bytes(b"no archive")
    assert not imp.check_package_integrity(package)["valid"]


@pytest.mark.parametrize("exists", [True, False])
def test_results_and_methods_require_matching_receipts(tmp_path, exists):
    from fnirs_flow.execution.method_files import PROCESSED_MANIFEST

    result = "derivatives/exports/sub-01/result.csv"
    files = {
        name: b"{}" for name in policy.required_package_files("reproducibility_package") if name != "manifest.json"
    }
    files["artifact_manifest.json"] = json.dumps(
        dict(artifacts=[dict(uri="external-data://ds/file"), dict(uri="project://outputs/" + result, sha256="a" * 64)])
    ).encode()
    files[PROCESSED_MANIFEST] = json.dumps(dict(output_artifact_sha256={"methods.txt": "a" * 64})).encode()
    files["execution_summary.json"] = json.dumps(
        dict(data_branch="vendor_processed_hb", methods=dict(status="published", sha256="a" * 64))
    ).encode()
    if exists:
        files.update({result: b"record,beta\n01,2", PROCESSED_METHODS_FILE: b"Methods"})
    source = pack(tmp_path, files, profile="reproducibility_package")
    report = verify.verify_package(source)
    assert not report.valid
    assert set(report.checksum_mismatches if exists else report.missing_files) == {result, PROCESSED_METHODS_FILE}
