# Package Profile Business Specification

Updated: 2026-12-06

This document specifies the three built-in package profiles, import/export
behavior, and custom executable atom quarantine rules. The exporter constants
are the source of truth; update this document when those profiles change.

## 1. Default Package Profiles

The exporter ships three built-in profiles. The authoritative include patterns
live in `fnirs_flow.exporters.package_exporter.PACKAGE_PROFILES`; this section
summarizes their intent and boundaries.

| Profile | Purpose | Default payload | Main exclusions |
|---|---|---|---|
| `reproducibility_package` | Reproduce a run after relinking data | Flow, compiled plan/DAG, manifests, dependency and backend provenance, run tables, analysis/validation/run reports | Raw data, history unless explicitly selected, unrelated derivatives |
| `submission_package` | Provide lightweight manuscript or supplement material | `flow.json`, `plan.json`, `method_atom_manifest.json`, `analysis_plan.md`, `risk_register.json`, `validation_report.md` | Raw data, history, provenance and failure manifests, large intermediates, custom executable atom source |
| `reviewer_package` | Support comprehensive peer review | Reproducibility core plus dependency/backend provenance and reports | Raw data, history unless explicitly selected, failure manifests |

### 1.1 reproducibility_package

**Purpose**: Reproduce a run after relinking data.

**Default contents**:

- Flow and compiled plan: `flow.json`, `plan.json`, `execution_dag.json`,
  `method_atom_manifest.json`, `adapter_manifest.json`
- Reproducibility metadata: `artifact_manifest.json`,
  `reproducibility_manifest.json`, `data_manifest.json`, `risk_register.json`,
  `reporting_checklist.json`
- Dependency/environment provenance: `dependency_plan.json`,
  `environment_manifest.json`, `backend_probe.json`, `execution_summary.json`,
  `dependency_installation_record.json`, `parameter_confirmation_record.json`
- Run tables: `analysis_manifest.json`, `processed_hb_preset.json`,
  `fnirs_re_channel_layout_mapping.csv`, `run_manifest.csv`,
  `event_ingestion_audit.csv`, `design_matrix_manifest.csv`,
  `input_provenance.csv`, `channel_map.csv`
- Reports: `analysis_plan.md`, `validation_report.md`, `run_report.md`
- The package `manifest.json`, size policy, and failure manifest

**Excluded**: raw data, historical attempts, and unrelated derivatives.

**Reviewer Mode entry**: inspect -> relink data -> fork -> readiness check ->
rerun.

### 1.2 submission_package

**Purpose**: Provide manuscript submission or supplemental material.

**Default contents**:

- `flow.json`, `plan.json`, `method_atom_manifest.json`
- `analysis_plan.md`, `risk_register.json`, `validation_report.md`
- The package `manifest.json` and size policy

**Excluded**: raw data, history, provenance/failure manifests, large
intermediate artifacts, and custom executable atom source code.

**Reviewer Mode entry**: read-only report inspection.

### 1.3 reviewer_package

**Purpose**: Give reviewers the plan, provenance, and reports needed for
independent inspection without exposing raw data.

**Default contents**:

- The reproducibility core: Flow, compiled plan/DAG, manifests, data manifest,
  artifact/reproducibility manifests, and run tables
- Dependency and backend provenance: `dependency_plan.json`,
  `environment_manifest.json`, `backend_probe.json`, `execution_summary.json`,
  `parameter_confirmation_record.json`
- Reports: `analysis_plan.md`, `validation_report.md`, `run_report.md`

**Excluded**: raw data, history unless explicitly selected, and failure
manifests.

**Reviewer Mode entry**: open directly in read-only inspect mode.

## 2. Import and Export Behavior

### 2.1 Export Rules

- Packages export the current ProjectSnapshot by default.
- Users may attach selected ActionAttempts (`run`, `report`, `export`, or
  `package`).
- History is excluded by default. When users explicitly select
  `include_history`, add `history/snapshots.jsonl`.
- Custom executable atom code, dependencies, runtime manifest, dependency
  manifest, capability manifest, and checksum are placed under
  `flow/custom_nodes/`.
- RiskRule subsets, read-only imported rules, trust RiskItems, and accepted risk
  fields are placed under `risk/`.

### 2.2 Import Rules

- Packages are importable for inspection by default.
- Packages that contain only design or plan layers may be edited and branched.
- If a package contains run, report, export, or deidentification ActionAttempts,
  those attempts are immutable.
- Imported packages may be forked into a new Flow branch, where users can relink
  data or rerun analysis.
- Imported project-scoped RiskRules are read-only by default. To modify or reuse
  them, copy them into local project-scoped RiskRules.

## 3. Custom Executable Atom Quarantine Rules

### 3.1 Import Status

Custom executable atoms imported from a package enter the `quarantined` state by
default.

Quarantined behavior:

- Users may inspect only the Flow, manifests, code summary, parameters, and
  risks.
- The atom must not execute automatically.
- If source code, manifest, checksum, or dependency manifest is missing from the
  package, the atom is `Blocked`.
- If source code exists but the checksum does not match the manifest, the atom
  is `Blocked`.

### 3.2 Trust Confirmation Flow

After the user confirms trust:

- Trust applies only inside the current project and for the current checksum.
- Trust does not propagate across projects, packages, versions, or checksums.
- The confirmation is written as a `risk_type: trust` RiskItem in
  `risk_register.json`.
- The confirmation record must include at least the affected custom atom, atom
  version, atom checksum, `accepted_by`, `accepted_at`, and `acceptance_note`.

### 3.3 Re-Export Rules

Re-exported packages must preserve:

- Original `imported_package` reference
- Local confirmation RiskItem
- Checksum
- Capability manifest
- Modification diff

## 4. Risk Prompt Differences

| Profile | Risk Prompt Focus |
|---|---|
| reviewer_package | Methodological risk, parameter-selection risk, and evidence applicability |
| reproducibility_package | Data availability, environment differences, and dependency versions |
| submission_package | Citation completeness, report traceability, and deidentification compliance |

## 5. Export Wizard Differences

| Profile | Export Wizard Steps |
|---|---|
| reviewer_package | Select snapshot -> confirm risk layer -> select evidence level -> export |
| reproducibility_package | Select snapshot -> select ActionAttempt -> confirm data manifest -> confirm relink instructions -> export |
| submission_package | Select snapshot -> select reports -> confirm citations -> confirm deidentification -> export |
