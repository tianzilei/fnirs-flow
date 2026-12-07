"""Archive-member completeness regressions for the package verifier."""

from __future__ import annotations

import json
import zipfile

from fnirs_flow.exporters.package_verifier import verify_package


def test_required_member_declared_in_manifest_but_absent_is_invalid(tmp_path):
    package = tmp_path / "missing-member.zip"
    manifest = {
        "schema_version": "1.0.0",
        "profile": "",
        "files": {"plan.json": {"sha256": "0" * 64}},
    }
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))

    result = verify_package(package)

    assert result.valid is False
    assert "plan.json" in result.missing_files
