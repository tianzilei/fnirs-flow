# Documentation Index

> Last updated: 2026-12-06

This page indexes the public documentation shipped with the release tree.
Private research notes, literature worktables, generated outputs, caches, and
platform metadata are excluded from the public release. Repository
documentation, source comments, docstrings, and user-facing strings are
English-only; the public-release synchronization script enforces that policy.

## Start Here

| Path | Use |
|---|---|
| `README.md` | Project entry point and quick start |
| `CHANGELOG.md` | Release history and verification evidence |
| `PUBLIC_SYNC_SPEC.md` | Public-tree sync policy and audit checklist |
| `PUBLIC_RELEASE.md` | Generated public release scope and exclusions |
| `PUBLIC_RELEASE_MANIFEST.json` | Public file inventory and SHA-256 hashes |
| `ai_flow_generation_guide.md` | Prompt contract for AI-generated candidate flows |
| `docs/specs/fnirs_flow_public_api.md` | Public API and package concepts |
| `docs/specs/method_atom_parameter_ui_contract.md` | Parameter UI metadata contract |
| `docs/specs/package_profile_spec.md` | Package profile definitions |
| `docs/specs/mvp_task_glm_acceptance_checklist.md` | Task-GLM acceptance checklist |
| `docs/specs/vendor_processed_hb_analysis.md` | Generic vendor-processed Hb branch and MethodAtom contract |

## Public Surface

- Flow/MethodAtom models, graph validation, compiler, execution, exporters, registry, security, and data helpers
- MNE-NIRS execution path with optional Cedalion-backed adapters
- Separate MNE and Cedalion dependency profiles with mixed-profile conflict checks
- Versioned Flow saves with ETag conflict detection and project-scoped WebUI requests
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

The public tree is validated with the synchronization checks and the release
commands listed below. The public repository does not ship hosted CI/CD
workflows; maintainers run these commands locally before publishing release
artifacts.

### 2026-12-06 audit revalidation

The Python package audit re-ran the full local suite on Python 3.12.14, MNE
1.12.1, mne-nirs 0.7.3, and NumPy 1.26.4:

- **1,928 passed, 7 skipped** with `FNIRS_SAMPLE_DATA_ROOT` pointing at the
  local BIDS-NIRS-Tapping sample. The skips require optional
  Cedalion/PyTorch installations or external reference data.
- Ruff lint and `ruff format --check` pass for `cli.py`, `fnirs_flow`,
  `tests`, `scripts`, and `tools`.
- Mypy reports no issues across 271 package source files.
- The WebUI unit suite passes (37 tests) and the production build succeeds.
- The public-release dry run passes the English-only and generic-naming gates.

### 2026-10-20 release sync

The 2026-10-20 public source sync passed 1,539 Python tests with 7 skips on
Python 3.12.14, MNE 1.12.1, and NumPy 2.5.4. All 37 WebUI unit tests, 13
Chromium end-to-end tests, Ruff, core/MNE type checks, WebUI build,
package-content checks, and isolated wheel checks passed. The installed Python
environment and locked npm dependencies reported no known vulnerabilities.
Firefox/WebKit, other Python versions, and the separate Cedalion environment
were not validated in that sync. Earlier counts describe their recorded
revisions.

The primary local reproduction commands are:

```text
export FNIRS_SAMPLE_DATA_ROOT=/path/to/Sample
python -m pytest --tb=short -q -p no:cacheprovider
python -m ruff check cli.py fnirs_flow tests scripts tools
python -m ruff format --check cli.py fnirs_flow tests scripts tools
python -m mypy fnirs_flow
python scripts/sync_public_release.py --target /tmp/fnirs-flow-public --dry-run
npm --prefix webui run test:unit
npm --prefix webui run build
npm --prefix webui exec playwright install chromium firefox webkit
npm --prefix webui run test:e2e
```

## Public Release Contents

| Path | Contents |
|---|---|
| `fnirs_flow/` | Python package, API, adapters, compiler, execution, exporters, registry, security, validation, and data helpers |
| `webui/` | React + Vite WebUI source, package metadata, local test runner, and Playwright specs |
| `configs/` | Demo and evidence-backed FlowGraph configurations |
| `schemas/` | Public JSON schemas |
| `scripts/` | Public runtime, benchmark, audit, and release-sync scripts |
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
python cli.py export outputs/demo --outdir outputs/demo --profile reproducibility_package
python cli.py verify-package outputs/demo/package.fnirsflow.zip
python cli.py webui
python cli.py backends
python cli.py validate configs/vendor_processed_hb_flow.json
python cli.py processed-hb-acceptance outputs/processed --output outputs/processed/acceptance.json  # compatibility route
```
