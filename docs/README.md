# Documentation Index

> Last updated: 2026-12-06

This page indexes the public documentation shipped with the release tree.
Private research notes, literature worktables, generated outputs, caches, and
platform metadata are excluded from the public release.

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
- Guided task setup, recording preflight, restart-safe submission, and verified run exports
- Optional project-scoped SNIRF preprocessing cache and isolated scientific backend workers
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

The 2026-12-07 release verification passed 2,730 Python tests with 65 skips
on Python 3.12.14, MNE 1.12.1, and NumPy 1.26.4. The separate Cedalion
environment passed 27 tests covering its API and recording indices. All 41
WebUI unit tests and 49 browser end-to-end tests passed, including guided
analysis with the public BIDS-NIRS sample in Chromium. Ruff, type checks,
both WebUI builds, package-content checks, and installed-wheel smoke checks
also passed.

The skips cover optional dependencies and external data or reference fixtures.
See the [changelog](../CHANGELOG.md) for the browser matrix and validation scope.

The primary local reproduction commands are:

```text
python -m pytest --tb=short -q -p no:cacheprovider
python -m pytest tests/test_processed_hb_flow_gate.py tests/test_processed_hb_design_contract.py -q
python -m ruff check cli.py fnirs_flow tests scripts tools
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
| `scripts/` | Public benchmark and release-sync scripts |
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
