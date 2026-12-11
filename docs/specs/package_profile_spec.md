# Package Profiles

This specification covers `reproducibility_package`, `reviewer_package`, and
`submission_package`. Each archive carries a package manifest. Available
files and the export scope determine its contents.

## 1. Profiles

| Profile ID | Includes when available | Typical use |
|---|---|---|
| `reproducibility_package` | Flow, compiled plan and DAG, data and risk manifests, reports, execution provenance, and failure manifest | Relink data and reproduce an analysis |
| `reviewer_package` | Flow, plan and DAG, validation and reporting records, data and artifact manifests, dependency provenance, and failure manifest | Inspect a plan with its execution context |
| `submission_package` | Flow, plan, MethodAtom manifest, analysis plan, risk register, and validation report | Share a smaller set of methods and validation evidence |

Raw recordings are supplied separately. Dataset references and eligible
local path cells in CSV or TSV tables are rewritten to portable URIs. When
rewrites occur, `portable_path_rewrites.csv` records the source basename and
a hash of its original value.

## 2. Export Scope

A general export selects a project snapshot and can attach an attempt.
Selecting history includes the available snapshot and attempt history. A
formal Task GLM export uses the batch run ID and the
`reproducibility_package` profile. The package contains the run's original
compiled inputs, output manifests, and channel and group result tables when
recorded. A recording ID or preview ID cannot select a formal batch package.

The formal export verifies run ownership and file integrity against one
committed revision. It writes the archive outside the replaceable workspace.
The server reuses a verified existing archive for the same run and export
scope. Package export works with inline and archived run evidence.
See the [run export API](fnirs_flow_public_api.md#project-execution-and-run-specific-export)
for receipts and recovery.

## 3. Verify, Import, Relink, and Rerun

```bash
fnirs-flow export outputs/demo --outdir outputs/demo --profile reproducibility_package
fnirs-flow verify-package outputs/demo/demo_package.fnirsflow.zip
fnirs-flow import-package outputs/demo/demo_package.fnirsflow.zip --outdir outputs/imported
fnirs-flow relink-data outputs/imported --data-root /path/to/bids-nirs-dataset
fnirs-flow rerun outputs/imported --outdir outputs/rerun
```

Import stages extraction and validation before publishing the destination.
An imported package opens read-only. Fork it into an editable project before
saving Flow edits. Relinking supplies data for a rerun. It does not change
the exported package's original run evidence.

An editable schema 1.0 project bundle is a separate storage format. Upgrade
it with `fnirs-flow migrate-legacy-bundle PROJECT_ID --store-dir PROJECT_STORE`
to preserve its legacy files in the archive.

### Archive limits

By default, the archive and total extracted contents each have a 10 MiB
limit. Each member has an 8 MiB limit. Export can set different limits with
`--max-size-mb` and `--max-member-mb`, and omit members with repeated
`--exclude-name` arguments. The manifest records the declared limits and
excluded files.

Verify and import cap the declared limits at local defaults. For a trusted
archive, the CLI option `--allow-large-package` honors larger declared
limits. The absolute 8 GiB limits and checks for member count, compression
ratio, and duplicate paths apply in both modes.

## 4. Imported Custom Atoms

Import records custom executable atoms as quarantined. Users can inspect
the saved Flow and manifests. Execution and rerun remain blocked for those
atoms until an explicit trust decision is recorded. The import ledger records
the atom ID and trust timestamp. The resulting Flow still goes through normal
validation. Review each new imported package separately.

For the guided task export and rerun sequence, see the
[Task GLM acceptance checklist](mvp_task_glm_acceptance_checklist.md).
