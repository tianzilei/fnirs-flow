"""Register subcommands and dispatch parsed CLI arguments."""

from __future__ import annotations

import argparse
import math
import os
from collections.abc import Callable
from pathlib import Path
from typing import cast

from fnirs_flow.cli_commands import (
    cmd_backends,
    cmd_compile,
    cmd_deps_env_list,
    cmd_deps_env_remove,
    cmd_deps_install,
    cmd_deps_resolve,
    cmd_deps_status,
    cmd_discover,
    cmd_dry_run,
    cmd_export,
    cmd_export_analyzir,
    cmd_export_homer3,
    cmd_generate_draft,
    cmd_import_analyzir,
    cmd_import_homer3,
    cmd_import_package,
    cmd_migrate_legacy_bundle,
    cmd_processed_hb_acceptance,
    cmd_relink_data,
    cmd_rerun,
    cmd_run,
    cmd_run_continuous_vas,
    cmd_run_fixed_event_processed_hb,
    cmd_split_processed_hb,
    cmd_validate,
    cmd_verify_package,
    cmd_webui,
)
from fnirs_flow.exporters.package_policy import EXPORT_PROFILE, LEGACY_EXPORT_PROFILES


def _positive_package_mb(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Size must be a positive finite number of MiB") from exc
    if not math.isfinite(number) or number < 1 / 1024**2:
        raise argparse.ArgumentTypeError("Size must be finite and at least one byte (in MiB)")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fnirs-flow",
        description="fnirs-flow: evidence-driven fNIRS analysis workflow orchestration",
    )
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    from fnirs_flow.cli_recordings import register_commands

    register_commands(subparsers)
    # User-facing commands
    p_validate = subparsers.add_parser("validate", help="Validate a flow JSON file")
    p_validate.add_argument("flow_json", help="Path to flow JSON file")
    p_validate.set_defaults(func=cmd_validate)

    p_compile = subparsers.add_parser("compile", help="Compile flow to plan/dag/manifests")
    p_compile.add_argument("flow_json", help="Path to flow JSON file")
    p_compile.add_argument("--outdir", required=True, help="Output directory")
    p_compile.set_defaults(func=cmd_compile)

    p_discover = subparsers.add_parser("discover", help="Discover a public dataset")
    p_discover.add_argument("dataset_id", help="Dataset identifier")
    p_discover.add_argument("--outdir", required=True, help="Output directory")
    p_discover.add_argument("--data-root", help="Local root directory for BIDS-NIRS data")
    p_discover.add_argument("--manifest-root", help="Directory containing frozen processed-Hb CSV/TSV inputs")
    p_discover.set_defaults(func=cmd_discover)

    p_dryrun = subparsers.add_parser("dry-run", help="Dry-run a compiled plan")
    p_dryrun.add_argument("plan_dir", help="Directory with compiled plan (or parent dir)")
    p_dryrun.add_argument("--outdir", required=True, help="Output directory")
    p_dryrun.add_argument("--participant-label", nargs="*", help="Filter by participant label")
    p_dryrun.add_argument("--session-label", nargs="*", help="Filter by session label")
    p_dryrun.add_argument("--task-label", nargs="*", help="Filter by task label")
    p_dryrun.add_argument("--run-label", nargs="*", help="Filter by run label")
    p_dryrun.add_argument("--data-root", help="Local root for processed-Hb signal binding")
    p_dryrun.add_argument("--fnirs-record-id", nargs="*", help="Filter exact frozen fNIRS record IDs")
    p_dryrun.add_argument("--record-pair-id", nargs="*", help="Filter exact frozen record-pair IDs")
    p_dryrun.set_defaults(func=cmd_dry_run)

    p_run = subparsers.add_parser("run", help="Execute analysis runs via adapter")
    p_run.add_argument("plan_dir", help="Directory with compiled plan (or parent dir)")
    p_run.add_argument("--outdir", required=True, help="Output directory")
    p_run.add_argument("--data-root", help="Root directory containing BIDS-NIRS data")
    p_run.add_argument("--participant-label", nargs="*", help="Filter by participant label")
    p_run.add_argument("--session-label", nargs="*", help="Filter by session label")
    p_run.add_argument("--task-label", nargs="*", help="Filter by task label")
    p_run.add_argument("--run-label", nargs="*", help="Filter by run label")
    p_run.add_argument("--fnirs-record-id", nargs="*", help="Filter exact frozen fNIRS record IDs")
    p_run.add_argument("--record-pair-id", nargs="*", help="Filter exact frozen record-pair IDs")
    p_run.add_argument(
        "--continue-on-failure",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Continue processing other runs if one fails (default: True). "
        "Use --no-continue-on-failure to stop on first failure.",
    )
    p_run.set_defaults(func=cmd_run)

    from fnirs_flow.cli_task import run_guided_action

    p_task = subparsers.add_parser(
        "task",
        help="Use a guided action on the local WebUI server",
        epilog=(
            "One 'task actions' fetch gives the argument schemas for the whole guided workflow. "
            "Use --only to filter to one action or check its additional wait and creation capabilities. "
            "Use 'task actions --only ACTION --from FILE' to look up an action in a saved catalog. "
            "Follow next_request in each receipt with the authorized inputs. "
            "If project creation loses its response, run 'task recover_project_creation --creation-key KEY' "
            "with the original key. Use shell redirection to save creation JSON. "
            "Use read_task_state with record_id for one recording or record_ids (a JSON array of exact "
            "bound IDs) to preflight multiple recordings in one read. "
            "prepare_task checks the effective conditions and required short channels for every bound recording. "
            "Its receipt includes the effective plan, per-record evidence, and the scope to review before confirmation."
        ),
    )
    p_task.add_argument("action", nargs="?", default="actions", help="Action name, or 'actions' to list the catalog")
    p_task.add_argument("--only", help="Show one named action in 'task actions'")
    p_task.add_argument(
        "--from", dest="catalog_file", metavar="FILE",
        help="Look up an action in a local catalog saved with 'task actions --output'. Use with 'actions --only'.",
    )
    p_task.add_argument(
        "--api-url", default=os.environ.get("FNIRS_TASK_API_URL") or "http://127.0.0.1:8000",
        help="Local WebUI server origin. Defaults to FNIRS_TASK_API_URL or http://127.0.0.1:8000.",
    )
    p_task.add_argument("--project-id", help="Existing project ID for a project-scoped action")
    p_task.add_argument("--audience", choices=("model", "host"), default="model",
                        help="Catalog audience for 'task actions'. The host catalog requires an operator credential.")
    p_task.add_argument(
        "--approval", type=Path, metavar="FILE",
        help="Confirm the current Task GLM plan with a signed approval file instead of --input.",
    )
    p_task.add_argument("--creation-key", help="Reuse a creation key with create_project or recover_project_creation")
    p_task.add_argument("--name", help="Project name for create_project")
    p_task.add_argument("--data-root", help="Local dataset root for create_project")
    p_task.add_argument("--run-id", "--run_id", dest="run_id", help="Formal run ID for export_formal or read_export")
    p_task.add_argument(
        "--input",
        help="Action arguments as a JSON file, an inline JSON object, or '-' for standard input. "
        "Put action-specific fields such as attempt_id in this JSON.",
    )
    p_task.add_argument(
        "--output", metavar="FILE",
        help="Save an action catalog, full status or a verified export receipt to a new JSON file. "
        "Use with actions, read_task_state, bind_task_data --preflight, a status read, recover_submission, "
        "start_preview/start_formal --wait, export_formal or read_export.",
    )
    p_task.add_argument("--timeout", type=float, default=120, help="HTTP or overall wait timeout in seconds")
    p_task.add_argument(
        "--preflight", action="store_true",
        help="Inspect all bound records with bind_task_data or read_task_state. "
        "On a state read, record_id or record_ids limits the inspection to that selection.",
    )
    p_task.add_argument(
        "--export-on-complete", action="store_true",
        help="Export a completed formal run by its verified run ID after start_formal --wait or read_formal.",
    )
    p_task.add_argument(
        "--export-output", metavar="FILE",
        help="Save the full verified export receipt to a separate new JSON file with --export-on-complete.",
    )
    p_task.add_argument(
        "--read-export", action="store_true",
        help="Find the existing single-run package after recover_submission verifies a completed formal run.",
    )
    p_task.add_argument(
        "--wait", action="store_true",
        help="Wait for a preview or formal run after submission or a status read. Use a brief receipt when supported.",
    )
    p_task.set_defaults(func=run_guided_action)

    p_export = subparsers.add_parser("export", help="Export compiled project as package")
    p_export.add_argument("plan_dir", help="Directory with compiled plan (or parent dir)")
    p_export.add_argument("--outdir", required=True, help="Output directory for package")
    p_export.add_argument(
        "--profile",
        default=EXPORT_PROFILE,
        help=argparse.SUPPRESS,
    )
    p_export.add_argument(
        "--max-size-mb", type=_positive_package_mb, metavar="FLOAT",
        help="Maximum compressed and extracted package size in MiB (default: 10)",
    )
    p_export.add_argument(
        "--max-member-mb", type=_positive_package_mb, metavar="FLOAT",
        help="Maximum extracted member size in MiB (default: 8)",
    )
    p_export.add_argument(
        "--exclude-name", action="append", default=[], metavar="NAME",
        help="Exclude a member basename or fnmatch pattern; repeat to exclude more members",
    )
    p_export.set_defaults(func=cmd_export)

    p_verify = subparsers.add_parser("verify-package", help="Verify a .fnirsflow.zip package")
    p_verify.add_argument("package_path", help="Path to .fnirsflow.zip file")
    p_verify.add_argument(
        "--profile",
        default=None,
        choices=[EXPORT_PROFILE, *LEGACY_EXPORT_PROFILES],
        help="Expected package profile (optional)",
    )
    p_verify.add_argument("--allow-large-package", action="store_true", help="Honor larger limits in a trusted archive")
    p_verify.set_defaults(func=cmd_verify_package)

    p_import_package = subparsers.add_parser("import-package", help="Import a .fnirsflow.zip package")
    p_import_package.add_argument("package_path", help="Path to .fnirsflow.zip file")
    p_import_package.add_argument("--outdir", required=True, help="Directory for imported package files")
    p_import_package.add_argument("--data-root", help="Optional local data root for immediate relinking")
    p_import_package.add_argument("--allow-large-package", action="store_true",
                                  help="Honor larger limits in a trusted archive")
    p_import_package.set_defaults(func=cmd_import_package)

    p_migrate_bundle = subparsers.add_parser("migrate-legacy-bundle", help="Upgrade a schema 1.0 project bundle")
    p_migrate_bundle.add_argument("project_id")
    p_migrate_bundle.add_argument("--store-dir", required=True, help="Directory containing the editable project bundle")
    p_migrate_bundle.set_defaults(func=cmd_migrate_legacy_bundle)

    p_relink = subparsers.add_parser("relink-data", help="Relink an imported package to local data")
    p_relink.add_argument("package_dir", help="Directory containing the imported package")
    p_relink.add_argument("--data-root", required=True, help="Local dataset root")
    p_relink.set_defaults(func=cmd_relink_data)

    p_rerun = subparsers.add_parser("rerun", help="Rerun an imported package after data relink")
    p_rerun.add_argument("package_dir", help="Directory containing the imported package")
    p_rerun.add_argument("--outdir", default=None, help="Output directory (defaults to package_dir)")
    p_rerun.add_argument("--participant-label", nargs="*", help="Filter by participant label")
    p_rerun.add_argument("--task-label", nargs="*", help="Filter by task label")
    p_rerun.add_argument("--run-label", nargs="*", help="Filter by run label")
    p_rerun.add_argument(
        "--continue-on-failure",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Continue on failure (default: True)",
    )
    p_rerun.set_defaults(func=cmd_rerun)

    p_acceptance = subparsers.add_parser(
        "processed-hb-acceptance", help="Write machine-readable processed-Hb release acceptance evidence"
    )
    p_acceptance.add_argument("project_dir", help="Project or imported package directory")
    p_acceptance.add_argument("--output", required=True, help="Acceptance JSON output path")
    p_acceptance.add_argument("--frozen-root", help="Directory containing the four external frozen inputs")
    p_acceptance.add_argument("--package-path", help="Optional reproducibility package to audit")
    p_acceptance.set_defaults(func=cmd_processed_hb_acceptance)

    fixed_event_pipeline = Path(__file__).resolve().parent / "processed_hb" / "pipeline.py"
    if fixed_event_pipeline.is_file():
        p_processed_hb = subparsers.add_parser(
            "run-processed-hb",
            help="Run the development-only fixed-event processed-Hb analysis",
        )
        p_processed_hb.add_argument("--provenance", required=True, help="Frozen signal-provenance CSV")
        p_processed_hb.add_argument("--population", required=True, help="Frozen analysis-population CSV")
        p_processed_hb.add_argument("--events", required=True, help="Frozen events TSV")
        p_processed_hb.add_argument("--contrasts", help="Optional frozen contrast-matrix CSV")
        p_processed_hb.add_argument("--outdir", required=True, help="Output directory")
        p_processed_hb.add_argument("--analysis-version", default="processed_hb_v1", help="Analysis version label")
        p_processed_hb.add_argument(
            "--solver",
            choices=["ols", "ar1", "ar1_irls"],
            default="ar1_irls",
            help="First-level solver (default: ar1_irls)",
        )
        p_processed_hb.add_argument("--drift-order", type=int, default=2, help="Polynomial drift order (default: 2)")
        p_processed_hb.add_argument(
            "--condition-number-limit",
            type=float,
            default=1e8,
            help="Maximum accepted design condition number (default: 1e8)",
        )
        p_processed_hb.add_argument(
            "--record-id",
            action="append",
            help="Exact fNIRS record or record-pair ID; may be repeated",
        )
        p_processed_hb.add_argument("--max-records", type=int, help="Maximum number of selected records")
        p_processed_hb.add_argument(
            "--include-ineligible",
            action="store_true",
            help="Include records that fail frozen eligibility gates",
        )
        p_processed_hb.add_argument(
            "--no-design-matrices",
            action="store_false",
            dest="write_design_matrices",
            help="Do not write per-record design matrices",
        )
        p_processed_hb.add_argument("--overwrite", action="store_true", help="Replace known outputs in the target")
        p_processed_hb.set_defaults(func=cmd_run_fixed_event_processed_hb)

    p_continuous_vas = subparsers.add_parser(
        "run-continuous-vas",
        help="Run leakage-safe continuous VAS M0/M3/M0-AR/M4 nested LOSO models",
    )
    p_continuous_vas.add_argument(
        "--input",
        required=True,
        help="Frozen JSON matrices, schemas, record IDs, windows, targets and evaluation-mask provenance",
    )
    p_continuous_vas.add_argument("--outdir", required=True, help="Output derivative directory")
    p_continuous_vas.add_argument("--inner-folds", type=int, default=5)
    p_continuous_vas.add_argument("--n-permutations", type=int, default=10000)
    p_continuous_vas.add_argument("--n-bootstrap", type=int, default=2000)
    p_continuous_vas.add_argument("--random-seed", type=int, default=0)
    p_continuous_vas.add_argument("--modality-pca-variance", type=float, default=0.95)
    p_continuous_vas.add_argument("--feature-selection-k", type=int)
    p_continuous_vas.add_argument(
        "--minimum-gain-mae",
        type=float,
        help="Frozen minimum MAE improvement required before reporting supported gain",
    )
    p_continuous_vas.add_argument(
        "--gain-alpha",
        type=float,
        help="Frozen paired-permutation alpha required before reporting supported gain",
    )
    p_continuous_vas.set_defaults(func=cmd_run_continuous_vas)

    # Backend adapter commands
    p_import_h3 = subparsers.add_parser(
        "import-homer3",
        help="Import Homer3 config (.cfg/.json) and convert to fnirs-flow atoms",
    )
    p_import_h3.add_argument("source", help="Path to Homer3 .cfg or .json file")
    p_import_h3.add_argument("--outdir", required=True, help="Output directory")
    p_import_h3.set_defaults(func=cmd_import_homer3)

    p_import_az = subparsers.add_parser(
        "import-analyzir",
        help="Import AnalyzIR R script (.R) or JSON and convert to fnirs-flow atoms",
    )
    p_import_az.add_argument("source", help="Path to AnalyzIR .R or .json file")
    p_import_az.add_argument("--outdir", required=True, help="Output directory")
    p_import_az.set_defaults(func=cmd_import_analyzir)

    p_export_h3 = subparsers.add_parser(
        "export-homer3",
        help="Export fnirs-flow atoms to Homer3 process config",
    )
    p_export_h3.add_argument("atoms_json", help="Path to atoms JSON file (e.g. imported_atoms.json)")
    p_export_h3.add_argument("--outdir", required=True, help="Output directory")
    p_export_h3.set_defaults(func=cmd_export_homer3)

    p_export_az = subparsers.add_parser(
        "export-analyzir",
        help="Export fnirs-flow atoms to AnalyzIR R script",
    )
    p_export_az.add_argument("atoms_json", help="Path to atoms JSON file (e.g. imported_atoms.json)")
    p_export_az.add_argument("--outdir", required=True, help="Output directory")
    p_export_az.add_argument(
        "--filename",
        default="fnirs_pipeline.R",
        help="R script filename (default: fnirs_pipeline.R)",
    )
    p_export_az.add_argument("--data-path", default="", help="Input data path for R script load command")
    p_export_az.add_argument("--output-dir", default="", help="Output directory path for R script save command")
    p_export_az.set_defaults(func=cmd_export_analyzir)

    # AI draft flow generation
    p_draft = subparsers.add_parser(
        "generate-flow-draft",
        help="Generate a candidate flow from a scenario template (AI draft)",
    )
    p_draft.add_argument(
        "scenario",
        help="Scenario: task, resting_state, machine_learning, real_world, hyperscanning, multi_site",
    )
    p_draft.add_argument("--name", default="", help="Study name")
    p_draft.add_argument("--format", default="snirf", help="Data format (default: snirf)")
    p_draft.add_argument("--conditions", default="", help="Comma-separated experimental conditions")
    p_draft.add_argument("--model", default="template_based", help="Legacy option. This command uses a local template.")
    p_draft.add_argument("--output", "-o", default="", help="Output file path (default: stdout)")
    p_draft.set_defaults(func=cmd_generate_draft)

    p_webui = subparsers.add_parser("webui", help="Start the WebUI server")
    p_webui.add_argument("--host", default=None, help="Host to bind to (default: 127.0.0.1)")
    p_webui.add_argument("--port", type=int, default=8000, help="Port to listen on")
    p_webui.add_argument("--dev", action="store_true", help="Dev mode: start Vite dev server alongside backend")
    p_webui.set_defaults(func=cmd_webui)

    p_backends = subparsers.add_parser("backends", help="Show backend status and capabilities")
    p_backends.set_defaults(func=cmd_backends)

    p_split = subparsers.add_parser(
        "split-processed-hb",
        help="Split a NIRS-SPM processed-Hb TXT by channels/time and export it",
    )
    p_split.add_argument("source", help="Input NIRS-SPM processed-Hb TXT file")
    p_split.add_argument("--output", "-o", required=True, help="Output path")
    p_split.add_argument(
        "--format",
        choices=["csv", "tsv", "txt", "json", "npz"],
        help="Output format (defaults to extension)",
    )
    p_split.add_argument("--channels", help="Comma-separated channel numbers or names (e.g. 1,3,ch- 7)")
    p_split.add_argument("--start", type=float, help="Inclusive start time in seconds")
    p_split.add_argument("--end", type=float, help="Inclusive end time in seconds")
    p_split.set_defaults(func=cmd_split_processed_hb)

    # Dependency management commands (§9.2)
    p_deps = subparsers.add_parser("deps", help="Dependency management commands")
    deps_subparsers = p_deps.add_subparsers(dest="deps_command", help="Dependency commands")

    # fnirs-flow deps resolve <flow-or-project>
    p_deps_resolve = deps_subparsers.add_parser("resolve", help="Resolve dependencies for a flow")
    p_deps_resolve.add_argument("flow_json", help="Path to flow JSON file or compiled directory")
    p_deps_resolve.set_defaults(func=cmd_deps_resolve)

    # fnirs-flow deps install --plan <plan-id>
    p_deps_install = deps_subparsers.add_parser("install", help="Install dependencies from a plan")
    p_deps_install.add_argument("--plan", required=True, help="Plan ID to install")
    p_deps_install.set_defaults(func=cmd_deps_install)

    # fnirs-flow deps status <plan-id>
    p_deps_status = deps_subparsers.add_parser("status", help="Check dependency plan status")
    p_deps_status.add_argument("plan_id", help="Plan ID to check")
    p_deps_status.set_defaults(func=cmd_deps_status)

    # fnirs-flow deps env list
    p_deps_env = deps_subparsers.add_parser("env", help="Manage dependency environments")
    env_subparsers = p_deps_env.add_subparsers(dest="env_command", help="Environment commands")
    p_env_list = env_subparsers.add_parser("list", help="List all environments")
    p_env_list.set_defaults(func=cmd_deps_env_list)
    p_env_remove = env_subparsers.add_parser("remove", help="Remove an environment")
    p_env_remove.add_argument("environment_id", help="Environment ID (profile_id/environment_revision)")
    p_env_remove.set_defaults(func=cmd_deps_env_remove)

    # Legacy aliases (backward compatibility)
    p_validate_legacy = subparsers.add_parser("validate-flow", help="[Deprecated] Use 'validate'")
    p_validate_legacy.add_argument("flow_json", help="Path to flow JSON file")
    p_validate_legacy.set_defaults(func=cmd_validate)

    p_compile_legacy = subparsers.add_parser("compile-flow", help="[Deprecated] Use 'compile'")
    p_compile_legacy.add_argument("flow_json", help="Path to flow JSON file")
    p_compile_legacy.add_argument("--outdir", required=True, help="Output directory")
    p_compile_legacy.set_defaults(func=cmd_compile)

    p_discover_legacy = subparsers.add_parser("discover-dataset", help="[Deprecated] Use 'discover'")
    p_discover_legacy.add_argument("dataset_id", help="Dataset identifier")
    p_discover_legacy.add_argument("--outdir", required=True, help="Output directory")
    p_discover_legacy.add_argument("--data-root", help="Local root directory for BIDS-NIRS data")
    p_discover_legacy.set_defaults(func=cmd_discover)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 0

    command = cast(Callable[[argparse.Namespace], int], args.func)
    return command(args)
