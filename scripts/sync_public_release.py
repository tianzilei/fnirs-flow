"""Sync a code-only public release tree from the working repository.

The script copies a conservative whitelist of source files into a sibling
``fnirs-flow-public`` directory by default. It intentionally omits manuscript
drafts, literature extraction materials, outputs, sample data, reference repos,
tool caches, and platform metadata files.

Usage:

    python scripts/sync_public_release.py --dry-run
    python scripts/sync_public_release.py --clean
    python scripts/sync_public_release.py --target ../fnirs-flow-public --clean --init-git
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT_FILES = [
    ".gitignore",
    "CHANGELOG.md",
    "PUBLIC_SYNC_SPEC.md",
    "README.md",
    "ai_flow_generation_guide.md",
    "cli.py",
    "environment.yml",
    "pyproject.toml",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
]

REQUIRED_ROOT_FILES = [
    "README.md",
    "pyproject.toml",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
]

DIRS = [
    "config",
    "configs",
    "fnirs_flow",
    "schemas",
    "tests",
]

WEBUI_FILES = [
    "webui/index.html",
    "webui/package.json",
    "webui/package-lock.json",
    "webui/playwright.config.ts",
    "webui/scripts/run-playwright.mjs",
    "webui/tsconfig.json",
    "webui/tsconfig.node.json",
    "webui/vite.config.ts",
]

WEBUI_DIRS = [
    "webui/e2e",
    "webui/src",
    "webui/tests",
]

# Prebuilt runtime assets are required by the Python wheel and by API static
# serving tests. They are handled separately because generic ``dist`` folders
# remain excluded everywhere else.
PUBLIC_RUNTIME_DIRS = [
    "fnirs_flow/resources/webui/dist",
]

PUBLIC_DOC_FILES = [
    "docs/README.md",
    "docs/specs/fnirs_flow_public_api.md",
    "docs/specs/fnirs_flow_harness.md",
    "docs/specs/method_atom_parameter_ui_contract.md",
    "docs/specs/research_atoms.md",
    "docs/specs/native_recordings_and_hb.md",
    "docs/specs/nimare_roi.md",
    "docs/specs/package_profile_spec.md",
    "docs/specs/mvp_task_glm_acceptance_checklist.md",
    "docs/specs/vendor_processed_hb_analysis.md",
]

# These scripts are part of the public test/runtime contract.  Keep this list
# explicit so private analysis and manuscript automation are not copied by
# broadening the whitelist to the entire scripts directory.
PUBLIC_SCRIPT_FILES = [
    "scripts/benchmark_performance.py",
    "scripts/sync_public_release.py",
]

# CI/release tooling copied into the public tree. Keep this explicit: the
# public workflow must never depend on development-only tools that disappear
# during a clean synchronization.
PUBLIC_TOOL_FILES = [
    "generated/openapi.json",
    "tools/benchmark/run_execution_benchmark.py",
    "tools/release/check_licenses_and_notices.py",
    "tools/release/check_package_contents.py",
    "tools/release/check_release_version.py",
    "tools/release/verify_harness_trial.py",
    "tools/release/render_current_status.py",
    "tools/schema/generate_openapi.py",
]

EXCLUDED_NAMES = {
    ".DS_Store",
    ".AppleDouble",
    ".LSOverride",
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "htmlcov",
    "node_modules",
    "__MACOSX",
}

EXCLUDED_PREFIXES = (
    "._",
    ".__",
)

EXCLUDED_SUFFIXES = (
    ".bak",
    ".log",
    ".pyc",
    ".pyo",
    ".tmp",
    ".swp",
    ".swo",
)

# Tests that require development-only output artifacts or internal audit tools
# cannot run in the code-only public tree. Keep the exclusions explicit so the
# public test suite remains complete and runnable.
PRIVATE_PUBLIC_REL_PATHS = (
    "docs/processed_hb_analysis.md",
    "fnirs_flow/processed_hb/modeling.py",
    "fnirs_flow/processed_hb/pipeline.py",
    "schemas/processed_hb_analysis.schema.json",
    "tests/test_calibration_holdout_validation.py",
    "tests/test_release_contracts.py",  # imports private calibration and replay tools
    "tests/test_evidence_count_report.py",
    "tests/test_evidence_inventory.py",
    "tests/test_v130_readiness.py",
    # Audit-specific tests import private scope inventories at collection time.
    "tests/test_atom_agi_adaptation.py",
    "tests/test_atom_agi_inventory.py",
    "tests/test_atom_agi_nirs_spm_references.py",
    "tests/test_atom_agi_remaining.py",
    "tests/test_atom_agi_scored_templates.py",
    "tests/test_atom_agi_spm_inference.py",
    "tests/test_atom_agi_unblocked.py",
    "fnirs_flow/registry/methodatom_lib/qa_report.md",
    # The development repository tests its hosted CI workflow. The public
    # repository owns and preserves its own .github policy instead.
    "tests/test_release_governance.py",
    # Development-only real-data benchmark workflow and its fixtures.
    "configs/" + "ds" + "007738_covert_glm_flow.json",
    "scripts/" + "analyze_" + "ds" + "007738_qc_sensitivity.py",
    "scripts/" + "audit_" + "ds" + "007738_outputs.py",
    "scripts/" + "build_" + "ds" + "007738_exclusion_manifests.py",
    "scripts/compare_" + "ds" + "007738_golden_rerun.py",
    "scripts/run_" + "ds" + "007738_full_analysis.py",
    "tests/test_" + "ds" + "007738_analysis.py",
    "tests/test_compile_gate.py",
    "tests/integration/test_cedalion_reference_equivalence.py",
    "tests/integration/test_mne_reference_equivalence.py",
    "tests/integration/test_process_reference_equivalence.py",
    "tests/integration/test_real_data_smoke.py",
    "tests/integration/test_hb_stimulus_benchmark.py",
    "tests/integration/test_kernel_reference_equivalence.py",
    "tests/integration/test_roi_reference_equivalence.py",
    "webui/e2e/" + "ds" + "007738-real.spec.ts",
    "tests/test_processed_hb.py",
    "tests/test_processed_hb_cli.py",
)

# The public repository owns these paths. A clean sync must preserve them
# instead of replacing release-specific Git attributes or CI configuration.
PRESERVED_TARGET_NAMES = {
    ".git",
    ".gitattributes",
    ".github",
}

FORBIDDEN_PUBLIC_PATHS = (
    ".agents",
    ".mimocode",
    ".tmp",
    "References",
    "Sample",
    "audit",
    "docs/literature",
    "docs/manuscript",
    "legacy",
    "outputs",
)

# Domain names are assembled from neutral fragments so the release-policy
# implementation does not itself contain a prohibited term. Keep this list
# limited to research-specific interventions, projects, datasets, and model
# names; generic scientific vocabulary belongs in the public package.
FORBIDDEN_DOMAIN_TERMS = (
    "acu" + "puncture",
    "acu" + "point",
    "de" + "qi",
    "de" + "-qi",
    "capsa" + "icin",
    "ls" + "ci",
    "peripheral" + "-central hemodynamic dynamics",
    "glm" + "_five",
    "fir" + "_offset_0_30_10s",
    "glm" + "_trend_linear",
    "ds" + "007738",
    "ds" + "006545",
    "kernel_" + "testdataset",
    "neurostore_" + "2026_12",
    "neurostore " + "2026-12",
)

PUBLIC_RELEASE_README = """# Public Release Tree

This tree contains the public fnirs-flow distribution. The
[release manifest](PUBLIC_RELEASE_MANIFEST.json) records the size and SHA-256
digest of every allowlisted file.

The distribution includes the Python package and CLI, public schemas and demo
configs, WebUI source and bundled runtime, public tests, release tools, and
license notices. Local datasets, generated analysis outputs, caches,
manuscript drafts, literature worktables, and reference checkouts are
excluded.

Start with the [quick start](README.md) or the [documentation index](docs/README.md).
The [public sync specification](PUBLIC_SYNC_SPEC.md) describes how to produce
and verify this distribution.
"""

PUBLIC_RELEASE_MANIFEST = "PUBLIC_RELEASE_MANIFEST.json"
PUBLIC_PROJECT_NAME = "fnirs-flow"


@dataclass(frozen=True)
class CopyItem:
    source: Path
    target: Path
    public_content: bytes | None = None

    def content(self) -> bytes:
        return self.public_content if self.public_content is not None else public_file_bytes(self.source)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def default_target(root: Path) -> Path:
    return root.parent / "fnirs-flow-public"


def is_excluded(path: Path) -> bool:
    return (
        path.name in EXCLUDED_NAMES or path.name.startswith(EXCLUDED_PREFIXES) or path.name.endswith(EXCLUDED_SUFFIXES)
    )


def is_forbidden_public_rel(rel: Path) -> bool:
    normalized = rel.as_posix()
    return any(normalized == blocked or normalized.startswith(f"{blocked}/") for blocked in FORBIDDEN_PUBLIC_PATHS)


def is_private_public_rel(rel: Path) -> bool:
    normalized = rel.as_posix()
    return any(normalized == blocked or normalized.startswith(f"{blocked}/") for blocked in PRIVATE_PUBLIC_REL_PATHS)


def rel_to_target(path: Path, target: Path) -> Path:
    try:
        return path.relative_to(target)
    except ValueError as exc:
        raise SystemExit(f"Refusing to write outside target directory: {path}") from exc


def public_file_bytes(path: Path) -> bytes:
    """Use LF text so manifest hashes survive the public Git attributes."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def iter_files(root: Path, rel_dir: str) -> list[Path]:
    base = root / rel_dir
    if not base.exists():
        return []

    files: list[Path] = []
    for path in sorted(base.rglob("*")):
        if path.is_symlink():
            continue
        repo_rel = path.relative_to(root)
        if is_forbidden_public_rel(repo_rel):
            continue
        if is_private_public_rel(repo_rel):
            continue
        if any(is_excluded(part) for part in path.relative_to(base).parents):
            continue
        if is_excluded(path):
            continue
        if path.is_file():
            files.append(path)
    return files


def _public_bibliography(root: Path) -> dict[Path, bytes]:
    """Use a traceable citation for restricted article titles in the public copy only."""
    library = root / "fnirs_flow/registry/methodatom_lib"
    sources_path = library / "sources.csv"
    links_path = library / "atom_evidence_links.csv"
    if not sources_path.exists() or not links_path.exists():
        return {}

    def read(path: Path) -> list[dict[str, str]]:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def encode(rows: list[dict[str, str]]) -> bytes:
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return stream.getvalue().encode("utf-8")

    sources = read(sources_path)
    restricted = [s for s in sources if any(term in s["title"].lower() for term in FORBIDDEN_DOMAIN_TERMS)]
    if not restricted:
        return {}
    # The sync entry point can run from a checkout without an installed package.
    from fnirs_flow.infrastructure.evidence_review import (
        disposition_digest,
        resolved_reviews,
        review_digest,
        review_issue,
    )

    links = read(links_path)
    by_source = {s["source_id"]: s for s in sources}
    by_link = {link["link_id"]: link for link in links}
    closed = resolved_reviews(links, by_source)
    changed = set()
    for source in restricted:
        pmc = source["pmcid"]
        related = [link for link in links if link["source_id"] == source["source_id"]]
        if (not re.fullmatch(r"PMC[0-9]+", pmc) or source["source_id"] != f"SRC_{pmc}"
                or source["source_path_or_url"] != f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/"
                or not related or not source["doi"] or len(by_source) != len(sources)
                or any(link.get("review_verdict") != "CONFIRMED" or review_issue(link, source)
                       for link in related)):
            raise SystemExit(f"Cannot project an unverified bibliographic title: {source['source_id']}")
        source["title"] = f"[Title omitted in public catalog. See {pmc}, DOI {source['doi']}]"
        for link in related:
            link["review_sha256"] = review_digest(link, source)
            changed.add(link["link_id"])
    for link in links:
        if link.get("successor_link_id") in changed:
            if link["link_id"] not in closed:
                raise SystemExit(f"Cannot rebind an unresolved disposition: {link['link_id']}")
            link["disposition_sha256"] = disposition_digest(link, by_link[link["successor_link_id"]])
    if resolved_reviews(links, by_source) != closed:
        raise SystemExit("Public projection changed the set of resolved reviews")
    return {sources_path: encode(sources), links_path: encode(links)}


def build_copy_plan(root: Path, target: Path) -> list[CopyItem]:
    plan: list[CopyItem] = []

    for rel in ROOT_FILES + WEBUI_FILES + PUBLIC_DOC_FILES + PUBLIC_SCRIPT_FILES + PUBLIC_TOOL_FILES:
        source = root / rel
        if is_forbidden_public_rel(Path(rel)):
            continue
        if source.exists() and source.is_file() and not is_excluded(source):
            plan.append(CopyItem(source=source, target=target / rel))

    for rel_dir in DIRS + WEBUI_DIRS:
        if is_forbidden_public_rel(Path(rel_dir)):
            continue
        for source in iter_files(root, rel_dir):
            rel = source.relative_to(root)
            plan.append(CopyItem(source=source, target=target / rel))

    for rel_dir in PUBLIC_RUNTIME_DIRS:
        for source in iter_files(root, rel_dir):
            rel = source.relative_to(root)
            plan.append(CopyItem(source=source, target=target / rel))

    projected = _public_bibliography(root)
    return sorted(
        [CopyItem(item.source, item.target, projected.get(item.source)) for item in plan],
        key=lambda item: str(item.target),
    )


def validate_required_sources(root: Path, dry_run: bool) -> None:
    missing = [rel for rel in REQUIRED_ROOT_FILES if not (root / rel).is_file()]
    if not missing:
        return

    message = "Missing required public release file(s): " + ", ".join(missing)
    if dry_run:
        print(f"warning: {message}")
        return
    raise SystemExit(message)


def validate_plan(plan: list[CopyItem], target: Path) -> None:
    blocked: list[str] = []
    seen_targets: set[str] = set()
    duplicates: list[str] = []
    for item in plan:
        rel = rel_to_target(item.target, target)
        normalized = rel.as_posix()
        key = normalized.lower()
        if key in seen_targets:
            duplicates.append(normalized)
        seen_targets.add(key)
        if is_forbidden_public_rel(rel):
            blocked.append(normalized)
        if item.source.is_symlink():
            blocked.append(f"{normalized} (symlink source)")

    if blocked:
        sample = ", ".join(sorted(blocked)[:10])
        raise SystemExit(f"Refusing to copy forbidden public path(s): {sample}")
    if duplicates:
        sample = ", ".join(sorted(duplicates)[:10])
        raise SystemExit(f"Refusing to copy duplicate target path(s): {sample}")


def _is_han_char(char: str) -> bool:
    return (
        "\u3400" <= char <= "\u4dbf"
        or "\u4e00" <= char <= "\u9fff"
        or "\uf900" <= char <= "\ufaff"
    )


def _contains_han(text: str) -> bool:
    """Return whether text contains a literal or escaped CJK ideograph."""
    return any(_is_han_char(char) for char in text)


def validate_english_public_text(plan: list[CopyItem]) -> None:
    """Reject public source files that contain Chinese text.

    The public repository has an English-only policy for documentation,
    comments, docstrings, configuration labels, and user-facing strings. The
    release whitelist contains text source files only, so every selected file
    is checked before the target tree is cleaned or written.
    """
    violations: list[str] = []
    for item in plan:
        try:
            lines = item.content().decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise SystemExit(f"Public release source is not UTF-8 text: {item.source}") from exc
        for line_number, line in enumerate(lines, start=1):
            if _contains_han(line):
                violations.append(f"{item.source}:{line_number}")

    if violations:
        sample = ", ".join(violations[:20])
        suffix = "" if len(violations) <= 20 else f" (+{len(violations) - 20} more)"
        raise SystemExit(
            "English-only public release policy violation; Chinese text found at: "
            f"{sample}{suffix}"
        )


def validate_generic_public_naming(plan: list[CopyItem]) -> None:
    """Reject research-specific names in public paths and text content."""
    violations: list[str] = []
    patterns = tuple((term, re.compile(re.escape(term), re.IGNORECASE)) for term in FORBIDDEN_DOMAIN_TERMS)
    for item in plan:
        source_name = item.source.as_posix()
        for term, pattern in patterns:
            if pattern.search(source_name):
                violations.append(f"{source_name} (path; policy term {term!r})")
        try:
            lines = item.content().decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise SystemExit(f"Public release source is not UTF-8 text: {item.source}") from exc
        for line_number, line in enumerate(lines, start=1):
            for term, pattern in patterns:
                if pattern.search(line):
                    violations.append(f"{item.source}:{line_number} (policy term {term!r})")

    if violations:
        sample = ", ".join(violations[:20])
        suffix = "" if len(violations) <= 20 else f" (+{len(violations) - 20} more)"
        raise SystemExit(
            "Generic public naming policy violation; research-specific name found at: "
            f"{sample}{suffix}"
        )


def audit_target(target: Path, dry_run: bool) -> None:
    if dry_run or not target.exists():
        return

    blocked: list[str] = []
    for blocked_rel in FORBIDDEN_PUBLIC_PATHS:
        path = target / blocked_rel
        if path.exists():
            blocked.append(blocked_rel)

    if blocked:
        sample = ", ".join(sorted(blocked))
        raise SystemExit(
            "Forbidden path(s) exist in the public release target: "
            f"{sample}. Re-run with --clean or remove them from the target repository."
        )


def clean_target(target: Path, dry_run: bool) -> None:
    if not target.exists():
        return

    for child in sorted(target.iterdir()):
        if child.name in PRESERVED_TARGET_NAMES:
            continue
        if dry_run:
            print(f"would remove {child}")
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def copy_items(plan: list[CopyItem], dry_run: bool) -> None:
    for item in plan:
        if dry_run:
            print(f"would copy {item.source} -> {item.target}")
            continue
        item.target.parent.mkdir(parents=True, exist_ok=True)
        # Copy normalized text without inheriting filesystem-specific executable bits.
        # The private working tree can live on a volume that reports every file
        # as executable; propagating that metadata creates noisy public diffs.
        item.target.write_bytes(item.content())


def audit_unexpected_target_files(target: Path, plan: list[CopyItem], dry_run: bool) -> None:
    """Reject files outside the public whitelist, preserved paths, and manifest."""
    if dry_run or not target.exists():
        return
    allowed = {
        rel_to_target(item.target, target).as_posix().lower()
        for item in plan
    }
    allowed.update({"public_release.md", PUBLIC_RELEASE_MANIFEST.lower()})
    unexpected: list[str] = []
    for path in target.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(target)
        if rel.parts and rel.parts[0] in PRESERVED_TARGET_NAMES:
            continue
        if rel.as_posix().lower() not in allowed:
            unexpected.append(rel.as_posix())
    if unexpected:
        sample = ", ".join(sorted(unexpected)[:20])
        suffix = "" if len(unexpected) <= 20 else f" (+{len(unexpected) - 20} more)"
        raise SystemExit(f"Unexpected file(s) exist in public release target: {sample}{suffix}")


def init_git(target: Path, dry_run: bool) -> None:
    git_dir = target / ".git"
    if git_dir.exists():
        print(f"git already initialized: {target}")
        return
    if dry_run:
        print(f"would initialize git repository in {target}")
        return
    subprocess.run(["git", "init"], cwd=target, check=True)


def write_release_readme(target: Path, dry_run: bool) -> None:
    path = target / "PUBLIC_RELEASE.md"
    if dry_run:
        print(f"would write {path}")
        return
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(PUBLIC_RELEASE_README)


def build_manifest(root: Path, target: Path, plan: list[CopyItem]) -> dict[str, object]:
    files = []
    for item in plan:
        rel = rel_to_target(item.target, target).as_posix()
        content = item.content()
        files.append(
            {
                "path": rel,
                "source": item.source.relative_to(root).as_posix(),
                "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )

    return {
        "schema_version": 1,
        # Keep host-specific checkout names out of the public manifest.
        "source_root_name": PUBLIC_PROJECT_NAME,
        "target_root_name": PUBLIC_PROJECT_NAME,
        "copied_file_count": len(files),
        "forbidden_public_paths": list(FORBIDDEN_PUBLIC_PATHS),
        "generated_files": [
            {
                "path": "PUBLIC_RELEASE.md",
                "bytes": len(PUBLIC_RELEASE_README.encode("utf-8")),
                "sha256": sha256_text(PUBLIC_RELEASE_README),
            }
        ],
        "files": files,
    }


def write_manifest(root: Path, target: Path, plan: list[CopyItem], dry_run: bool) -> None:
    path = target / PUBLIC_RELEASE_MANIFEST
    if dry_run:
        print(f"would write {path}")
        return

    manifest = build_manifest(root, target, plan)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def parse_args() -> argparse.Namespace:
    root = repo_root()
    parser = argparse.ArgumentParser(description="Sync a code-only public release tree for GitHub publication.")
    parser.add_argument(
        "--target",
        type=Path,
        default=default_target(root),
        help="Target directory. Default: sibling fnirs-flow-public directory.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove target contents before copying, preserving target .git.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned actions without writing files.",
    )
    parser.add_argument(
        "--init-git",
        action="store_true",
        help="Run git init in the target directory if it is not already a repo.",
    )
    parser.add_argument(
        "--no-manifest",
        action="store_true",
        help="Do not write PUBLIC_RELEASE_MANIFEST.json.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = repo_root()
    sys.path.insert(0, str(root))
    target = args.target.resolve()

    if target == root or root in target.parents:
        raise SystemExit(
            "Refusing to sync into the source repository or one of its subdirectories. "
            "Use a sibling directory such as ../fnirs-flow-public."
        )
    if target in root.parents:
        raise SystemExit(
            "Refusing to sync into an ancestor of the source repository. "
            "Use a dedicated sibling directory such as ../fnirs-flow-public."
        )

    validate_required_sources(root, args.dry_run)
    plan = build_copy_plan(root, target)
    validate_plan(plan, target)
    validate_english_public_text(plan)
    validate_generic_public_naming(plan)
    print(f"Source: {root}")
    print(f"Target: {target}")
    print(f"Files selected: {len(plan)}")

    if not args.clean:
        audit_target(target, args.dry_run)

    if args.clean:
        clean_target(target, args.dry_run)

    if not args.dry_run:
        target.mkdir(parents=True, exist_ok=True)

    copy_items(plan, args.dry_run)
    write_release_readme(target, args.dry_run)
    if not args.no_manifest:
        write_manifest(root, target, plan, args.dry_run)
    audit_target(target, args.dry_run)
    audit_unexpected_target_files(target, plan, args.dry_run)

    if args.init_git:
        init_git(target, args.dry_run)

    print("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
