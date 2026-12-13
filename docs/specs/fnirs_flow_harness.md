# fnirs-flow harness entry point

Give this file to Codex, DeepSeek Harness, Antigravity, or any tool host that
can run a local command or call the fnirs-flow API. Provide the server origin,
the target project ID if it exists, and the operator's analysis objective.
Use the live action catalog and receipts to drive each step.

## AI operation and final review

AI may prepare and apply a Flow, sign for the user, run analyses, inspect
results, correct errors, retry and archive. Apply the same access, validation
and consistency checks to all callers. Do not refuse an action or require
extra approval because the caller is AI.

Only export requires the user's own final review and confirmation. Show the
selected run, settings, included and excluded recordings, results, warnings,
files and any sensitive content. If the user cancels, keep the work and stop
before export. If the selection changes, show the revised contents for
confirmation. A plan or archive signature records an intermediate step.
It cannot establish that the user reviewed the export.

The person who publishes or uploads the material remains responsible for
its contents, including when AI signed on their behalf.

## Discover the live contract

With fnirs-flow running locally, set the origin for this session and read
the action catalog. For a source checkout, replace `fnirs-flow` with
`python cli.py` in the commands below.

```sh
export FNIRS_TASK_API_URL=http://127.0.0.1:8000
fnirs-flow task actions
fnirs-flow task actions --only read_task_plan
fnirs-flow task read_task_state --project-id "$PROJECT_ID"
```

For a new project, have the operator create it with an authorized data
root and pass its ID to the harness. Configure `FNIRS_ALLOWED_PATH_ROOTS`
on the server with the absolute directory roots it may access, separated by
the platform's path separator. Bind uses the project folder recorded at
creation. If the server reports `enabled: false`,
ask the operator for a service with Guided Task enabled or use the file
workflow below. An HTTP client can read the same catalog at
`GET /api/guided-task/actions` and retrieve one action with `?only=ACTION`.
Each entry specifies the argument schema and HTTP binding. For CLI actions
that take an input object, use `--input -` to read JSON from stdin.

The default catalog includes plan confirmation and run archiving.
The host catalog adds project creation. To use that catalog or create a
project through the guided API, configure `FNIRS_GUIDED_OPERATOR_NAME` and
`FNIRS_GUIDED_OPERATOR_TOKEN` on the server. Supply the separate token with
`X-FNIRS-Operator-Token` or the CLI environment when requesting
`task actions --audience host`.
Dispatch each action to its advertised method and path. Bind the active
project at the host and supply the optional creation `Idempotency-Key`
from the host using the catalog's `http.headers` metadata.
Checked writes compare the request schema and header binding as well as
the route. A rerun of the same approved plan keeps the original
`confirmation_id` and `plan_revision`. The receipt's top-level `revision`
reports the project revision used for the request.

`FNIRS_API_KEY` authenticates a client to a service configured with that
key. The CLI sends it as `X-API-Key`. A loopback service started without
a key accepts local calls. Keep the service credential in the trusted tool
environment. The browser's AI Settings JSON configures model calls from
the WebUI's AI controls. In this harness workflow, use your host's own model
context and call the ordinary task actions.

## Follow the guided Task GLM receipts

1. Read `next_request` on the current receipt and retrieve its action
   definition when needed. Carry through server-provided project, revision
   and record IDs. Fill scientific choices from the operator's instructions
   and the preflight report. Use the exact effective event labels for
   contrasts, and record the reason if short-channel regression is omitted.
2. Prepare the plan and use `read_task_plan` to review its condition order,
   contrast weights, bound data, preview record, and formal record scope.
   Submit the [operator signature](#bind-operator-approval) for this plan.
3. Submit the approved single-record preview and read its result. Follow
   the receipt to submit the formal run after a successful preview. Keep
   the preview and formal idempotency keys separately. Poll the indicated
   status action when a job is running.
4. Present the completed run for [final review](#ai-operation-and-final-review).
   After the user confirms, send only the selected formal run's `run_id`
   to `export_formal` on the Guided Task export route.
   Check the exported project ID, run ID, verification status and package
   location before reporting completion.

## Bind operator approval

Review the conditions, contrasts, and recordings in `read_task_plan`.
Use the confirmation request body from that receipt and supply a signature
in `approved_by`. Send it via `task confirm_task --project-id "$PROJECT_ID" --input -`.
For `archive_formal`, provide `attempt_id` and `archived_by`. These actions
record the supplied name and server time. A person or program can sign
without an operator token. The signature does not prove identity.

For an additional check against a saved review, use an approval file with
these fields.

- `project_id` and `approved_by` for this project and signature.
- `plan_id` and `execution_plan_sha256` from the reviewed receipt.
- `preview_record_id` and `formal_record_ids` from the reviewed receipt.

```sh
fnirs-flow task confirm_task --project-id "$PROJECT_ID" --approval "$APPROVAL_FILE"
```

The command checks the file and re-reads the current plan. A missing approval,
a different project, or changed plan or recording scope stops confirmation.
The server checks the same plan identity and recording scope again inside the
write transaction. Legacy approvals with a verified operator remain valid
for the same scope. Only continue with the preview request after a matching
confirmation. If the receipt instead asks for `read_confirmation`, verify the
saved approval is current before continuing.

## Resume after interruption

Read the latest project state and use its current `next_request`. On a
revision conflict, refresh the affected state or plan. Changes to data,
plan or approval scope can require a fresh signature, which AI can provide. If a
preview or formal submission lost its response, inspect
`task actions --only recover_submission` and look up the original key
on the same project before attempting another submission. If export lost
its response, use `read_export` with the original formal run ID.

The [public API specification](fnirs_flow_public_api.md#guided-task-glm-actions)
describes the receipts, recovery actions and status fields.

## Verify a browser trial

Capture the harness process exit code and the downloaded ZIP. Keep the
expected project, attempt and snapshot IDs from the accepted execution
receipt, and the confirmation ID and recording list from the operator's
approval. On the same machine, use the backend's configured project store
and the ZIP path returned by its export receipt. The store is set by
`FNIRS_PROJECT_STORE_DIR` and defaults to `outputs/api_projects` relative
to the server's working directory.

```sh
python -m tools.release.verify_harness_trial \
  --harness-exit-code "$HARNESS_EXIT_CODE" \
  --project-store "$SERVER_PROJECT_STORE" \
  --project-id "$PROJECT_ID" --run-id "$RUN_ID" --snapshot-id "$SNAPSHOT_ID" \
  --confirmation-id "$CONFIRMATION_ID" --execution-plan-sha256 "$APPROVED_PLAN_SHA256" \
  --record-id "$FIRST_RECORD" --record-id "$SECOND_RECORD" \
  --published-zip "$SERVER_ZIP" --downloaded-zip "$BROWSER_ZIP"
```

Repeat `--record-id` for every expected recording. Use `--include-history`
only for the corresponding export variant. The optional
`--execution-plan-sha256` also checks the independently reviewed plan digest.
The command requires a committed Guided Task formal job and its matching
signed plan or previously verified operator approval. It checks the package against
those records and compares the downloaded bytes with the server publication.
Expert Flow exports and runs without a matching approval fail this
acceptance check. Historical runs use their own archived approval when the
project has subsequently approved a different plan.

## Author a custom Flow file

Use the [Flow generation guide](../../ai_flow_generation_guide.md) for
FlowGraph authoring and the live Atom catalog at `GET /api/atom-templates`.
Validate the candidate with `fnirs-flow validate flow.json`. Use the
[CLI workflow](../../README.md#cli-reference) to compile, discover,
dry-run and run. Apply the same [final review](#ai-operation-and-final-review)
before exporting a custom Flow's results.
