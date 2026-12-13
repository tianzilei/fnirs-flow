# Package contents and compatibility

## 1. One export format

Reproduction, submission and peer review use the same `.fnirsflow.zip`.
Choose the current project plan or a completed run. The exporter writes
`reproducibility_package` in the manifest and relinking instructions.

The ZIP includes the available Flow, plan and DAG, MethodAtom and adapter
manifests, analysis plan, validation and risk reports, reporting checklist,
data and artifact manifests, provenance and failure records. A run export
also carries the results for that execution. Inspect the file list before
sharing a package.

Older scripts that pass `submission_package` or `reviewer_package` now
receive the full package, which can include more files than the former
submission export. Existing archives keep their original manifests and
verification requirements.

Raw recordings are supplied separately. Dataset references and eligible
local path cells in CSV or TSV tables are rewritten to portable URIs. When
rewrites occur, `portable_path_rewrites.csv` records the source basename and
a hash of its original value.

### Scientific result filenames

A scientific result uses the first 16 hexadecimal digits of its content
SHA-256 followed by `_result.json`. The content includes the Atom identity.
Scientific documents use the same short digest before the document name.
When a name is taken by different content, the writer extends the prefix.
Verification always uses the full SHA-256.

Exporting an older run or importing a verified legacy ZIP shortens these
names in the new copy. The original files and ZIP remain unchanged.
The package manifest records old and new relative paths in
`scientific_paths` when renaming occurs. Use that mapping to follow
original references embedded in checksummed results. The portable
execution records and artifact manifest refer to the new names directly.
On Windows, keep the project and extraction folders short too.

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

### WebUI review and local storage

**Files to export** lists the actual ZIP members for the selected scope.
**Create ZIP** opens the review. Cancel leaves storage unchanged. Confirmation
checks the reviewed scope and file contents again before publishing the ZIP.
Changes require a fresh review.

A verified run ZIP is a portable copy. The WebUI then archives that run in
the local project store, recording the signature and time. The project keeps
a reference to the local archive for subsequent result views. A failed
archive leaves the verified download available. Repeating export keeps any
existing archive and signature. A plan-only export skips archiving.

## 3. Verify, Import, Relink, and Rerun

```bash
fnirs-flow export outputs/demo --outdir outputs/demo
fnirs-flow verify-package outputs/demo/demo_package.fnirsflow.zip
fnirs-flow import-package outputs/demo/demo_package.fnirsflow.zip --outdir outputs/imported
fnirs-flow relink-data outputs/imported --data-root /path/to/bids-nirs-dataset
fnirs-flow rerun outputs/imported --outdir outputs/rerun
```

Import stages extraction and validation before publishing the destination.
An imported package opens read-only. For a run ZIP, inspect the extracted
results, original workflow and execution record before relinking. Import
does not create a local execution job or require the original raw recordings.
Fork it into an editable project before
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
