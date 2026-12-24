# Documentation Index

> Last updated: 2026-12-25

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

The [v1.3.3 release notes](https://github.com/tianzilei/fnirs-flow/releases/tag/v1.3.3)
cover the tagged version. See the [unreleased changes](../CHANGELOG.md#unreleased)
for the current source tree and guidance on rerunning older analyses.

Reproduce the validation from a source checkout with the development extras
installed. The available optional backends and reference data determine skips.

```bash
python -m pip install -e ".[dev]" build
npm --prefix webui ci
python -m pytest --tb=short -q -p no:cacheprovider
python -m pytest tests/test_processed_hb_flow_gate.py tests/test_processed_hb_design_contract.py -q
python -m ruff check cli.py fnirs_flow tests scripts tools
npm --prefix webui run test:unit
npm --prefix webui run build
npm --prefix webui exec -- playwright install chromium firefox webkit
npm --prefix webui run test:e2e
python tools/release/check_release_version.py
python -m build
python tools/release/check_package_contents.py
```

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
