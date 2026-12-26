import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from fnirs_flow.processed_hb.conversion_audit import (
    REQUIRED_PRESERVATION_CHECKS,
)
from fnirs_flow.processed_hb.conversion_audit import (
    validate_txt_to_snirf_roundtrip_audit as validate,
)
from fnirs_flow.processed_hb.derivatives import (
    freeze_processed_hb_feature_artifacts as freeze,
)
from fnirs_flow.processed_hb.derivatives import (
    write_processed_hb_ml_derivatives,
)
from fnirs_flow.processed_hb.manifest import (
    build_processed_hb_manifest as discover,
)
from fnirs_flow.processed_hb.manifest import (
    join_channel_annotation_table as join,
)
from tests.test_processed_hb_v130_features import _annotation


def test_round_trip_requires_typed_identity_and_exact_files(tmp_path):
    a, b = tmp_path / "a.txt", tmp_path / "b.snirf"
    a.write_bytes(b"a")
    b.write_bytes(b"b")
    payload = dict(
        converter_name="converter",
        converter_version="1",
        converter_commit="F" * 64,
        input_txt_sha256=sha256(b"a").hexdigest(),
        output_snirf_sha256=sha256(b"b").hexdigest(),
        roundtrip_checks=dict.fromkeys(REQUIRED_PRESERVATION_CHECKS, True),
    )
    assert validate(payload)["converter_commit"] == "f" * 64
    f = tmp_path / "proof.json"
    f.write_text(json.dumps(payload))
    assert validate(f, input_txt=a, output_snirf=b)["status"] == "validated_external_roundtrip_evidence"
    for k, v, code in [
        ("converter_commit", "g" * 64, "INVALID_SHA256"),
        ("roundtrip_checks", [], "CHECKS_MISSING"),
        ("converter_version", "", "FIELD_MISSING"),
        ("converter_name", None, "FIELD_MISSING"),
        ("converter_commit", int("1" * 64), "FIELD_MISSING"),
    ]:
        with pytest.raises(ValueError, match=code):
            validate({**payload, k: v})
    f.write_text("[]")
    with pytest.raises(ValueError, match="FIELD_MISSING"):
        validate(f)


@pytest.mark.parametrize("key", ["input_txt", "output_snirf"])
def test_changed_conversion_file(tmp_path, key):
    f = tmp_path / "data"
    payload = dict(
        converter_name="converter",
        converter_version="1",
        converter_commit="f" * 64,
        input_txt_sha256="1" * 64,
        output_snirf_sha256="2" * 64,
        roundtrip_checks=dict.fromkeys(REQUIRED_PRESERVATION_CHECKS, True),
    )
    for _ in range(2):
        with pytest.raises(ValueError, match="HASH_MISMATCH"):
            validate(payload, **{key: f})
        f.write_bytes(b"changed")


def test_freeze_validates_old_provenance_before_reuse(tmp_path):
    root = tmp_path / "out"
    paths = write_processed_hb_ml_derivatives(root)
    assert paths["availability"].read_text() == ""
    provenance = tmp_path / "inputs"
    provenance.write_bytes(b"input")
    with pytest.raises(ValueError, match="software_version"):
        freeze(root)
    with pytest.raises(ValueError, match="mapping_sha256"):
        freeze(root, software_version="1", git_commit="abc")

    def save(seed):
        return freeze(
            root,
            config_path=provenance,
            mapping_path=provenance,
            input_manifest_path=provenance,
            git_commit="abc",
            software_version="1",
            random_seed=seed,
        )

    first = save(1)
    assert save(1) == first
    second = save(2)
    assert second != first and save(2) == second
    second.write_text("{}")
    with pytest.raises(FileExistsError, match="collision"):
        save(2)
    data = json.loads(first.read_text())
    data["artifact_sha256"] = {}
    first.write_text(json.dumps(data))
    recovered = save(1)
    assert recovered != first and json.loads(recovered.read_text())["artifact_sha256"]
    data = json.loads(recovered.read_text())
    data["random_seed"] = 8
    recovered.write_text(json.dumps(data))
    with pytest.raises(FileExistsError, match="collision"):
        save(1)


def test_companions_and_repeated_ids(tmp_path):
    target = tmp_path / "out.csv"
    assert discover(tmp_path, output_path=target) == []
    assert "subject_id" in target.read_text()
    (tmp_path / "sub-1_RE.TXT").write_text("s")
    with pytest.raises(ValueError, match="1 record"):
        discover(tmp_path)
    (tmp_path / "sub-1.csv").write_text("c")
    assert discover(tmp_path, output_path=target)[0]["companion_sha256"] == sha256(b"c").hexdigest()
    (tmp_path / "sub-1_RE.csv").write_text("c2")
    (tmp_path / "sub-1_other_RE.TXT").write_text("duplicate")
    (tmp_path / "sub-2_RE.TXT").write_text("s2")
    assert [r["reason_code"] for r in discover(tmp_path, fail_on_error=False)] == [
        "COMPANION_AMBIGUOUS",
        "IDENTITY_CONFLICT",
        "COMPANION_MISSING",
    ]


def test_inconsistent_channel_count_or_vendor_number():
    row = _annotation("ch1", 1)
    with pytest.raises(ValueError, match="ambiguous"):
        join([row], [SimpleNamespace(channel="ch1", vendor_channel_number=2)])
    with pytest.raises(ValueError, match="channel annotations"):
        join([row], ["ch1", "ch2"], expected_channel_count=2)
    with pytest.raises(ValueError, match="missing channel"):
        join([row], ["ch1", "ch2"])
    with pytest.raises(ValueError, match="mapping version"):
        join([dict(row, mapping_version="")], ["ch1"])


@pytest.mark.parametrize(
    "field,invalid",
    [("mni_x", "NaN"), ("mni_y", "x"), ("mni_z", float("inf")), ("source_id", None), ("mapping_version", "  ")],
)
def test_missing_or_invalid_localization(field, invalid):
    with pytest.raises(ValueError, match="(missing|coordinate|version)"):
        join([{**_annotation("ch1", 1), field: invalid}], ["ch1"])


def test_probe_exclusion_and_native_coordinates(tmp_path):
    (tmp_path / "sub-01_OP.TXT").write_text("operator")
    assert discover(tmp_path, fail_on_error=False)[0]["reason_code"] == "PROBE_ROLE_NOT_ALLOWED"
    row = _annotation("ch1", 1)
    for axis in "xyz":
        row[axis] = row.pop("mni_" + axis)
    assert join([row], ["ch1"]).rows[0]["z"] == 3
