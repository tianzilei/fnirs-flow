"""Check package receipts against the actual exported files and frozen inputs."""

import hashlib
import json
from zipfile import ZipFile

import pytest

from fnirs_flow.exporters import package_exporter as exp
from fnirs_flow.exporters.package_verifier import verify_package
from tests.package_inputs import write_package_inputs


def write(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    return path


@pytest.fixture
def compiled(tmp_path):
    base = tmp_path / "study"
    write_package_inputs(base)
    return base


def test_backend_receipt_follows_compiled_operations(compiled, tmp_path):
    backend = dict(backend_id="reference", backend_version_spec="1.2")
    plan = dict(
        preprocessing_atoms=[{"operation": "read", **backend}, {"operation": "convert", **backend}],
        analysis_atoms=[{"operation": "other"}],
    )
    write(compiled, "plan.json", plan)
    write(compiled, "recommendation_decision.json", {"choice": "keep"})
    write(compiled, "analysis_plan.md", "Report")
    write(compiled, "._noise.md", "not a report")
    write(compiled, "extra.md", "extra report")
    report = "sub-01/ses-1/sub-01_desc-fnirs_qc_channels.tsv"
    write(compiled, report, "channel\tkeep\n1\ttrue\n")
    for name in ["participant_table.snapshot", "participant_table_preview.json", "._notes.txt", "raw.snirf"]:
        write(compiled, "frozen_inputs/" + name, "private")
    write(compiled, "flow.json", dict(flow_atoms=[dict(metadata=dict(ai_parameter_sources=["bad"]))]))
    source = exp.export_package(
        compiled, tmp_path / "project.zip", selected_snapshot={"id": "s"}, exclude_members=["flow_snapshot.json"]
    )
    with ZipFile(source) as z:
        assert json.loads(z.read("RELINK_INSTRUCTIONS.json"))["backends"] == {
            "reference": dict(operations=["read", "convert"], version_spec="1.2")
        }
        assert json.loads(z.read("recommendation_decision.json"))["choice"] == "keep"
        assert "flow_snapshot.json" not in z.namelist()
        assert z.read(report).endswith(b"1\ttrue\n")
        assert {"extra.md", "analysis_plan.md"} <= set(z.namelist())
        assert not any(n.startswith(("._", "frozen_inputs/")) for n in z.namelist())
    assert verify_package(source).valid


def test_single_source_plan_instructions_and_optional_records(compiled, tmp_path, monkeypatch):
    write(compiled, "extra.md", "report")
    write(compiled, "provenance_log.json", {})
    write(compiled, "failure_manifest.json", {})
    profile = exp.get_package_profile("reproducibility_package").model_copy(
        update=dict(include_provenance=False, include_failure_manifest=False, include_reports=False)
    )
    monkeypatch.setitem(exp.PACKAGE_PROFILES, profile.profile_id, profile)
    with pytest.raises(ValueError, match="Raw signal"):
        exp.export_package(compiled, tmp_path / "bad.zip", exclude_raw_data=False)
    target = exp.export_package(compiled, tmp_path / "minimal.zip")
    with ZipFile(target) as z:
        assert not {"extra.md", "provenance_log.json", "failure_manifest.json"} & set(z.namelist())
    (compiled / "plan.json").unlink()
    with pytest.raises(ValueError, match="plan.json"):
        exp.export_package(compiled, tmp_path / "missing.zip")


def test_group_table_and_receipt_integrity(compiled):
    table = write(compiled, "group/analysis_table.csv", "")
    assert exp.portable_tabular_bytes(table, compiled) == (b"", [])
    table.write_text("participant_id,beta,condition,email\n01,1.2,B,private\n")
    write(table.parent, "group_design_spec.json", dict(condition_column="condition"))
    content, _ = exp.portable_tabular_bytes(table, compiled)
    assert content == b"participant_id,beta,condition\n01,1.2,B\n"
    sink = exp._MemberDigests()
    sink.writestr("results.csv", content)
    with pytest.raises(ValueError, match="duplicate"):
        sink.writestr("results.csv", b"")
    with pytest.raises(ValueError, match="relink"):
        exp._package_content(dict(files=sink.files), {})


@pytest.mark.parametrize("mode", ["normal", "exclude", "local"])
def test_shared_window_digest_is_unique_and_mandatory(compiled, tmp_path, mode):
    content = {"label": "baseline"}
    if mode == "local":
        content["source"] = "/Users/test/raw.txt"
    window = write(compiled, "window.json", content)
    sha = hashlib.sha256(window.read_bytes()).hexdigest()
    member = f"frozen_inputs/windows/{sha}.json"
    runs = [
        dict(analysis_included=True, fnirs_record_id=str(k), window_set_uri="window.json", window_set_sha256=sha)
        for k in range(2)
    ]
    write(compiled, "data_manifest.json", dict(data_branch="vendor_processed_hb", runs=runs))
    target = tmp_path / "frozen.zip"
    if mode != "normal":
        with pytest.raises(ValueError, match="Cannot exclude|non-portable"):
            exp.export_package(compiled, target, exclude_members=[member] if mode == "exclude" else [])
        assert not target.exists()
        return
    with ZipFile(exp.export_package(compiled, target)) as z:
        assert z.namelist().count(member) == 1 and z.read(member) == window.read_bytes()
        assert [r["window_set_uri"] for r in json.loads(z.read("data_manifest.json"))["runs"]] == [member, member]


@pytest.mark.parametrize(
    "name", ["derivatives/scientific/sub/row.json", "derivatives/message.txt", "method_atoms/used.json"]
)
def test_nonportable_result_is_not_published(compiled, tmp_path, name):
    write(compiled, "method_atom_manifest.json", dict(embedded_local_atoms=[dict(path=name)]))
    write(compiled, "method_atoms/.private.json", {})
    write(
        compiled,
        name,
        dict(input="/Users/subject/record.txt") if name.endswith(".json") else "/Users/subject/record.txt",
    )
    destination = tmp_path / "review.zip"
    with pytest.raises(ValueError, match="machine-local"):
        exp.export_package(compiled, destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    "generation,advice,participants", [(True, False, False), (False, True, False), (False, False, True)]
)
def test_ai_assistance_receipts_are_independent(compiled, tmp_path, generation, advice, participants):
    value = {"h_freq": 0.25}
    entry = dict(
        provenance=dict(
            model="model",
            provider_id="test",
            prompt_id="atom-parameter-advice-v1",
            prompt_sha256="a" * 64,
            input_sha256="b" * 64,
            suggested_at="2026-12-11T00:00:00Z",
        ),
        applied=value,
        suggested=value,
        accepted_by="reviewer",
        accepted_at="2026-12-11T00:01:00Z",
    )
    atom = dict(id="filter", config=value, metadata=dict(ai_parameter_sources={"h_freq": entry} if advice else {}))
    meta = {"ai_generation": dict(generation_source="external_model")} if generation else {}
    write(compiled, "flow.json", dict(flow_atoms=[atom], metadata=meta))
    if participants:
        write(compiled, "participant_table_manifest.json", dict(ai_assistance=entry))
    source = exp.export_package(compiled, tmp_path / "analysis.zip")
    with ZipFile(source) as z:
        receipt = json.loads(z.read("RELINK_INSTRUCTIONS.json"))
    assert receipt["ai_assisted"]
    assert receipt["ai_generated_flow"] == generation
    assert bool(receipt.get("ai_participant_mapping")) == participants
    assert bool(receipt.get("ai_parameter_sources")) == advice


def test_manifest_only_paths_and_rejected_inline_reference(compiled, tmp_path):
    write(compiled, "plan.json", dict(comment="input stored at /Users/subject/record.txt"))
    with pytest.raises(ValueError, match="machine-local"):
        exp.export_package(compiled, tmp_path / "local.zip")


def test_visible_declarations_are_the_only_ones_written(compiled, tmp_path):
    names = ["method_atoms/._noise.json", "method_atoms/safe.json"]
    write(compiled, "method_atom_manifest.json", dict(embedded_local_atoms=[{"path": name} for name in names]))
    for name in names:
        write(compiled, name, {})
    with ZipFile(exp.export_package(compiled, tmp_path / "declarations.zip")) as z:
        assert names[1] in z.namelist() and names[0] not in z.namelist()


def test_processed_subfolders_and_dataset_identity():
    runs = [
        dict(signal_uri=f"{part}/signal.txt", artifact_mask_uri=f"/original/{part}/mask.csv") for part in ["A", "B"]
    ]
    source = dict(dataset_id="study", data_branch="vendor_processed_hb", local_root="/original", runs=runs)
    exported = exp._portable_data_manifest(source)
    for row, part in zip(exported["runs"], ["A", "B"], strict=True):
        assert row["signal_uri"] == f"external-data://study/{part}/signal.txt"
        assert row["artifact_mask_uri"] == f"external-data://study/{part}/mask.csv"


def test_method_only_plan_appears_in_backend_requirements(compiled, tmp_path):
    write(compiled, "plan.json", dict(method_atoms=[dict(operation="estimate", backend_id="worker")]))
    source = exp.export_package(compiled, tmp_path / "analysis.zip")
    with ZipFile(source) as z:
        receipt = json.loads(z.read("RELINK_INSTRUCTIONS.json"))
    assert receipt["backends"]["worker"]["operations"] == ["estimate"]


def test_missing_input_identity_not_converted_to_a_basename():
    manifest = dict(data_branch="vendor_processed_hb", runs=[dict(signal_uri="/old/sub-1/raw.txt")])
    with pytest.raises(ValueError, match="identity"):
        exp._portable_data_manifest(manifest)
