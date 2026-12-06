# Package Profile Business Specification

Generated: 2026-07-10

This document extracts a shorter package specification from sections 23-26 of
the business logic notes. It focuses on the three default profiles,
import/export behavior, and custom executable atom quarantine rules.

## 1. Default Package Profiles

### 1.1 design_review_package

**Purpose**: Support collaborator or reviewer inspection of the analysis plan.

**Default contents**:

- ProjectSnapshot
- Flow (`flow_snapshot.json`, `node_manifest.json`, `adapter_manifest.json`)
- Risk layer (`risk_register.json`, `risk_rules.json`)
- Evidence layer (`evidence_manifest.json`)
- Reports (`analysis_plan.md`, `methods_rationale.md`,
  `validation_report.md`, `citation_report.md`)

**Excluded**:

- Run ActionAttempt
- Raw data
- Large intermediate artifacts
- Deidentification layer

**Reviewer Mode entry**: Open directly in read-only inspect mode.

### 1.2 reproducibility_package

**Purpose**: Reproduce a run after relinking data.

**Default contents**:

- ProjectSnapshot
- Compiled manifests (`plan.json`, `execution_dag.json`,
  `data_manifest.json`, `reproducibility_manifest.json`)
- Data layer (`data_registry.json`, `relink_instructions.md`)
- Selected ActionAttempt (`action_attempt.json`, `artifact_manifest.json`,
  `failure_manifest.json`)
- Reports (`run_report.md`)

A formal Task GLM package selected by batch run ID contains the original
compiled inputs, execution summary, artifact and failure manifests, and
the original channel and group tables. The archive must pass both package
integrity and run-ownership checks. A snapshot-only export has its own
package scope. Missing historical approval is recorded as unknown. Original
data availability for rerunning is checked separately when relinking.
The artifact manifest indexes both channel-level and group-level results.
Older runs can lack a recorded group-table checksum.
Formal exports read one committed revision and save the package outside the
replaceable workspace, so a later project save preserves the returned path.
The editable project may share byte-identical compiled inputs across runs.
Formal export restores the original files and verifies their SHA-256 digests.
Packages from inline and shared archives use the same exchange format.

**Excluded**:

- Raw data
- Historical ActionAttempts
- Deidentification layer unless explicitly selected by the user

**Reviewer Mode entry**: inspect -> relink data -> fork -> readiness check ->
rerun.

### 1.3 submission_package

**Purpose**: Provide manuscript submission or supplemental materials.

**Default contents**:

- Reports (`analysis_plan.md`, `methods_rationale.md`,
  `validation_report.md`, `citation_report.md`, `run_report.md`)
- Citation files (`CITATION.md`, `CITATION.bib`, `CITATION.html`,
  `CITATION.tex`)
- Methods rationale
- Validation report
- Package manifest

**Excluded**:

- Complete Flow definition
- Raw data
- Large intermediate artifacts
- Custom executable atom source code

**Reviewer Mode entry**: Read-only report and citation inspection.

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

Package import stages extraction and validation before publishing the
destination. For a trusted archive with a declared size policy, `verify-package`
and `import-package` accept `--allow-large-package` to honor limits above the
local defaults, within the absolute archive limits. Use
`migrate-legacy-bundle PROJECT_ID --store-dir DIR` to upgrade a schema 1.0 project bundle
and keep legacy files in its archive.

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
| design_review_package | Methodological risk, parameter-selection risk, and evidence applicability |
| reproducibility_package | Data availability, environment differences, and dependency versions |
| submission_package | Citation completeness, report traceability, and deidentification compliance |

## 5. Export Wizard Differences

| Profile | Export Wizard Steps |
|---|---|
| design_review_package | Select snapshot -> confirm risk layer -> select evidence level -> export |
| reproducibility_package | Select snapshot -> select ActionAttempt -> confirm data manifest -> confirm relink instructions -> export |
| submission_package | Select snapshot -> select reports -> confirm citations -> confirm deidentification -> export |
