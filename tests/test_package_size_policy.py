"""Configurable package limits and unchanged archive safety guards."""

from __future__ import annotations

import json
import random
import zipfile

import pytest

from fnirs_flow.cli import main
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.exporters.package_importer import import_package
from fnirs_flow.exporters.package_policy import ABSOLUTE_MAX_PACKAGE_BYTES, SizePolicy
from fnirs_flow.exporters.package_verifier import verify_package

MIB = 1024**2


@pytest.fixture
def output(tmp_path):
    root = tmp_path / "flow"
    root.mkdir()
    for name in (
        "plan.json",
        "execution_dag.json",
        "adapter_manifest.json",
        "risk_register.json",
        "reproducibility_manifest.json",
    ):
        (root / name).write_text("{}", encoding="utf-8")
    return root


@pytest.fixture
def large_output(output):
    derivatives = output / "derivatives"
    derivatives.mkdir()
    for index in range(2):
        (derivatives / f"large_{index}.txt").write_text(random.Random(index).randbytes(3 * MIB).hex(), encoding="utf-8")
    return output


def _manifest(package):
    with zipfile.ZipFile(package) as archive:
        return json.loads(archive.read("manifest.json"))


def _write_archive(path, *, policy=None, payload=b"", compression=zipfile.ZIP_STORED):
    files = {"plan.json": {"sha256": ""}, "manifest.json": {"sha256": ""}, "payload.txt": {"sha256": ""}}
    manifest = {"schema_version": "1.0.0", "files": files}
    if policy is not None:
        manifest["size_policy"] = policy
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        archive.writestr("plan.json", "{}")
        archive.writestr("payload.txt", payload)
        archive.writestr("manifest.json", json.dumps(manifest))
    return path


def _assert_rejected(package, tmp_path, match):
    result = verify_package(package)
    assert not result.valid
    assert any(match in error for error in result.errors), result.errors
    destination = tmp_path / "imported"
    with pytest.raises(ValueError, match=match):
        import_package(package, destination)
    assert not (destination / "plan.json").exists()


def test_default_ten_mib_limit_reports_largest_five_members(large_output, tmp_path):
    package = tmp_path / "too-large.fnirsflow.zip"
    with pytest.raises(ValueError, match="10 MiB") as failure:
        export_package(large_output, package)
    message = str(failure.value)
    assert "Largest 5 members:" in message
    assert "large_0.txt (6291456 bytes)" in message
    assert "large_1.txt (6291456 bytes)" in message
    assert "--max-size-mb" in message
    assert "--exclude-name" in message
    assert not package.exists()


def test_larger_policy_exports_verifies_and_imports(large_output, tmp_path):
    package = export_package(large_output, tmp_path / "large.fnirsflow.zip", max_package_bytes=16 * MIB)
    assert _manifest(package)["size_policy"] == {
        "max_package_bytes": 16 * MIB,
        "max_member_bytes": 8 * MIB,
        "max_uncompressed_bytes": 16 * MIB,
    }
    # The declared policy is preserved in the trusted export, but importing or
    # verifying it is an explicit opt-in because the manifest is untrusted input.
    rejected = verify_package(package)
    assert not rejected.valid
    assert any("local untrusted-package size policy" in error for error in rejected.errors), rejected.errors
    assert any("allow_large_package=True" in error for error in rejected.errors), rejected.errors
    verification = verify_package(package, allow_large_package=True)
    assert verification.valid, verification
    with pytest.raises(ValueError, match="local untrusted-package size policy"):
        import_package(package, tmp_path / "rejected-import")
    imported = import_package(package, tmp_path / "imported", allow_large_package=True)
    assert "derivatives/large_0.txt" in imported["extracted_files"]
    assert (tmp_path / "imported" / "derivatives" / "large_1.txt").stat().st_size == 6 * MIB


@pytest.mark.parametrize("payload_mib", [11, 12])
def test_declared_policy_cannot_raise_local_import_limit(tmp_path, payload_mib):
    """A hostile manifest must not promote its own 32 MiB policy over the 10 MiB default."""
    policy = SizePolicy(32 * MIB, 16 * MIB, 32 * MIB).to_dict()
    package = _write_archive(
        tmp_path / f"hostile-{payload_mib}.fnirsflow.zip",
        policy=policy,
        payload=b"a" * (payload_mib * MIB),
    )

    verification = verify_package(package)
    assert not verification.valid
    assert any("local untrusted-package size policy" in error for error in verification.errors), verification.errors
    destination = tmp_path / "hostile-import"
    with pytest.raises(ValueError, match="local untrusted-package size policy"):
        import_package(package, destination)
    assert not (destination / "payload.txt").exists()

    # Explicit opt-in honors the declared policy, and only then is the archive accepted.
    assert verify_package(package, allow_large_package=True).valid
    imported = import_package(package, destination, allow_large_package=True)
    assert "payload.txt" in imported["extracted_files"]


def test_opt_in_does_not_bypass_absolute_or_structural_guards(tmp_path):
    """allow_large_package only lifts local defaults; absolute/ratio guards still apply."""
    policy = SizePolicy(32 * MIB, 16 * MIB, 32 * MIB).to_dict()
    package = _write_archive(
        tmp_path / "ratio.fnirsflow.zip",
        policy=policy,
        payload=b"a" * (2 * MIB),
        compression=zipfile.ZIP_DEFLATED,
    )
    rejected = verify_package(package, allow_large_package=True)
    assert not rejected.valid
    assert any("compression ratio is too high" in error for error in rejected.errors), rejected.errors

    oversized = SizePolicy().to_dict()
    oversized["max_package_bytes"] = ABSOLUTE_MAX_PACKAGE_BYTES + 1
    absolute = _write_archive(tmp_path / "absolute.fnirsflow.zip", policy=oversized)
    assert not verify_package(absolute, allow_large_package=True).valid


@pytest.mark.parametrize("pattern", ["large_1.txt", "large_?.txt", "derivatives/large_*.txt"])
def test_exclusions_record_names_sizes_and_reasons(large_output, tmp_path, pattern):
    package = export_package(large_output, tmp_path / "excluded.fnirsflow.zip", exclude_members=[pattern])
    manifest = _manifest(package)
    exclusions = manifest["excluded_members"]
    assert exclusions
    with zipfile.ZipFile(package) as archive:
        for excluded in exclusions:
            assert excluded["name"] not in archive.namelist()
            assert excluded["name"] not in manifest["files"]
            assert excluded["size_bytes"] == 6 * MIB
            assert excluded["reason"] == "user_excluded"
    assert verify_package(package).valid


def test_exclusions_precede_tabular_reads(output, tmp_path):
    source = output / "derivatives" / "excluded.csv"
    source.parent.mkdir()
    source.write_bytes(b"\xff\xfe")  # An excluded file must never be parsed.
    package = export_package(output, tmp_path / "excluded.fnirsflow.zip", exclude_members=["excluded.csv"])
    assert _manifest(package)["excluded_members"] == [
        {"name": "derivatives/excluded.csv", "size_bytes": 2, "reason": "user_excluded"},
    ]


def test_member_limit_stays_eight_mib_unless_overridden(output, tmp_path):
    source = output / "derivatives" / "large.txt"
    source.parent.mkdir()
    source.write_text(random.Random(0).randbytes(5 * MIB).hex(), encoding="utf-8")
    package = tmp_path / "member.fnirsflow.zip"
    with pytest.raises(ValueError, match="8 MiB member size limit"):
        export_package(output, package, max_package_bytes=16 * MIB)
    export_package(output, package, max_package_bytes=16 * MIB, max_member_bytes=12 * MIB)
    assert verify_package(package, allow_large_package=True).valid
    assert _manifest(package)["size_policy"]["max_member_bytes"] == 12 * MIB


@pytest.mark.parametrize("field", list(SizePolicy().to_dict()))
def test_declared_policy_above_absolute_limit_is_rejected(tmp_path, field):
    policy = SizePolicy().to_dict()
    policy[field] = ABSOLUTE_MAX_PACKAGE_BYTES + 1
    package = _write_archive(tmp_path / "unsafe.fnirsflow.zip", policy=policy)
    _assert_rejected(package, tmp_path, "absolute limit of 8 GiB")


@pytest.mark.parametrize("value", [0, -1, True, 2.5, "16777216", None])
def test_invalid_declared_limits_are_rejected(tmp_path, value):
    policy = SizePolicy().to_dict()
    policy["max_package_bytes"] = value
    package = _write_archive(tmp_path / "invalid.fnirsflow.zip", policy=policy)
    _assert_rejected(package, tmp_path, "Invalid declared size policy")


@pytest.mark.parametrize("field", list(SizePolicy().to_dict()))
def test_declared_limits_are_enforced_by_verifier_and_importer(tmp_path, field):
    policy = SizePolicy(16 * MIB, 16 * MIB, 16 * MIB).to_dict()
    policy[field] = MIB
    package = _write_archive(tmp_path / "bounded.fnirsflow.zip", policy=policy, payload=b"a" * (2 * MIB))
    _assert_rejected(package, tmp_path, "declared size policy")
    assert field in verify_package(package).errors[0]


@pytest.mark.parametrize(("payload_mib", "limit"), [(11, "10 MiB"), (9, "8 MiB")])
def test_legacy_packages_keep_default_limits(tmp_path, payload_mib, limit):
    package = _write_archive(tmp_path / "legacy.fnirsflow.zip", payload=b"a" * (payload_mib * MIB))
    _assert_rejected(package, tmp_path, "default size policy")
    assert limit in verify_package(package).errors[0]


def test_large_declared_policy_keeps_compression_ratio_guard(tmp_path):
    package = _write_archive(
        tmp_path / "ratio.fnirsflow.zip",
        policy=SizePolicy(32 * MIB, 16 * MIB, 32 * MIB).to_dict(),
        payload=b"a" * (2 * MIB),
        compression=zipfile.ZIP_DEFLATED,
    )
    _assert_rejected(package, tmp_path, "compression ratio is too high")


def test_export_policy_cannot_exceed_absolute_limit(output, tmp_path):
    with pytest.raises(ValueError, match="absolute limit of 8 GiB"):
        export_package(output, tmp_path / "oversized.fnirsflow.zip", max_package_bytes=ABSOLUTE_MAX_PACKAGE_BYTES + 1)


def test_cli_size_options_and_repeatable_exclusions(output, tmp_path, capsys):
    for name in ("one.csv", "two.tsv"):
        source = output / "derivatives" / name
        source.parent.mkdir(exist_ok=True)
        source.write_text("value\n1\n", encoding="utf-8")
    assert (
        main(
            [
                "export",
                str(output),
                "--outdir",
                str(tmp_path / "export"),
                "--max-size-mb",
                "20.5",
                "--max-member-mb",
                "9.5",
                "--exclude-name",
                "one.csv",
                "--exclude-name",
                "*.tsv",
            ]
        )
        == 0
    )
    package = next((tmp_path / "export").glob("*.zip"))
    manifest = _manifest(package)
    assert manifest["size_policy"] == SizePolicy(int(20.5 * MIB), int(9.5 * MIB), int(20.5 * MIB)).to_dict()
    assert len(manifest["excluded_members"]) == 2
    printed = capsys.readouterr().out
    assert "Members:" in printed and "Excluded: 2" in printed
    assert "one.csv (8 bytes; user_excluded)" in printed


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf"])
def test_cli_rejects_invalid_sizes(output, tmp_path, value):
    with pytest.raises(SystemExit) as error:
        main(["export", str(output), "--outdir", str(tmp_path), "--max-size-mb", value])
    assert error.value.code == 2


def test_failed_export_does_not_truncate_an_existing_package(large_output, tmp_path):
    package = tmp_path / "existing.fnirsflow.zip"
    package.write_bytes(b"previous-package")

    with pytest.raises(ValueError, match="10 MiB"):
        export_package(large_output, package)

    assert package.read_bytes() == b"previous-package"
    assert not (tmp_path / ".existing.fnirsflow.zip.tmp").exists()
