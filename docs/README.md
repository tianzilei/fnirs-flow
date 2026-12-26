# Documentation Index

> Last updated: 2026-12-26

This page indexes the public documentation shipped with the release tree.
Private research notes, literature worktables, generated outputs, caches, and
platform metadata are excluded from the public release.

## Start Here

| Document | Use |
|---|---|
| [Quick start](../README.md) | Installation, CLI, and WebUI workflows |
| [Changelog](../CHANGELOG.md) | Release history, architecture changes, and validation results |
| [Public release](../PUBLIC_RELEASE.md) and [manifest](../PUBLIC_RELEASE_MANIFEST.json) | Release scope and file hashes |
| [Public sync specification](../PUBLIC_SYNC_SPEC.md) | Whitelist and publication checks |
| [Public API and CLI](specs/fnirs_flow_public_api.md) | HTTP contracts, CLI examples, evidence lineage, and MNE AR(1) |
| [Numerical reproducibility and code review](specs/numerical_reproducibility.md) | Calculation boundaries, reference comparisons and independent acceptance of each edition |
| [Native recordings and Hb timing](specs/native_recordings_and_hb.md) | MATLAB and NIRx input, QC exclusions, exploratory candidates and nested models |
| [Task GLM acceptance](specs/mvp_task_glm_acceptance_checklist.md) | Scientific checks, guided and expert WebUI usability, and verified export |
| [MethodAtom parameters](specs/method_atom_parameter_ui_contract.md) | Registry metadata and WebUI controls |
| [Literature-based ROI decoding](specs/nimare_roi.md) | Import local studysets, annotate text and compare ROI hits with background studies |
| [Research MethodAtoms](specs/research_atoms.md) | Higher-order networks, DOT imaging, reference maps and experimental models |
| [Package contents](specs/package_profile_spec.md) | Export, inspection, relinking, and rerun |
| [Vendor-processed Hb](specs/vendor_processed_hb_analysis.md) | Frozen inputs, first-level models, and derivatives |
| [External harnesses](specs/fnirs_flow_harness.md) | CLI and API entry points for tool hosts |
| [AI Flow guide](../ai_flow_generation_guide.md) | Current-schema candidate drafts and review |
| [License](../LICENSE) and [third-party notices](../THIRD_PARTY_NOTICES.md) | Licensing and attribution |
| [Test fixtures](../tests/fixtures/README.md) | Small public validation inputs |

## Public Surface

- Flow/MethodAtom models, graph validation, compiler, execution, exporters, registry, security, and data helpers
- MNE-NIRS execution path with optional Cedalion-backed adapters
- Isolated scientific backend workers with mixed-profile conflict checks
- Versioned Flow saves with ETag conflict detection and project-scoped WebUI requests
- Guided task setup, recording preflight, recoverable submission, and verified run export
- Saved methods reports with execution settings, references and TXT download
- Research MethodAtoms for network analysis and optical imaging
- MNE first-level OLS and opt-in Prais–Winsten AR(1)
- MATLAB and NIRx input, Kernel Flow Moments, paired channel QC and Hb timing
- Standalone matrix analyses, nested random intercepts and optional NiMARE decoding
- Verified evidence lineage with offset pagination
- Optical acquisition, SNIRF export, geometry, spatial registration, and anatomical labeling
- Homer3 and AnalyzIR import/export adapters
- Package export/import/rerun with portable URI relinking
- Generic vendor-processed Hb discovery, design, first-level, contrast, derivative, and acceptance workflow
- Versioned recommendation decisions with backend policy, persistence,
  provenance, WebUI explanations, and explicit user confirmation

The v1.3.0 recommendation system is complete for static, shadow, and
rule-based fallback operation. The evidence system remains a separate follow-up
workstream: incomplete evidence or missing calibration/holdout data is reported
as `unverified`/`needs_review`, does not produce an evidence-driven `best`, and
does not block Flow analysis.

Compatibility aliases such as `FlowNode`, `NodeTemplate`, and `NodeLibrary`
remain available only for older flows and migration code.

## Validation Baseline

The public tree is validated with the synchronization tests and the release
commands listed below. Detailed development status reports are intentionally
kept outside this code-oriented release tree.

The public repository does not ship hosted CI/CD workflows. Maintainers run
the local commands below before publishing release artifacts.

The [v1.3.4 release notes](https://github.com/tianzilei/fnirs-flow/releases/tag/v1.3.4)
describe the build reissued on 26 December 2026. See the
[validation results](../CHANGELOG.md#reissue-validation) and
[upgrade guidance](../CHANGELOG.md#upgrading-from-the-original-build)
before reusing results from the original build.

For current acceptance, follow the [numerical review specification](specs/numerical_reproducibility.md)
and complete the [local setup](#one-time-local-setup) in each checkout.
Each edition must pass its own bare pytest run with zero failures,
errors, skips or warnings and 100%
statement and branch coverage of its own `fnirs_flow/` package.

Before editing a calculation, import, export or WebUI control, select the
[regression cases for that change](specs/numerical_reproducibility.md#regression-requirements-by-change).
Check the expected values after saving and reloading. Record the
[impact on earlier results](specs/numerical_reproducibility.md#assess-earlier-results)
and report standalone diagnostics and browser checks separately. Keep
repository concurrency and reference tests in the bare pytest run.

```bash
python -m pip install -e ".[dev]" build
npm --prefix webui ci
python -m pytest
python -m ruff check cli.py fnirs_flow tests scripts tools
npm --prefix webui run test:unit
npm --prefix webui run build
npm --prefix webui exec -- playwright install chromium firefox webkit
npm --prefix webui run test:e2e
python tools/release/check_release_version.py --tag v1.3.4
python -m build
python tools/release/check_package_contents.py
```

### Complete pytest run with real references

Run `python -m pytest` at the repository root. A bare invocation starts
three pytest jobs in this checkout. The standard job
uses normal discovery except for the Cedalion and SPM modules, which run once
in the other two jobs. A new directory under `outputs/pytest/` holds the logs,
JUnit XML, three raw coverage databases, `combined.db` and `coverage.json`.
A failure, skipped item, unhandled warning, duplicate test ID, missing package
module or uncovered statement or branch fails the run. Check the
[review evidence](specs/numerical_reproducibility.md#review-evidence) before
signing off on numerical correctness. Use explicit arguments
such as `python -m pytest tests/test_cli.py` for normal pytest selection in a
suitable environment. The existing `-p tests.full_suite --fnirs-full=NEW_DIR`
entry remains available for a custom output path.

#### One-time local setup

Install pytest in the launching Python. Use a main environment with MNE 1.12
and a separate Cedalion environment with MNE 1.9. Both require the scientific
dependencies, pytest and coverage with TOML support. Keep machine paths in
`.env.pytest.json` in the repository root. This ignored file is a JSON object
mapping FNIRS_ names to non-empty strings. Environment variables take precedence.
Use absolute paths. For example, the interpreter and data entries are

```json
{
  "FNIRS_MAIN_PYTHON": "/path/to/main/bin/python",
  "FNIRS_CEDALION_PYTHON": "/path/to/cedalion/bin/python",
  "FNIRS_TEST_DATA_ROOT": "/path/to/directory-containing-Sample-and-References",
  "FNIRS_RESEARCH_TAPPING_DIR": "/path/to/tapping-data"
}
```

The main interpreter defaults to the launching Python. Optional
FNIRS_MAIN_PYTHONPATH and FNIRS_CEDALION_PYTHONPATH supply additional packages
to their respective environments. FNIRS_TEST_DATA_ROOT defaults to this checkout.
Provide the scientific reference paths in the same file or environment.
Set FNIRS_SPM_ROOT, FNIRS_OCTAVE (or FNIRS_MATLAB), FNIRS_SPM_OCTAVE_COMPAT,
FNIRS_SPM_DCM_SOLVER and FNIRS_SPM_DCM_REFERENCE_DIR to the local solver inputs.
Set FNIRS_BOXY_REFERENCE_DIR to the BOXY and pPOD recordings. The development
suite also requires the Kernel and ROI fixtures documented in its integration
tests. Keep all recordings and reference tools outside version control.
The suite does not download data or install dependencies.

## Public Release Contents

| Path | Contents |
|---|---|
| `fnirs_flow/` | Python package, API, adapters, compiler, execution, exporters, registry, security, validation, and data helpers |
| `webui/` | React + Vite WebUI source, package metadata, local test runner, and Playwright specs |
| `configs/` | Demo and evidence-backed FlowGraph configurations |
| `schemas/` | Public JSON schemas |
| `scripts/` | Public benchmarking and release synchronization |
| `tests/` | Public test suite |
| `config/` | Tooling configuration |
| `generated/openapi.json` | OpenAPI contract used by generated WebUI types |
| `tools/` | Selected schema, benchmark, package, license, and version checks |
| `LICENSE` / `THIRD_PARTY_NOTICES.md` / `PUBLIC_SYNC_SPEC.md` | Release metadata, notices, and synchronization policy |

## Commands

```bash
python cli.py validate configs/demo_task_glm_real.json
python cli.py compile configs/demo_task_glm_real.json --outdir outputs/demo
python cli.py discover bids-nirs-tapping --outdir outputs/demo --data-root /path/to/bids-nirs-dataset
python cli.py dry-run outputs/demo --outdir outputs/demo
python cli.py run outputs/demo --outdir outputs/demo --data-root /path/to/bids-nirs-dataset
python cli.py export outputs/demo --outdir outputs/demo
python cli.py verify-package outputs/demo/demo_package.fnirsflow.zip
python cli.py import-package outputs/demo/demo_package.fnirsflow.zip --outdir outputs/imported
python cli.py relink-data outputs/imported --data-root /path/to/bids-nirs-dataset
python cli.py rerun outputs/imported --outdir outputs/rerun
python cli.py webui
python cli.py backends
python cli.py validate configs/vendor_processed_hb_flow.json
python cli.py processed-hb-acceptance outputs/processed --output outputs/processed/acceptance.json  # compatibility route
```
