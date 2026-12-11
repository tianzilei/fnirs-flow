# fnirs-flow harness entry point

Give this file to Codex, DeepSeek Harness, Antigravity, or any tool host that
can run a local command or call the fnirs-flow API. Provide the server origin,
the target project ID if it exists, and the operator's analysis objective.
Use the live action catalog and receipts to drive each step.

## Discover the live contract

With fnirs-flow running locally, set the origin for this session and read
the action catalog. For a source checkout, replace `fnirs-flow` with
`python cli.py` in the commands below.

```sh
export FNIRS_TASK_API_URL=http://127.0.0.1:8000
fnirs-flow task actions
fnirs-flow task actions --only confirm_task
fnirs-flow task read_task_state --project-id "$PROJECT_ID"
```

For a new project, inspect `task actions --only create_project` and use
the operator-approved data root. If the server reports `enabled: false`,
ask the operator for a service with Guided Task enabled or use the file
workflow below. An HTTP client can read the same catalog at
`GET /api/guided-task/actions` and retrieve one action with `?only=ACTION`.
Each entry specifies the argument schema and HTTP binding. For CLI actions
that take an input object, use `--input -` to read JSON from stdin.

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
   Get the operator's explicit approval of that plan and scope before
   supplying `approved_by` to `confirm_task`.
3. Submit the approved single-record preview and read its result. Follow
   the receipt to submit the formal run after a successful preview. Keep
   the preview and formal idempotency keys separately. Poll the indicated
   status action when a job is running.
4. Follow `export_formal` once the formal result is available. Check the
   exported project ID, run ID, verification status and package location
   before reporting completion.

## Resume after interruption

Read the latest project state and use its current `next_request`. On a
revision conflict, refresh the affected state or plan. Changes to data,
plan or approval scope can require a new operator confirmation. If a
preview or formal submission lost its response, inspect
`task actions --only recover_submission` and look up the original key
on the same project before attempting another submission. If export lost
its response, use `read_export` with the original formal run ID.

The [public API specification](fnirs_flow_public_api.md#guided-task-glm-actions)
describes the receipts, recovery actions and status fields.

## Author a custom Flow file

Use the [Flow generation guide](../../ai_flow_generation_guide.md) for
FlowGraph authoring and the live Atom catalog at `GET /api/atom-templates`.
Validate the candidate with `fnirs-flow validate flow.json`. Use the
[CLI workflow](../../README.md#cli-reference) to compile, discover,
dry-run, run and export. Review the dataset, design, parameters and
execution scope with the operator before running.
