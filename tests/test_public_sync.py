"""Tests for the public release synchronization policy."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _load_sync_module():
    path = Path(__file__).parents[1] / "scripts" / "sync_public_release.py"
    spec = importlib.util.spec_from_file_location("sync_public_release", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_english_gate_accepts_english_text(tmp_path):
    module = _load_sync_module()
    source = tmp_path / "README.md"
    source.write_text("English public documentation.\n", encoding="utf-8")

    module.validate_english_public_text([module.CopyItem(source, tmp_path / "target.md")])


def test_english_gate_reports_chinese_text_line(tmp_path):
    module = _load_sync_module()
    source = tmp_path / "README.md"
    chinese_line = "\u4e2d\u6587\u53d1\u5e03\u6587\u672c\u3002"
    source.write_text(f"English line.\n{chinese_line}\n", encoding="utf-8")

    with pytest.raises(SystemExit, match=r"README\.md:2"):
        module.validate_english_public_text([module.CopyItem(source, tmp_path / "target.md")])


def test_generic_naming_gate_accepts_domain_neutral_text(tmp_path):
    module = _load_sync_module()
    source = tmp_path / "processed_hb.md"
    source.write_text("Generic vendor-processed haemoglobin analysis.\n", encoding="utf-8")

    module.validate_generic_public_naming([module.CopyItem(source, tmp_path / "target.md")])


@pytest.mark.parametrize("prohibited", [
    "acu" + "puncture", "DS" + "006545", "kernel_" + "testdataset",
    "NEUROSTORE_" + "2026_12", "NeuroStore " + "2026-12",
])
def test_generic_naming_gate_reports_specific_text_line(tmp_path, prohibited):
    module = _load_sync_module()
    source = tmp_path / "README.md"
    source.write_text(f"Generic line.\nSpecific {prohibited} workflow.\n", encoding="utf-8")

    with pytest.raises(SystemExit, match=r"README\.md:2"):
        module.validate_generic_public_naming([module.CopyItem(source, tmp_path / "target.md")])


def test_generic_naming_gate_reports_specific_filename(tmp_path):
    module = _load_sync_module()
    prohibited = "acu" + "puncture"
    source = tmp_path / f"{prohibited}_flow.json"
    source.write_text("{}\n", encoding="utf-8")

    with pytest.raises(SystemExit, match=r"path; policy term"):
        module.validate_generic_public_naming([module.CopyItem(source, tmp_path / "target.json")])


def test_public_ci_tools_are_in_copy_plan(tmp_path):
    module = _load_sync_module()
    root = Path(__file__).parents[1]
    plan = module.build_copy_plan(root, tmp_path)
    copied = {item.source.relative_to(root).as_posix() for item in plan}

    assert set(module.PUBLIC_TOOL_FILES) <= copied
    assert "fnirs_flow/infrastructure/project_store.py" in copied
    assert "fnirs_flow/application/project_flow.py" in copied
    assert "fnirs_flow/application/project_recommendations.py" in copied
    assert {
        "fnirs_flow/cli_commands.py",
        "fnirs_flow/cli_parser.py",
        "fnirs_flow/cli_transport.py",
        "fnirs_flow/execution/execution_reports.py",
        "fnirs_flow/execution/group_model.py",
        "fnirs_flow/execution/group_summary.py",
        "fnirs_flow/execution/run_dag.py",
        "fnirs_flow/execution/run_scheduler.py",
        "fnirs_flow/execution/scientific_inputs.py",
        "fnirs_flow/execution/scientific_model_handlers.py",
        "fnirs_flow/execution/scientific_network_handlers.py",
        "fnirs_flow/execution/scientific_reporting_handlers.py",
        "fnirs_flow/execution/scientific_signal_handlers.py",
        "fnirs_flow/execution/scientific_statistics_handlers.py",
    } <= copied
    assert "webui/scripts/run-playwright.mjs" in copied
    assert not any(any(part.startswith("._") for part in Path(path).parts) for path in copied)
    assert any(path.startswith("fnirs_flow/resources/webui/dist/") for path in copied)
    assert "fnirs_flow/resources/registry/node_templates.json" in copied
    assert "fnirs_flow/resources/registry/common_parameters.json" in copied
    assert "docs/processed_hb_analysis.md" not in copied
    assert {
        "fnirs_flow/analysis/contrasts.py",
        "fnirs_flow/analysis/design_models.py",
        "fnirs_flow/analysis/first_level_solvers.py",
        "fnirs_flow/analysis/hrf.py",
        "fnirs_flow/analysis/numerics.py",
        "fnirs_flow/data/tabular.py",
        "fnirs_flow/execution/processed_hb_designs.py",
    } <= copied
    assert any(path.startswith("fnirs_flow/processed_hb/") for path in copied)
    assert "fnirs_flow/processed_hb/modeling.py" not in copied
    assert "fnirs_flow/processed_hb/pipeline.py" not in copied
    assert "schemas/processed_hb_analysis.schema.json" not in copied
    assert "tests/test_processed_hb.py" not in copied
    assert "tests/test_processed_hb_cli.py" not in copied
    assert "tests/test_release_contracts.py" not in copied
    assert "docs/specs/research_atoms.md" in copied
    assert "docs/specs/native_recordings_and_hb.md" in copied
    assert "docs/specs/nimare_roi.md" in copied
    assert "docs/specs/numerical_reproducibility.md" in copied
    assert "fnirs_flow/analysis/hb_stimulus.py" in copied
    assert "tests/test_hb_stimulus_optimization.py" in copied
    assert "tests/integration/test_hb_stimulus_benchmark.py" in copied
    assert "tests/integration/test_kernel_reference_equivalence.py" not in copied
    assert "tests/test_kernel_and_stratified_qc.py" in copied
    assert "tests/integration/test_roi_reference_equivalence.py" not in copied
    assert "tests/test_meta_decoding.py" in copied
    assert "scripts/benchmark_hb_stimulus.py" not in copied
    assert "fnirs_flow/execution/research_files.py" in copied
    assert "tests/test_research_regressions.py" in copied
    assert "tests/test_calibration_holdout_validation.py" not in copied
    assert "tests/test_evidence_count_report.py" not in copied
    assert "tests/test_evidence_inventory.py" not in copied
    assert "tests/test_v130_readiness.py" not in copied
    assert "tests/test_atom_agi_adaptation.py" in copied
    assert "tests/test_atom_agi_inventory.py" not in copied
    assert "tests/test_atom_agi_nirs_spm_references.py" in copied
    assert "tests/test_atom_agi_remaining.py" in copied
    assert "tests/test_atom_agi_scored_templates.py" not in copied
    assert "tests/reference_probe.py" in copied
    assert "tests/atom_scoring.py" in copied
    assert "tests/test_oracle_dispatch.py" in copied
    assert "tests/full_suite.py" in copied
    assert "tests/test_native_recording_integrity.py" in copied
    assert "tests/test_pipeline_calculation_inputs.py" in copied
    assert "tools/audit/evaluate_atom_agi.py" not in copied
    assert "tests/test_atom_agi_spm_inference.py" in copied
    assert "tests/test_atom_agi_unblocked.py" in copied
    assert "fnirs_flow/registry/methodatom_lib/qa_report.md" not in copied
    assert "tests/test_release_governance.py" not in copied


def test_public_tree_includes_only_generic_processed_hb_modules(tmp_path):
    module = _load_sync_module()
    root = Path(__file__).parents[1]
    target = tmp_path / "public"
    plan = module.build_copy_plan(root, target)
    module.copy_items(plan, dry_run=False)

    split_test = (target / "tests" / "test_processed_hb_split.py").read_text(encoding="utf-8")
    assert "fnirs_flow.processed_hb" not in split_test
    assert "Sample/" not in split_test
    assert (target / "fnirs_flow" / "processed_hb" / "windows.py").is_file()
    assert not (target / "fnirs_flow" / "processed_hb" / "pipeline.py").exists()
    assert not (target / "fnirs_flow" / "processed_hb" / "modeling.py").exists()
    assert not (target / "docs" / "processed_hb_analysis.md").exists()

    environment = dict(os.environ)
    existing_pythonpath = environment.get("PYTHONPATH", "")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(target), existing_pythonpath) if part
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import fnirs_flow.adapters; import fnirs_flow.cli; import fnirs_flow.processed_hb; "
            "import fnirs_flow.execution.processed_hb_pipeline; import fnirs_flow.execution.processed_hb_handlers",
        ],
        cwd=target,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    help_result = subprocess.run(
        [sys.executable, "-m", "fnirs_flow.cli", "--help"],
        cwd=target,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_result.returncode == 0, help_result.stderr
    assert "run-processed-hb" not in help_result.stdout


def test_unexpected_target_file_is_rejected(tmp_path):
    module = _load_sync_module()
    source = tmp_path / "source.md"
    target = tmp_path / "public"
    target.mkdir()
    source.write_text("public\n", encoding="utf-8")
    (target / "source.md").write_text("public\n", encoding="utf-8")
    (target / "cache.pyc").write_bytes(b"cache")

    plan = [module.CopyItem(source, target / "source.md")]
    with pytest.raises(SystemExit, match=r"cache\.pyc"):
        module.audit_unexpected_target_files(target, plan, dry_run=False)


def test_manifest_uses_public_project_name(tmp_path):
    module = _load_sync_module()
    source_root = tmp_path / "private-checkout-name"
    target_root = tmp_path / "public-checkout-name"
    source_root.mkdir()
    source = source_root / "README.md"
    source.write_text("public\n", encoding="utf-8")

    manifest = module.build_manifest(
        source_root,
        target_root,
        [module.CopyItem(source, target_root / "README.md")],
    )

    assert manifest["source_root_name"] == "fnirs-flow"
    assert manifest["target_root_name"] == "fnirs-flow"


def test_mixed_line_endings_match_public_git_manifest(tmp_path):
    module = _load_sync_module()
    source_root = tmp_path / "source"
    source_root.mkdir()
    source = source_root / "README.md"
    source.write_bytes(b"First line\r\nSecond line\n")
    target_root = tmp_path / "public"
    target = target_root / "README.md"
    plan = [module.CopyItem(source, target)]

    module.copy_items(plan, dry_run=False)
    content = target.read_bytes()
    assert content == b"First line\nSecond line\n"
    entry = module.build_manifest(source_root, target_root, plan)["files"][0]
    assert entry["bytes"] == len(content)
    assert entry["sha256"] == hashlib.sha256(content).hexdigest()


def test_public_catalog_keeps_review_bindings_and_rejects_stale_sources(tmp_path):
    import csv
    import io
    import shutil

    from fnirs_flow.infrastructure.evidence_review import resolved_reviews, review_digest

    module = _load_sync_module()
    library = tmp_path / "fnirs_flow/registry/methodatom_lib"
    library.mkdir(parents=True)
    source = library / "sources.csv"
    links = library / "atom_evidence_links.csv"
    for path in (source, links):
        shutil.copyfile(module.repo_root() / path.relative_to(tmp_path), path)
    original = source.read_bytes()
    projected = module._public_bibliography(tmp_path)
    files = [module.CopyItem(p, tmp_path / p.name, projected.get(p)) for p in (source, links)]
    module.validate_generic_public_naming(files)
    module.copy_items(files, dry_run=False)
    assert source.read_bytes() == original
    for entry in module.build_manifest(tmp_path, tmp_path, files)["files"]:
        assert entry["sha256"] == hashlib.sha256((tmp_path / entry["path"]).read_bytes()).hexdigest()
    sources = {s["source_id"]: s for s in csv.DictReader(io.StringIO(files[0].content().decode("utf-8-sig")))}
    rows = list(csv.DictReader(io.StringIO(files[1].content().decode("utf-8-sig"))))
    reviewed = next(r for r in rows if r["link_id"] == "EVLINK_REVIEW_B_1")
    citation = sources[reviewed["source_id"]]
    assert citation["pmcid"] in citation["title"] and citation["doi"] in citation["title"]
    assert reviewed["review_sha256"] == review_digest(reviewed, citation)
    assert len(resolved_reviews(rows, sources)) == 755
    # The public tree already contains the projected title. An edited title
    # must never allow the release script to re-sign a stale review.
    data = list(csv.DictReader(io.StringIO(original.decode("utf-8-sig"))))
    item = next(s for s in data if s["source_id"] == reviewed["source_id"])
    item["title"] = "Changed " + "acu" + "puncture"
    with source.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(data[0]))
        writer.writeheader()
        writer.writerows(data)
    with pytest.raises(SystemExit, match="unverified bibliographic title"):
        module._public_bibliography(tmp_path)
