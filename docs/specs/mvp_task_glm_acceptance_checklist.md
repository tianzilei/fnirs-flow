# Task GLM Acceptance Checklist

Last updated: 2026-12-07

Use this checklist with the local WebUI or the guided action catalog
(`fnirs-flow task actions`). Start with the [quick start](../../README.md)
and use the [guided API contract](fnirs_flow_public_api.md#guided-task-glm-actions)
for request and receipt details.

## 1. Bind and inspect the input

- Create a project with **Analyze my data** or **Run the example**. Supply
  the root of a BIDS-NIRS task dataset with SNIRF recordings and their
  `events.tsv` files.
- Confirm that discovery identifies the intended recordings and that
  preflight reports the expected conditions and short-channel information.
- Check the effective contrast and recording selection. Choose whether to
  apply short-channel regression or record a reason for omitting it.

## 2. Save, check, and confirm the task

- Select **Save and check task**. Review the effective model, conditions,
  contrast weights, recording eligibility, short-channel policy, and risks.
- Enter the approving researcher's name and select **Confirm analysis plan**.
  The confirmation applies to the displayed plan revision and its recording
  scope.
- After a change to the plan, obtain a current confirmation before submitting
  an analysis. An API client saves a Flow using the `ETag` from its latest
  read in the `If-Match` header.

## 3. Preview one recording and run the confirmed batch

- Select **Run recording preview**. Review QC, execution status, channel
  results, and any deviations in the preview.
- Select **Run confirmed analysis** after the preview completes. Check the
  formal batch scope and retain its run ID.
- Verify the final status and successful, failed, and skipped recording
  counts. Use the artifact and failure manifests to inspect individual
  records. A recovered submission uses the original idempotency key.

For an expert MNE task Flow, opt into `ar1` on the First-level GLM atom.
Verify the summary's noise model and channel autocorrelation diagnostics.
Check the channel contrast standard errors, t statistics, p values, and
residual degrees of freedom. An exactly fitted channel retains its effect
estimate and reports undefined inference as missing. OLS is the default.

## 4. Verify the formal export and rehearse a rerun

- Select **Export formal run package** for the completed batch. Confirm that
  the run ID and snapshot ID match the reviewed results.
- The reproducibility archive contains the original compiled inputs, result
  tables, and artifact and failure manifests when available. Verify it with
  `fnirs-flow verify-package`.
- Import the archive for read-only inspection and relink to the recordings.
  To edit the Flow, fork the import into an editable project. Custom
  executable atoms require an explicit trust decision before execution.
- Rerun using the relinked data and compatible backend environment. Review
  the new results alongside the original recorded scope and provenance.

## Public acceptance coverage

The [Chromium real-data test](../../webui/e2e/guided-task-real.spec.ts)
exercises the guided journey through formal export. The 2026-12-07
[validation on public main](../../CHANGELOG.md#validation-on-public-main)
also ran explicit MNE AR(1) on five public BIDS-NIRS recordings and checked
the JSON and CSV outputs for 280 channels.
