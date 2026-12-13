# Task GLM Acceptance Checklist

Last updated: 2026-12-11

Use this checklist with the local WebUI or the guided action catalog
(`fnirs-flow task actions`). Start with the [quick start](../../README.md)
and use the [guided API contract](fnirs_flow_public_api.md#guided-task-glm-actions)
for request and receipt details.

## 1. Bind and inspect the input

- Create a project with **Analyze my data** or **Set up the example**. Supply
  the root of a BIDS-NIRS task dataset with SNIRF recordings and their
  `events.tsv` files.
- Confirm that discovery identifies the intended recordings and that
  preflight reports the expected conditions and short-channel information.
- Check the effective contrast and recording selection. Choose whether to
  apply short-channel regression or record a reason for omitting it.

## 2. Save, check, and confirm the task

- Select **Save and check task**. Review the effective model, conditions,
  contrast weights, recording eligibility, short-channel policy, and risks.
- Enter a name in **Operator Signature** and select **Sign & Confirm**.
  Check the name and timestamp on the saved confirmation.
  The confirmation applies to the displayed plan revision and its recording
  scope.
- After a change to the plan, obtain a current confirmation before submitting
  an analysis. An API client saves a Flow using the `ETag` from its latest
  read in the `If-Match` header.

## 3. Preview one recording and run the confirmed batch

- Select **Run recording preview**. Review QC, execution status, channel
  results, and any deviations in the preview.
- Select **Run full analysis** after the preview completes. Check the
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

- Select **Export full analysis package** for the completed batch. Check the run
  and files, cancel, then reopen and sign for a new local archive. Select
  **Confirm & Create ZIP**. Check that the ZIP matches the review, the run
  and snapshot IDs match the results, and local archiving succeeds once.
- The reproducibility archive contains the original compiled inputs, result
  tables, and artifact and failure manifests when available. Verify it with
  `fnirs-flow verify-package`.
- Import the ZIP into a fresh project. Inspect the original workflow, execution
  record and results in read-only mode, then relink to the recordings.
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

## WebUI usability acceptance

Use a fresh test project and the public example recordings. Test the packaged
WebUI at 900 × 680, 1280 × 800, and 1440 × 960 CSS pixels.
Use an isolated project store. Keep the production build ID, browser versions,
viewport, and pass/fail evidence in the run record.

Ask a first-time evaluator to **compare two conditions, check one recording,
and save a verified package for the full analysis**. Give a returning evaluator
a project with a prepared plan and ask them to resume it. Observe the first
action, wrong turns, requests for help, and how the evaluator tells which plan
produced each result.

### Acceptance checks

| ID | User task | Observable pass condition | Evidence |
|---|---|---|---|
| UX-01 | Start the right kind of project | **Analyze my data** and **Set up the example** explain which data to use and open Guided analysis after creation. **New project** opens the expert Flow. | Exercise all three entry points with a fresh Projects page. |
| UX-02 | Resume a project and switch views | An existing guided project offers **Continue guided analysis** and **Open expert Flow**. Expert projects offer Flow directly. Switching views, refreshing, and opening another project show the correct project and saved plan. A pending status check leaves expert entry usable and preserves keyboard focus. | Browser routes, project and plan labels, and focus after a delayed response. |
| UX-03 | Know the next step and approve a plan | The current stage is identifiable by text or an accessible state. Each stage has a heading and gives the prerequisite for its disabled action. The user can review the contrast, recording scope, and short-channel choice before confirmation. Preview requires the current confirmation and formal execution requires its successful preview. | Four-stage walkthrough, plan details, approval receipt, and disabled-action checks. |
| UX-04 | Identify which analysis produced an output | Editing a choice or loading a different confirmation takes old evidence out of the current workflow. Previous attempts are labelled beside their results, and hidden preview evidence opens on request. The active formal action uses a preview tied to the current confirmation. | Old and current confirmation fixtures, UI state, and formal submission or absence of it. |
| UX-05 | Follow execution and keep a verified result | Running and terminal states identify the attempt. Reload restores the running attempt and keeps cancel available. A failed or cancelled preview cannot unlock the formal run. The formal export names the reviewed attempt and verifies against its snapshot. | Polling and reload fixture plus public-data run, recording counts, and verified export receipt. |
| UX-06 | Recover from bad input or a service failure | Field errors identify the input and the next correction, retaining choices. A failed guided-status or task-load request explains the failure and exposes a retry or recovery action in the UI. Expert Flow stays accessible when the guided request fails. | Invalid folder path and injected temporary failures at the project and task entry points. |
| UX-07 | Complete the guided journey with a keyboard | Tab and Shift+Tab reach controls in order. Enter or Space activates the focused control. A stage jump focuses its heading. The navigation drawer closes with Escape and returns focus to its opener. | Browser keystrokes and focus before and after polling and drawer use. |
| UX-08 | Recover from an unsupported window width | Below 900 CSS pixels, the width notice explains how to regain access. Widening the window to 900 CSS pixels restores the original route and draft. | Resize from 900 to 899 CSS pixels and back while editing a project draft. |
| UX-09 | Continue expert work and recover changes | A stale save preserves the draft. Run Monitor reaches the last output. Results table headers stay immediately below the category bar and follow horizontal scrolling. Export identifies the selected batch and provides its ZIP. | Exercise draft recovery, scroll a long run, measure header and column alignment, and verify the download. |
| UX-10 | Perceive labels, progress, and errors | Key controls have accessible names and form labels. Current stage, loading, completion, and errors have understandable text and accessible state or status semantics. The sampled states have no confirmed axe violations. | axe scans of Projects, creation, Guided analysis, the navigation drawer, and a failure state, plus accessibility tree and live-region inspection. |
| UX-11 | Complete and explain the journey as a new or assistive-technology user | A first-time researcher starts the appropriate analysis, states what approval does, identifies matching and previous evidence, and finishes or explains how to recover without coaching. A screen-reader user can follow a status change and recover from a task-load error while retaining their place. | Observed task notes with prompts, assistance, and browser and assistive technology versions. |

Record **Pass**, **Fail**, or **Pending** per check. Mark a check Pass once
every listed condition is observed. Attach the shortest reproduction and the
affected user task to failures. A wrong-project write or result, a run that
bypasses approval, or an incorrectly verified package blocks acceptance. A
blocked user journey or inaccessible core operation warrants high priority.
Friction with a workable alternative warrants medium priority. A confirmed
failure keeps the checklist open. Keep UX-11 Pending until observed sessions
provide evidence. Automated checks and an accessibility tree inspection
support the evaluation alongside those sessions.
The WebUI suite exercises keyboard interaction and axe checks for AI Settings
and AI Draft Review. Its packaged AI scenario uses a local provider fixture
in Chromium, Firefox, and WebKit. UX-11 still requires observed first-use
and screen-reader sessions.
The [automated UX-11 walkthrough](../../webui/e2e/guided-ux11-real.spec.ts)
checks keyboard navigation and recovery in the packaged WebUI. Record each
observed session separately, including the task, outcome and any assistance.

### Run the checks

Run the WebUI unit tests and Playwright suites with the API and MNE extras
available. Set the sample path to the extracted public dataset. Run the
keyboard, fault, and layout probes against the same build and save the observed
result beside the expected behavior.

```bash
npm --prefix webui run test:unit
npm --prefix webui run build
npm --prefix webui run test:e2e -- --project=chromium --project=firefox --project=webkit
FNIRS_AI_PROVIDER_E2E=1 npm --prefix webui run test:e2e -- --project=chromium ai-assistance-real.spec.ts
FNIRS_GUIDED_TEST_DATA=/path/to/public/bids-nirs npm --prefix webui run test:e2e -- --project=chromium guided-task-real.spec.ts
FNIRS_GUIDED_TEST_DATA=/path/to/public/bids-nirs npm --prefix webui run test:e2e -- guided-ux11-real.spec.ts
```

The provider test serves the packaged WebUI and uses a loopback HTTP provider
with a test credential. It checks all three AI assistance entry points and
failure recovery. The runner starts a separate project store and provider
catalog for the test.

- For UX-06, type a missing folder under a server-allowed root. Record what
  Projects says before creation and what Guided analysis reports after
  **Find recordings**. Inject HTTP 503 on the guided task status request,
  first while expanding a project and then while opening Guided analysis.
  Restore the response and try the recovery action shown on the page.
- For UX-07 and UX-08, open the navigation drawer with the keyboard, traverse
  its controls, and press Escape to check focus return. Resize between 899 and
  900 CSS pixels with a form open to check recovery. Keep focus on a link
  while a running preview reaches its terminal state.
- For UX-10, scan Projects with a populated list, the new-project form, the
  open project detail, the confirmed guided plan, the open menu and the
  task-load error. Review incomplete automated checks by inspecting the
  relevant controls and content. Keep any unresolved evidence Pending.

- Check keyboard use, reflow, focus order and visibility, target sizes, and
  status messages against criteria 2.1.1, 1.4.10, 2.4.3, 2.4.7, 2.4.11,
  2.5.8, and 4.1.3. [WCAG 2.2](https://www.w3.org/TR/WCAG22/)
- Use distinctive current and completed states with explicit stage headings.
  Guided analysis provides section jumps within one page. [USWDS step indicator](https://designsystem.digital.gov/components/step-indicator/)
- Connect each error to the affected action and help the user recover.
  [GOV.UK error message guidance](https://design-system.service.gov.uk/components/error-message/)
- Evaluate feedback, recognition of controls, and error prevention from the
  user's task. [Nielsen Norman Group usability heuristics](https://www.nngroup.com/articles/ten-usability-heuristics/)
- Combine tools with observation of participants using the interface.
  [W3C WAI guidance on involving users](https://www.w3.org/WAI/test-evaluate/involving-users/)
