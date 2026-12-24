# fnirs-flow Public API Contract

Version: 1.3.3
Updated: 2026-12-25 (includes unreleased source changes)

This document describes the public Flow schema, HTTP API, CLI, and export
artifacts. Use the [generated OpenAPI document](../../generated/openapi.json)
for endpoint parameters and response models.

## 1. Core Models

### FlowGraph

Write new Flow JSON with schema version `0.4.0` and a `flow_atoms` array.
The loader accepts versions `0.1.0` through `0.4.0` and normalizes historical
`nodes` and `type` fields. See the [JSON schema](../../schemas/fnirs_flow.schema.json)
for the complete interchange contract.

| Field | Type | Required | Notes |
|---|---|---|---|
| `schema_version` | `string` | yes | Use `"0.4.0"` for new Flows. |
| `flow_id` | `string` | yes | Unique flow identifier |
| `name` | `string` | no | Human-readable name |
| `description` | `string` | no | Free-text description |
| `flow_atoms` | `list[FlowAtom]` | yes for new Flows | Canonical atom collection. Old payloads may use `nodes`. |
| `edges` | `list[FlowEdge]` | yes | Directed edges between atoms |
| `adapter_registry` | `list[AdapterDefinition]` | no | Registered adapters |
| `metadata` | `FlowMetadata` | no | Author, tags, timestamps |

### FlowAtom

Business-level flow atom instance. `FlowNode` remains a public class alias, but
its constructor and in-memory representation use the canonical fields below.
Historical JSON fields are accepted only through
`fnirs_flow.flow.serialization.load_canonical_flow()` and the schema loading
helpers.

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | `string` | yes | Unique atom instance ID |
| `atom_type` | `string` | yes | Canonical MethodAtom type |
| `template_id` | `string \| null` | no | Reference to atom library template |
| `operation` | `string \| null` | no | Operation name |
| `evidence_refs` | `list[string]` | no | Literature evidence references |
| `category` | `MethodAtomCategory` | yes | One of: `data`, `design`, `preprocessing`, `analysis`, `output`, `validation`, `export` |
| `origin` | `MethodAtomOrigin` | no | One of: `builtin`, `evidence_derived`, `user_created`, `imported` |
| `position` | `Position` | no | Canvas position (x, y) |
| `config` | `dict` | no | Atom-specific configuration |
| `ports` | `list[AtomPort]` | no | Input/output ports |
| `adapter_bindings` | `list[AdapterInstance]` | no | Bound adapter instances |
| `execution_trust_level` | `ExecutableTrustLevel` | no | Trust level for execution |
| `readiness_status` | `ReadinessStatus` | no | Current readiness state |
| `execution_status` | `ExecutionStatus` | no | Current execution state |
| `security_status` | `SecurityStatus` | no | Security/trust state |

### FlowEdge

Directed edge between two atoms.

| Field | Type | Required |
|---|---|---|
| `id` | `string` | yes |
| `source` | `string` | yes |
| `target` | `string` | yes |
| `source_handle` | `string` | yes |
| `target_handle` | `string` | yes |
| `adapter_id` | `string \| null` | no |

### AtomPort

Input/output port on a FlowAtom.

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | `string` | yes | Port name |
| `direction` | `string` | yes | `"in"` or `"out"` |
| `schema` | `string` | yes | Port schema type (see Port Schemas) |
| `required` | `boolean` | no | Default: `true` |

### MethodAtomTemplate Parameter UI Metadata

The `/api/atom-templates` endpoint returns parameter UI metadata owned by each atom template:

| Field | Type | Notes |
|---|---|---|
| `parameter_options` | `dict[str, list[Any]]` | Fixed candidate values for select controls. |
| `parameter_specs` | `dict[str, dict[str, Any]]` | Per-parameter control metadata, including `type`, `control`, `description`, `placeholder`, `advanced`, `minimum`, `maximum`, and `range`. |

The WebUI consumes this metadata to render controls. See the
[parameter UI contract](method_atom_parameter_ui_contract.md) for defaults,
options, and legacy behavior.

### Importing a local MethodAtom

`POST /api/atom-templates/import` accepts the file's `filename`, UTF-8 text
in `content` and optional `preview` boolean. Set `preview` to `true` for a
read-only check. Submit the same text with `preview` set to `false` to
validate again and install the batch. Both calls return the list of template
IDs, names, operations, ports, defaults and implementation references.
An invalid declaration returns 422. A duplicate ID or conflicting installation
returns 409. On success, refresh `GET /api/atom-templates` and look for the
returned IDs in the top-level templates and their `variants`. See the
[example declaration and entry function](../../webui/src/features/atoms/python-template.py).

Single-file Python implementations can set `python_source` to `true` to
require a local entry function. The server also recognizes matching functions
in uploaded Python files. Set `editing_id` and `previous_sha256` together when
saving a registered implementation. Stale versions return 409. Responses
include `python_source_sha256` for managed implementations.

`GET /api/atom-templates/export?template_id=...` returns `filename`, `content`
and `sha256` for the selected Python source or JSON declaration.

`POST /api/projects/{project_id}/atom-templates/test` executes the Python
`content` with default parameters in a separate local process. An optional
`recording` must match an entry in that project's `raw-recordings` list.
Omit it for the synthetic input. Results include input and output summaries,
a short preview, log, elapsed milliseconds and source digest. This route runs
code with local file access and is intended only for trusted code.

## 2. Port Schema Types

These schemas define data type compatibility between connected atoms.

| Schema ID | Description |
|---|---|
| `DataManifest` | Discovered recording inventory and data bindings |
| `RawData` | Data loaded by a task or acquisition reader |
| `RawIntensity` | Typed raw intensity used by acquisition atoms |
| `OpticalDensityData` | Optical density used by task preprocessing |
| `OpticalDensity` | Typed optical density used by acquisition atoms |
| `HaemoglobinData` | HbO/HbR/HbT concentration data |
| `EventsTable` | Experimental events/conditions table |
| `DesignMatrix` | Statistical design matrix |
| `GLMResult` | First-level model output |
| `ContrastResult` | Estimated contrast effects and available test statistics |
| `ContrastSpec` | Contrast definition for GLM |
| `QCReport` | Quality control report |
| `ChannelSummary` | Channel-level summary statistics |
| `ROISummary` | ROI-level summary statistics |
| `RiskRegister` | Risk assessment register |
| `PackageManifest` | Reproducible package manifest |
| `StatsTable` | Statistical results table |

## 3. Adapter Surfaces

### AdapterDefinition

| Field | Type | Required |
|---|---|---|
| `adapter_id` | `string` | yes |
| `name` | `string` | yes |
| `source_type` | `string` | yes |
| `target_type` | `string` | yes |
| `transform` | `string` | no |
| `parameters` | `dict` | no |

### AdapterInstance

| Field | Type | Required |
|---|---|---|
| `definition_id` | `string` | yes |
| `parameters` | `dict` | no |

## 4. Package export

`GET /api/package-profiles` returns one entry, `reproducibility_package`.
Omit `profile` when posting to `/api/projects/{project_id}/export-package`.
Send `{}` for the current compiled plan or `{"run_id":"RUN_ID"}` for a
completed run with its original plan and results.

The general export route accepts the old `submission_package` and
`reviewer_package` names for compatibility. Both now produce the full
package and report `reproducibility_package` in the receipt. Unknown names
return 422. The Guided Task export route continues to accept only `run_id`.

### Methods and references

Use `GET /api/projects/{project_id}/results/methods?run_id=RUN_ID` to read
a saved run's verified UTF-8 report. The response lists the report in
`files` with its path, text in `data` and byte count. A partial run can
provide a report even when ZIP export is unavailable. Older runs may have
no report.

Omit `run_id` to preview the current compiled plan. A read-only import
with execution results uses the archived report. A plan preview describes
the intended analysis and cannot establish which steps ran.

### Reviewed export and local archiving

Use these POST routes under `/api/projects/{project_id}/export-package` for
the WebUI flow. The Guided Task actions `preview_export` and `confirm_export`
use the same suffixes under `/api/projects/{project_id}/guided-task/export-package`
and require an approved formal `run_id` on both requests.

1. Send `{}` for the current compiled plan or `{"run_id":"RUN_ID"}` for a run
   to `/preview`. It returns `contents`, `snapshot_id`, `run_id`, `review_id`
   and `archive_action` without publishing a ZIP. Show the file list and scope.
2. After final review, POST `review_id` and the same selection to `/confirm`.
   Include a nonblank `archived_by` signature when `archive_action` is `archive`.
   Omit it for `none` (plan) and `already_archived`. A changed review returns
   HTTP 409 with `EXPORT_REVIEW_CHANGED`. Fetch and review a fresh preview.
3. A verified run export can return a new local archive receipt in `archive`.
   Check `archive_error` independently. If present, retain the ZIP download
   and repeat the reviewed flow to retry local archiving.

Direct exports remain available separately from explicit archive requests.
Import extracts and verifies the package locally. The import status includes
`has_results` and, when recorded, `execution` with the original `run_id`,
`snapshot_id` and `record_ids`. Relink supplies raw recordings for reruns.

See the [package specification](package_profile_spec.md) for contents,
old ZIPs, import policy and size limits.

## 5. Artifact Record

An adapter artifact identifies its type, producing step, and recording.
`uri` identifies an artifact through a portable binding. A file artifact can
also carry a SHA-256 digest. Runtime writers may fill the other fields after
the adapter returns.

| Field | Meaning |
|---|---|
| `artifact_id`, `artifact_type`, `step_id` | Artifact identity, type, and producing step |
| `subject`, `session`, `task`, `run` | Recording identity when available |
| `uri`, `path`, `sha256` | Portable URI, local path, and digest when available |
| `created_at` | UTC timestamp when recorded |

## 6. ActionAttempt

A project action records `attempt_id`, `snapshot_id`, `action_type`, and
`created_at`. The saved ActionAttempt can include a design commit, readiness
checks, risks, artifacts, failure records, and metadata.

The project ActionAttempt supports `pending`, `running`, `completed`,
`failed`, and `cancelled`. A formal batch status response can also describe
a partial outcome. Per-recording execution results identify their own runs
and atom statuses within the batch.

### Project execution and run-specific export

The asynchronous project execution endpoint returns an `attempt_id` for the
whole batch. This is the `run_id` accepted by project package export. The
`run_id` values within `result.runs` identify individual recordings and
cannot select a formal package. Preview IDs also cannot select a formal package.
The formal job receipt and its committed outputs publish together. The server
can recover the receipt from the editable project bundle after local workspace
loss. Once publication starts, a cancellation request returns the recorded job
state without cancelling that publication.
Processes that share a local project store check the accepted submission
again under the project write lock. A second process can read or cancel the
same attempt. A runner publishes each formal attempt only once, and a live
preview keeps ownership until its receipt reaches a terminal state.
Each process can discover projects created by its peers. The compile read
endpoint loads the summary and its revision from the same committed bundle.
Flow and draft reads use the committed project metadata. Import and approval
records also remain readable when the disposable workspace is absent.
Rebuilding that workspace takes the same project write lock as publication.
Ordinary edits require a readable current bundle. Restoring a retained revision
can replace a damaged current bundle and preserves the damaged copy for diagnosis.
Validation, snapshots, draft edits, and design history mutations also use the
project write transaction. Package import stages its compilation separately
from the existing one and publishes the imported Flow only after it can be read.
The operating system releases project ownership when a worker process exits.
Another process can resume a formal attempt that has no committed outcome,
using the same attempt ID. Its uncommitted computation may run again.
If the editable bundle's storage budget prevents submission, the server returns
HTTP 507 with `PROJECT_BUNDLE_CAPACITY_EXCEEDED`. A formal job that reaches the
limit while committing returns the same code in its failed receipt.

`POST /api/projects/{project_id}/export-package` with `run_id` selects the
completed batch, its original snapshot, compiled inputs, and result artifacts.
An optional `snapshot_id` must match that execution. For an older run, export
can use a verified project revision with the run's execution reason, whether
that revision is still current or retained in history. Each export reads a
fixed set of committed evidence. The receipt identifies the owning
`project_id`, selected `run_id`, and `snapshot_id`. The default package
contains evidence for that run.
If a verified single-run package already matches that evidence, publication
returns the existing package and preserves its bytes. The service derives
the expected member digests from the original run using the same portability
rules as publication, so a matching package can be reused before ZIP creation.
Concurrent publishers use the same publication lock and reuse an equivalent
package once it is visible. The relink timestamp is publication metadata.
An explicit export can rebuild a missing or invalid package when the original
execution evidence verifies. A failed source check returns an error before
the published package can be reused or replaced.
An explicit `include_history: true` adds project snapshot and attempt history
and publishes a separate package from the history available to that request.

`GET /api/projects/{project_id}/export-package?run_id=...` verifies
the single-run package already published for that formal run. Add
`include_history=true` to retrieve the separately published history package.
Earlier packages at the original storage path are found when their verified
contents match the requested history setting. Both publication and lookup
return the verified package path, project ID, run ID, snapshot ID, and contents.
Verification compares the packaged Flow, snapshot, execution summary, and
provenance. Lookup also checks the identity against the committed job when
the project has one.
Their `run_evidence` contains `include_history`, the number of primary result
tables, and `result_tables_sha256`. The map covers each completed recording's
channel results CSV and the channel group summary CSV. It uses the hashes
checked against the ZIP and its manifest. For maps larger than 4 KiB, the
receipt returns the scope and table count, with the hashes still available in
the ZIP manifest.

`run_evidence.method_evidence` reports the recorded `confirmation_id` and
`execution_plan_sha256` when the archived approval matches the project and
the completed recording scope. It also lists each recording's actual
`short_channel_status` from the archived `guided_short_channel` step. Legacy
packages can return null for either approval identity or for a missing or
ambiguous step. If the recording list exceeds the remaining 4 KiB detail
budget after the table hashes, `recordings` is null. The complete record is
in the package's `action_attempt.json`.

A missing package of the requested scope returns
`RUN_EXPORT_NOT_FOUND` (404). Invalid contents or a mismatch in project, run,
snapshot or the scope of a separately published package return
`RUN_PACKAGE_INVALID` (409). A package replaced during verification returns
`RUN_PACKAGE_CHANGED` (409) so the client can retry the lookup. This read
leaves the original run and published package intact. It remains available
after a restart or while the source run archive is unavailable.

An export of the current compilation captures its Flow and artifacts under the
project write lock. The returned package remains available after another
process rebuilds the disposable workspace.

`POST /api/projects/{project_id}/attempts/{attempt_id}/archive` explicitly
moves one verified inline formal archive into the local project store's
`.run_archives` directory. It returns the same run and snapshot IDs, the
archive path, its SHA-256, and the original `archived_by` and `archived_at`.
The request requires a JSON body such as `{"archived_by":"Researcher"}`.
Legacy archives can have null signature fields. The project retains its job receipt and an
archive reference. A repeat request verifies and returns the existing
archive. When transferring a project with archived runs, transfer the
referenced files under their original SHA-256 filenames. Export by run ID
verifies those bytes before opening the archive.
Full attempt results identify the saved archive with `run_archive_sha256`
and leave the detached artifacts' local paths empty.

### Event sample boundaries

The task reader assigns each onset to the sample bin containing it. Positions
within 10⁻⁸ samples of an integer use that integer to correct floating-point
roundoff. An impulse before the first stored sample stays outside the recording.
A block ending at or before zero contributes no samples. For a block crossing
zero, the design and preview start at zero and round only the observed duration
to samples, with a minimum of one. The audit preserves the original onset.

### MNE task GLM noise model

OLS uses a single scaled design SVD for coefficients and their standard errors.
For exact fits the Python result retains beta and returns NaN for each undefined
coefficient t statistic. The summary identifies those original channels under
`data_quality.not_estimable_channel_indices`.


Set `config.noise_model` to `ar1` on the `first_level_glm` Atom of a current
Flow to fit Prais–Winsten AR(1) on a contiguous recording. The default is OLS.
For AR(1), the GLM summary lists channel indices and their estimated autocorrelation
in the same order. The estimator is bounded at ±0.99. Channel contrast tables
include standard errors, t statistics, two-sided p values, and residual degrees
of freedom. With a perfect fit, the effect remains available and undefined
autocorrelation, t statistics, and p values are represented as JSON null.
Undefined contrast statistics are empty in CSV. ROI means use channel effect
estimates.

### Guided Task GLM actions

Tool-capable clients can discover 17 model actions at
`GET /api/guided-task/actions`. Each entry contains its argument schema and
HTTP binding. The host supplies `{project_id}` for the active project. Use
`?only=ACTION` to retrieve one entry. The authenticated `?audience=host`
catalog also includes `create_project`. The host catalog and project creation
require the `X-FNIRS-Operator-Token` header. The host binds the optional
`Idempotency-Key` header for `POST /api/guided-task/projects` using the
metadata in `http.headers`. The creation key is separate from model arguments.

Configure `FNIRS_ALLOWED_PATH_ROOTS` on the server to authorize existing
absolute data folders. The server checks the resolved directory, including
symlink targets. `bind_task_data` accepts only the revision and uses the
project's saved folder.

The default catalog exposes `confirm_task` and `archive_formal`. Supply the
operator signature in `approved_by` or `archived_by` respectively. Each accepts
a nonblank name of up to 200 characters. The server records the name and time
without authenticating the signer. The plan and recording scope must still
match at commit time. A new confirmation records `approval_method` as
`operator_signature` and leaves `operator_verified` false. Previous token-verified
confirmations remain usable for their original scope. Unsigned legacy approvals
require renewal. The CLI accepts action JSON via `--input` or a confirmation
file via `--approval`. Guided projects use the preview
and formal routes. The generic `POST /execute` returns
`409 GUIDED_EXECUTION_REQUIRED`. [Operator approval workflow](fnirs_flow_harness.md#bind-operator-approval)

An unbound task identifies `bind_task_data`. A project revision conflict
identifies the read-only `read_task_state` action so the host can refresh
the current revision and state before making another write. An eligible
empty project identifies `start_guided_task` with the current revision and
asks the caller for its chosen `mode`. Compact
receipts for active jobs identify the matching `read_preview` or
`read_formal` request. A successful confirmed preview identifies
`start_formal`, with its preview ID and confirmation ready to use.
When the confirmation is current and the required preview is unavailable
or unsuccessful, formal submission returns `TASK_PREVIEW_REQUIRED`.
Its next action reads the status of a matching preview or reads the
current confirmation to recover the approved preview scope.

The CLI prints the action catalog and successful action responses as compact
JSON. One `fnirs-flow task actions` call lists the guided actions and their
argument schemas. Use
`fnirs-flow task actions --only read_task_plan` to retrieve just the schema
and HTTP binding for the selected action. Its view defaults describe the
CLI behavior. A filtered response can also include status wait fields or
creation recovery capability.

A session can keep one catalog response as a local reference. Receipts with
an explicit `next_request` carry the action and the arguments known at that
point. Guided writes still use the live server definition at dispatch.
Refresh a reference entry when the required action is missing or the
service reports a contract change.

`fnirs-flow task actions --output FILE` saves the complete listing to a new
JSON file. It also accepts `--only` to save one action definition. The file
includes the CLI's view defaults and the full action descriptions. If the
terminal overview exceeds 8 KiB, it omits action descriptions and redundant
string types on string enumerations. If necessary it also omits HTTP
argument mappings, then routes without header requirements. All action
parameter schemas remain available. Use `--only ACTION` for the full
entry in the terminal. Standard output reports whether guided tasks are
enabled, the number of saved definitions, the file path, and the SHA-256
of the saved bytes. Existing files are rejected before the catalog request.

`fnirs-flow task actions --only ACTION --from FILE` selects a definition
from a saved catalog without a server request. It can save the filtered
listing with `--output`. The result describes the saved snapshot.
Use a live `task actions --only ACTION` query when checking current
capabilities such as creation receipts or status wait limits. Guided
action execution always resolves its contract from the running service.

The caller can set `FNIRS_TASK_API_URL` to the running local service origin
for a session or script. `--api-url` takes precedence. The default origin
is `http://127.0.0.1:8000` when neither is set. The CLI validates both
forms as local loopback origins.

When a trusted tool host has an approved project and a published formal run
ID, its handoff can name the exact read:
`fnirs-flow task read_export --project-id PROJECT --input '{"run_id":"RUN"}' --output FILE`.
For a session that has the original submission key, use
`recover_submission --read-export` with that project's key.
Supply credentials at the trusted tool call boundary. A host that dispatches
the GET itself should bind the project and run to the operator's approval,
permit only the selected read, and authenticate to the regular product
endpoint. Treat HTTP 401 from the local service as a local authentication
failure and surface it to the operator. The provider's inference status and
local project authorization are separate.

`--input` accepts a JSON file, an inline JSON object, or `-` to read the
object from standard input. Put action-specific arguments such as
`record_id`, `attempt_id`, and `view` in the object. An existing file takes
precedence when its name resembles inline JSON.

For `create_project`, `--name NAME` and `--data-root DIRECTORY` supply
the `name` and `data_root` fields. For `export_formal` and `read_export`,
`--run-id RUN` supplies `run_id`, and `--run_id` is an alias. These flags
can be combined with `--input` for other fields. If a field appears in both
places, its values must match. A conflict or an option used with another
action fails before any HTTP request.

Use `read_task_state` with a `record_ids` array to inspect specific bound
records in a single read. The HTTP request uses repeated `record_ids` query
parameters. The response identifies the project and revision and includes
an ordered `inspections` entry for each requested record. Each entry
contains the same diagnostic and event fields as single-record preflight.
Use distinct, nonempty IDs from the bound record list. Choose either
`record_id` or `record_ids` for a request. A concurrent project revision
change returns HTTP 409. The plan preparation action still checks the
effective model and complete formal scope before confirmation.

`task read_task_state --preflight --output FILE` saves a full preflight
result in a new JSON file. With supplied `record_id` or `record_ids`, the
CLI reads the requested selection once. With no selection it uses the
versioned `GET /api/projects/{project_id}/guided-task/read/v1/preflight`
route to obtain `state` and `batch_preflight` from one project revision. The service
checks the revision after inspecting the records. The CLI checks the
project, revision and record order before returning a preparation request.
When the server does not offer the versioned read, the CLI reads the
bound list and batch separately and checks that they match. Authentication
errors and revision conflicts stop the combined read.
When the returned batch disagrees with its state, the saved state includes
the appropriate `preflight_status` diagnostic.
Standard output identifies the saved file and its SHA-256. Use
`read_task_state --output FILE` to save the ordinary state or scoped read.

Preflight returns HTTP 422 with `TASK_RECORD_UNAVAILABLE` when a supplied
`record_id` cannot be inspected in the bound project. The detail includes
the supplied ID and a same-project `read_task_state` request with empty
arguments. The read lists the bound records. Match the operator's intended
recording to an exact ID from the list before retrying preflight.

When recordings are bound and there is no prepared plan, `read_task_plan`
returns HTTP 409 with `TASK_PLAN_NOT_PREPARED`, `current_revision` and a
same-project `read_task_state` request. Supply the authorized `record_id`
to preflight the recording. The resulting receipt provides the preparation
request for the authorized scientific choices. Reading the missing plan
leaves the project revision unchanged.

The CLI runs `read_task_state`, `read_task_plan`, `read_confirmation`,
`read_preview`, `read_formal`, `recover_submission`, and `read_export`
through versioned read endpoints when the local service supports them.
This combines action resolution and the resource read into one GET. The
same handlers check the current request's credentials, guided task
availability and project scope. A successful reply without the read
version signal, or an absent endpoint, sends the CLI back to live catalog
discovery. A credential, project, or run rejection remains a rejection.
Writes use the live catalog and the existing workflow authorization checks.

When a host validates named action arguments, report unknown and missing
field names and the supplied action's allowed fields. Ask the caller to
correct the request before dispatch. When the operator has explicitly
authorized a particular contrast and preview scope, a host can report
the mismatched fields and their exact authorized values before sending
a write. Accept a corrected call only when its arguments match the
authorization. If an intended value lacks authorization, ask the
operator to confirm it. Scientific settings such as the effective
short-channel threshold are verified in the prepared plan.

The `bind_task_data` tool accepts only `revision` and binds from the
project's registered data root. Follow the server's `next_request` to get
the revision. The tool schema forbids additional properties. The CLI
reports missing, unknown and allowed argument names before dispatch.

For a CLI caller that intends to inspect the entire binding, use
`fnirs-flow task bind_task_data --preflight` with the usual project and
revision arguments. The CLI reads all bound records in one batch after it
verifies the binding receipt. If the binding response is lost, a versioned read
checks the original request fingerprint and committed revision before inspecting
the ordered records. A repeated recovery read in the same server process can
reuse a successful result after checking the exact workflow and ordered input
contents. The server runs a fresh inspection when it cannot verify all input
dependencies or the inputs exceed the reuse size limit. With older servers, the
CLI reads the binding and batch separately.
It returns the binding plus `batch_preflight` when the batch matches the same
project, revision and ordered record list. The `completed` status provides a
prepare continuation with the verified revision, and the caller chooses the
preview record and scientific values. With `diagnostics`, inspect the attached
results before preparing.

Add `--output FILE` to save the binding and preflight response to a new JSON
file in the same invocation. If the destination becomes occupied after the
binding request, the CLI keeps the existing file and reports `write_failed`
along with the binding revision and preflight status.

If a follow-up to a confirmed binding cannot be verified, the CLI returns the
binding with `preflight_status` and its original next request. A rejected
follow-up GET also includes `preflight_http_status`. A recovery conflict returns
an error before exposing a preflight result. Continue by reading
`read_task_state` for the same project and intended recordings. Check
`preflight_status` before preparing.

Use `prepare_task` to submit the inspected record and revision, the exact
condition labels, and the short-channel policy. The prepared plan reports
the effective threshold and condition set. `/prepare` returns 422 for
extra request fields such as `short_distance_mm`, `retention`, and
`retain_conditions` before preparing a new revision.

Use `confirm_task` with `plan_id`, `approved_by`, `preview_record_id`, and
`formal_record_ids` for the project in the request path. `view` is a query
argument. Additional body fields such as `project_id`,
`execution_plan_sha256`, or `approval_id` return 422 before saving an
approval. The server still checks the exact current plan and record scope
inside the write transaction.

Start with `POST /api/projects` using `name` and the approved local
`data_root`. Project names accept ASCII letters, digits, spaces, underscores,
and hyphens. A description containing a machine-local path returns
`PROJECT_DESCRIPTION_NOT_PORTABLE` (422) before project creation. The
continuation request keeps the same name and data root. The caller can
omit the description or supply portable prose. Successful creation returns
`next_request` for `start_guided_task` when guided tasks are enabled. It
binds the new project and its current revision. The caller supplies the
operator's chosen `mode`.

The optional `Idempotency-Key` header binds a key to the project name,
description and data root after trimming whitespace from the root.
Clients that omit the header use ordinary project creation. Replaying those inputs with the same
key returns the original project. Changed inputs with that key return
`PROJECT_CREATION_CONFLICT` (409). To read an accepted creation, send
the same header to `GET /api/projects/creation/receipt`. A key without a
published project returns `PROJECT_CREATION_NOT_FOUND` (404). A receipt
for a project advanced beyond its initial revision directs the caller
to `read_task_state`. Creation receipts are persisted in the local store.

On a service that advertises creation receipts, `task create_project`
uses a fresh key unless `--creation-key KEY` supplies one. If the response
is interrupted, the CLI reads the receipt with that key and checks the
saved inputs. It sends one creation POST. Use
`task recover_project_creation --creation-key KEY` to read the receipt
in a later invocation. Keys use 16 to 128 ASCII letters, digits, underscores
or hyphens.

The following routes are relative to
`/api/projects/{project_id}/guided-task` unless given as an absolute path.

| Step | Request and response |
|---|---|
| Start | `POST` with `mode` (`own` or `example`) and the project `revision`. |
| Bind | `POST /bind` with the returned `revision`. The response identifies the bound records, the current revision, and a `next_request` that asks the caller to select a record for preflight. |
| Preflight | `GET ?record_id=...` reports raw and effective events, exclusions, the short-channel count, and diagnostics. An unbound task returns `TASK_DATA_UNBOUND` with the exact bind request. A preflight without blockers supplies a `next_request` for plan preparation, with the record and revision filled in and the scientific choices left to the caller. |
| Prepare | `POST /prepare` with `revision`, `record_id`, `positive`, `negative`, and `short_channel` (`apply` or `omit`). When omitting short-channel regression, include `omission_reason`. The response contains the committed revision, effective `plan_id`, `data_sha256`, ordered conditions and contrast weights, and preview and formal record IDs. Each record includes its dataset-relative recording and event table paths. The read-only `read_task_plan` action calls `GET /plan`. Both responses include a `next_request` for confirmation using the prepared plan and scope. The caller supplies the signature in `approved_by`. |
| Confirm | `POST /confirmation` with `plan_id`, `preview_record_id`, `formal_record_ids`, and `approved_by`. The response contains the `confirmation_id` inside `confirmation`. The read-only `read_confirmation` action calls `GET /confirmation`. |
| Preview | `POST /previews` requires the approved `record_id`, `confirmation_id`, and an `idempotency_key` before queueing work. Poll the returned `status_url`. Use `cancel_preview` to cancel that project's approved preview. A completed preview supplies artifact URLs and the formal submission request. |
| Run | `POST /runs` with the completed `preview_id`, the same `confirmation_id`, and a separate `idempotency_key`. Poll the returned batch `status_url`. |
| Export | `POST /export-package` accepts only the approved formal `attempt_id` as `run_id`. `GET /export-package` takes the same ID in the query to recover the saved single-run package. Check the project, run, snapshot, and `verified`. Read `run_evidence` for the scope and result table checksums. |

The `archive_formal` action takes `attempt_id` in the path and only `archived_by`
in the JSON body. Guided formal status and operator archival use `/attempts/{attempt_id}`
and `/attempts/{attempt_id}/archive` within the Guided Task prefix. They
require a formal Guided run owned by that project. Guided export and
archival also verify the stored approval. Extra Guided export fields such
as `profile`, `snapshot_id`, `attempt_id`, and `include_history` return 422.
The expert workspace uses the project-level attempt and package routes.

If the CLI loses the startup response, `start_guided_task` reads the same
project's guided state within `--timeout`. It returns `startup_state_recovered`
with the bind request when the active mode matches, the revision advanced
exactly once and the bind request belongs to that project and revision.
While the project is inactive at the starting revision, the CLI continues
read-only polling. It sends the original startup POST once.

The read-only `read_task_history` action calls `GET /history` with the project
ID. It lists guided previews and confirmed formal attempts in descending
creation order, six per page. Pass `next_before` as `before` to continue
within the same project. Each entry includes its recorded status,
completion time, and available recording counts. The completed recording
IDs are included when the full list fits the history receipt. For a
snapshot with short-channel regression enabled, the receipt counts
recordings with a completed short-channel step.

For a formal batch, compare `snapshot_design` and the recorded confirmation
ID when selecting a historical run. The design is read from the batch's
own saved Flow snapshot, including after its evidence has been archived
or the editable Flow has changed. An unavailable snapshot yields a null
design. A fully successful formal run with a matching snapshot design
offers `export_formal` in `next_request`. Use it after identifying the
authorized run. A completed formal row with the expected terminal counts
and snapshot supplies the evidence needed for this step. When selection is
by design, check the remaining pages for matches and obtain a run ID
selection if more than one run matches. Other entries offer their compact
status request. The export endpoint verifies the original evidence and
reports missing or invalid archives.

`POST /prepare`, `GET /plan`, `POST /confirmation`, and `GET /confirmation` accept
`view=receipt`. The preparation receipt includes the resolved parameters,
condition counts, contrast, short-channel policy, and record IDs. Its
`details_url` returns the full current plan with the per-file digests.
Match the `plan_id` if reading those details in a later request. The
confirmation receipt includes the stored approver, approval time, plan
identity, data and execution digests, approved record scope, and next request.
Use its `details_url` to read the saved plan and its current
authorization status. The named CLI uses the receipt view for
`prepare_task`, `read_task_plan`, `confirm_task`, and `read_confirmation`
when supported. Use `"view": "full"` in the action input for the full
response. The HTTP default is full.

`POST /confirmation` returns the saved approval and its committed project
revision. Repeating an identical, still-current approval returns the same
approval ID and the revision observed during that request without a new write.
If a newer project revision is observed before the response, both views
return HTTP 200 with `next_action: "read_confirmation"` and a same-project
GET in the requested view. Follow the read and verify the approved plan,
approver, and recording scope before using its preview request.

If binding loses its response, the CLI compares the saved `guided_write_sha256`
and committed revision with the submitted request. With `--preflight`, the
versioned lookup also returns the verified batch. If preparation loses its
response, the CLI reads the saved fingerprint and effective plan together
from the same project. The read takes
the original base revision, the request SHA-256 and the requested view. It
reports `pending` while the project is still at the base revision. A saved
preparation returns its fingerprint and a plan for the exact committed revision.
A different write or a revision change returns a conflict before delivering a
plan. With an older server, the CLI reads the task state and plan separately.
Each invocation sends one POST and the recovery reads share one `--timeout`
budget. A rejected or expired lookup requires review with `read_task_state`
or `read_task_plan`. The operator still confirms the verified plan and record
scope.

After a transport interruption on `confirm_task`, the CLI reads the confirmation in the
requested view and retries a `missing` response within `--timeout`.
It checks that the confirmation is current and matches the
project, approver, plan ID, preview recording, and full formal recording
scope. A match returns the saved confirmation with
`confirmation_recovered: true`. Each invocation sends at most one
confirmation POST. If the read times out or verification fails, use `read_confirmation` and
check the current plan and scope before proceeding.
The recovery flag appears first in a recovered confirmation, and the result
preserves the requested view.

The confirmation read reports `missing`, `stale`, or `current`.
Both response views supply the preview request when the confirmation is
current. Preview submission checks the confirmation and its scope again.
The confirmation status and revision come from the same read. If the revision
advances during verification, the server repeats the read once. If the
revision advances again, both views return `PROJECT_REVISION_CONFLICT` (409)
with a same-project `read_confirmation` GET for the same view. The conflict
carries neither a confirmation nor a preview request.

After a lost submission response, `GET /submission?idempotency_key=...`
finds the accepted attempt. Repeating the same submission returns that
attempt. A key reused for a different confirmation or operation is a
conflict. Changes to the compiled analysis, bound inputs, or approved scope
require a fresh confirmation. A revision change with the same effective
plan and inputs preserves the confirmation.

On an interrupted preview or formal POST response, the named CLI looks
up the original key. It retries the read within `--timeout` when the
server reports `TASK_SUBMISSION_NOT_FOUND`. It checks the project,
confirmation, submission scope and key digest before returning the
original receipt with `submission_recovered: true`. If the lookup
times out, use `task recover_submission` with the original project and
key to check acceptance again. Each invocation makes at most one
submission POST.

If `task export_formal` loses its response, it performs a read-only lookup
for the same project and single-run package. The `export_formal` and
`read_export` tools accept only `run_id`, and the CLI checks the returned
contents for history entries. It retries the lookup within `--timeout`
when the server reports `RUN_EXPORT_NOT_FOUND` or `RUN_PACKAGE_CHANGED`.
A matching verified package returns `export_recovered: true`. The CLI
makes at most one export POST per invocation. If the lookup times out,
use `task read_export` with the same project and `run_id` to check
publication again later.

The CLI repeats an interrupted recovery read within its existing lookup
budget. This applies to startup, confirmation, preview and formal
submissions, and export. All retries use the same read request and retain
the original project, approval and run checks. A recovered submission can
already be complete. Its next request reflects that status, and the same
attempt ID can still be used to read or save the complete result.

The CLI retries interrupted action discovery within its own `--timeout`
budget. A read-only action gets a separate budget after discovery. This
includes state, plan, confirmation, history, submission and export reads.
Retries use the same project, path and query string, including any history
cursor. The CLI reports HTTP rejections from these standalone reads
immediately. On timeout, retry the same action with the original project
and arguments.

`fnirs-flow task read_preview --wait` and `fnirs-flow task read_formal --wait`
poll the selected attempt up to the `--timeout` budget after action
discovery. They return the attempt's actual status, one of `completed`,
`partial`, `failed` or `cancelled`. Inspect that field before starting the
next step. Both a single status read and a wait repeat the same GET after
a transport interruption within the read budget. The CLI checks the
returned attempt ID and, when supplied by the server, the project ID.
HTTP rejections are reported directly. On timeout, read the same attempt
ID again.

The `read_preview` and `read_formal` GET routes also accept optional
`wait_seconds` between 0 and 5. The default is 0. A server worker that is
executing the requested job can keep the GET open until the job reaches a
terminal state or the interval expires. If another worker owns the job,
the route returns its current status. The timeout leaves the job running.
Project scope, authentication and receipt views apply to both forms of the GET.
The action catalog advertises `status_wait_max_seconds` when selecting a
single status or submission action with `only`. A selected status action
includes the `wait_seconds` argument. CLI `--wait` uses this capacity within
its remaining timeout and repeats regular reads when the capability is absent
or the server returns a pending receipt early.

A native tool host can read the selected status action once per connection.
After a submission is accepted, check the project, attempt, confirmation,
scope, submission digest and status route against the original request. Use
the advertised interval within the remaining wait budget on that same status
GET. Give the model the validated terminal receipt, or the accepted receipt
and original attempt ID if the wait stops early. The model continues to issue
the formal submission and export calls using the current receipts.

After verifying that the approved preview completed successfully, a native host
can bind `preview_id` and `confirmation_id` from its `start_formal` continuation.
The continuation must name the same project, accepted preview and confirmation.
The host can expose only a fresh `idempotency_key` and the optional `view` to the
model, and reject any override of the bound identifiers. Send the complete
request to the regular formal endpoint. The service still compares the submitted
confirmation with the current frozen plan before accepting a job.
Confirmed preview and formal admission capture the project revision before
reading the confirmation. If a competing write advances the revision, the
service rechecks the same confirmation under the project write lock. The
request can proceed when the approval and effective plan still match. If the
plan or approval has changed, the endpoint returns
`TASK_CONFIRMATION_STALE` (409) before creating a new attempt or reserving
its submission key. A replay of an already accepted key can still return
the original receipt.

When a confirmation, preview, or formal submission returns
`TASK_CONFIRMATION_STALE`, its `next_request` names a same-project
`read_task_plan` GET with the receipt view. Review the returned scope,
contrast, and effective plan fingerprint before obtaining any required
approval. The error continuation is a read; it carries no write arguments or
replacement submission key. If the plan read itself fails, the API returns
its diagnostic without asking the caller to repeat that same read.

When an operator has already authorized a specific bound cohort, a native host
can read its batch preflight after the bind response and forward both receipts
in one tool result. Check that the returned project and revision match that
binding and that the inspections cover the authorized records. Forward any
diagnostics to the caller and keep the preflight action available when the read
fails or returns a different revision. The model reviews the inspections and
still sends the prepare and confirmation requests explicitly.

`fnirs-flow task start_preview --wait` and `fnirs-flow task start_formal --wait`
submit once and then wait for the accepted attempt. The CLI checks the project,
attempt, confirmation, submission scope, key digest and status path before using
the receipt. If the submission response is interrupted, it looks up the original
key first. The status read gets its own `--timeout` budget after acceptance. During
this wait, an interrupted read or HTTP 502, 503 or 504 retries the same status
route for the accepted attempt.

Guided CLI GETs also retry HTTP 502, 503 and 504 within the current read
budget. This covers independent status reads, same-key recovery, and
published-package reads. Retries preserve the project and the original key
or ID. Authorization and scope rejections are returned immediately. For
guided writes with an existing receipt-verification path, an HTTP 502, 503
or 504 also triggers a read-only lookup of that write's original receipt.
The CLI sends one POST per write. It reports an unverified outcome when the lookup
cannot establish the original project, key, revision, or run as applicable.

An exhausted status wait returns the accepted receipt with `wait_status` set to
`timed_out`. Another status rejection returns it with `wait_status` set to
`status_unavailable` and the response code in `wait_http_status`. The command
returns exit code 0 for either receipt. Continue with `read_preview` or
`read_formal` using its `attempt_id`. A successful command can also return a
terminal `partial`, `failed` or `cancelled` status. Check for `completed` and use
the terminal receipt's next action before advancing. A receipt or status response
with a mismatched identity is rejected.

For AI-assisted workflows, follow the
[final export review](fnirs_flow_harness.md#ai-operation-and-final-review).
The export API and CLI do not prompt for that review. A tool host should
read the completed result, let the user check the selected contents and
confirm export, then call `export_formal`. Automatic export at submission
time skips this opportunity to review the completed run.

To opt in to a single-run package for the successful formal run, use
`fnirs-flow task start_formal --wait --export-on-complete` or
`fnirs-flow task read_formal --export-on-complete`. Add `--wait` to the read
to wait for that same run. The CLI checks the formal scope, project, run ID,
confirmation, snapshot and successful record counts against the export
continuation. It sends the regular single-run export request once. A lost
export response is recovered by reading the saved package for the same run.

The command returns the formal status plus `export_status`. A completed export
includes its `export_receipt`. The CLI preserves the formal status for
`not_ready`, `unverified` and `unavailable` outcomes. A rejected export also
includes `export_http_status`. If export publication is uncertain, use
`task read_export` with the same project and run ID.

Use `--output FORMAL.json --export-output EXPORT.json` with `--export-on-complete`
to save the formal status and the full verified export receipt to separate new
files in one invocation. Standard output keeps the status and a bounded
`export_receipt` summary with its own `details_status`, file path and SHA-256.
Check `export_status: "completed"` and `export_receipt.details_status: "saved"`
for delivery. The command checks both destinations before contacting the
server. A local export receipt write error preserves the formal status and
returns a same-run `read_export` GET. Supply a new destination to
`task read_export --output FILE` in that case. With only `--output`, the CLI
saves the formal status and includes the full export receipt in standard output.

`task export_formal --output FILE` and `task read_export --output FILE`
save the full verified single-run export receipt to a new JSON file. The
CLI checks the destination before the request and never replaces an existing
file. Standard output includes the run and snapshot IDs, package path, plus
`details_path` and the saved JSON file's SHA-256 in `details_sha256`. After a
successful save, standard output also includes a bounded summary of the
available `run_evidence`. It shows the history scope, result table count,
confirmation ID, execution plan SHA-256, and the completed short-channel
count when the server supplies the per-record evidence. The saved JSON
contains the server's full verified receipt, including any per-record
evidence and result table hashes. If the local write fails after export,
`details_status` is `write_failed` and the
exported run identity remains available for a later `read_export`. A response
without a matching project or package path has `details_status` set to
`unavailable`.

To recover a published package using the original submission key, call
`fnirs-flow task recover_submission --read-export` with the original project
ID and `idempotency_key`. The CLI verifies the saved project, key digest,
formal run, confirmation and snapshot, then reads the published single-run
package by its run ID. The operation only issues GETs. The original submission
receipt stays in the output. The `export_status` describes the lookup outcome.

- `available` includes a verified `export_receipt` for the original run.
- `missing` means the scoped package lookup returned `RUN_EXPORT_NOT_FOUND`.
- `not_ready` means the recovered job is a preview or has yet to complete successfully.
- `unverified` means the receipt or package evidence could not establish the original run's scope.
- `timed_out` or `unavailable` means the lookup could not finish or the service rejected it.

Pass `--output FILE` to `recover_submission` to save the full recovered status
to a new local JSON file. With `--read-export`, the file also contains the full
package lookup receipt or its outcome. Standard output contains a brief status,
the path in `details_path`, and the SHA-256 of the saved file in `details_sha256`.
For an available package, it also includes the verified package identity and
path. When the evidence fits in the CLI's 8 KiB receipt budget, standard output
includes `export_receipt.run_evidence` with the verified result-table count,
confirmation, frozen plan SHA-256 and completed short-channel recording count
when available. The full record evidence and result-table hashes are retained
in the file. An existing output file is preserved. The option requests the full
view when the input specifies `"view": "receipt"`.

The five actions `start_preview`, `read_preview`, `start_formal`,
`read_formal` and `recover_submission` accept `view=receipt` as a query
parameter. Pass it as `"view": "receipt"` in the named action's input JSON.
The model-facing `start_preview` takes `record_id`, `confirmation_id`
and `idempotency_key`. The model-facing `start_formal` takes
`preview_id`, `confirmation_id` and `idempotency_key`. The host binds
the project in the path. The action definitions reject extra arguments,
and the HTTP routes return 422 for extra body fields before accepting a
job. A submission key is scoped to a project, confirmation and specific
preview record or successful preview ID. Reuse with that same intent
returns the existing attempt. Reuse in the same project with a changed
intent returns 409.

The result identifies the same attempt, its confirmation, snapshot,
submission scope and status, and includes counts and per-record outcomes.
For tool hosts presenting terminal results, forward the product receipt
to expose each record's outcome and its short-channel status in one read.
The CLI defaults to the receipt view for these actions when the server offers
it. When a status receipt would exceed 8 KiB, the server omits step diagnostics
first and then per-record rows if needed. It keeps run identity, counts and
the read-only details request. Use the full view for complete diagnostics
and file-level result details. Read `short_channel_status`
for the outcome of the short-channel step. The preview field describes the
selected record and contrast. A successful confirmed preview supplies the
formal submission request. A successful formal batch supplies the export
request by run ID. Verify the export response before treating it as delivered.

After a submission is accepted, a host may poll its same-origin,
project-scoped status path within a read budget. Match the project,
attempt, confirmation and scope before forwarding a terminal receipt.
If that budget expires, return the accepted attempt ID so polling can
continue. The terminal receipt carries the product's next request for
a successful preview or a fully completed formal run.

A native tool host may use a provider's named tool choice for
`prepare_task` after it has verified the authorized batch preflight and
the user has supplied the recording and analysis choices. The host still
validates all arguments against the live action catalog and the current
project scope.

For an integration that has verified named selection for its specific model
version, the host can request `start_formal` once after validating the
successful preview and original confirmation. The model still supplies the
formal arguments. A provider response can ignore the requested name, so the
host validates the proposal before dispatch. When the provider explicitly
rejects the optional `tool_choice` parameter before returning a tool call,
the host can retry inference with automatic selection in the same project
and stage. If a local formal POST was already sent, use the original
submission key to recover its receipt.

Full responses for guided submissions and status reads supply the same
`next_request` before the detailed result. Use its `body.run_id` for formal
export. This is the attempt's top-level `attempt_id`. Each
`result.runs[].run_id` identifies an individual recording. Partial, failed
and cancelled jobs have no export continuation.

Terminal guided jobs also provide a read-only `details_request` for the
same attempt, including partial, failed and cancelled jobs. It carries
the named `read_preview` or `read_formal` action, scoped path and arguments
for the full view. Both views and same-key recovery return this request
before the result. A completed job's `next_request` continues to describe
the authorized workflow step.

To keep full results in a local file, pass `--output FILE` to
`task read_preview` or `task read_formal`. For a terminal receipt, reuse
`details_request.arguments`. While a job is active, reuse the arguments
of its status `next_request`. The file option requests the full view even
when those arguments contain `"view": "receipt"`. The CLI prints a brief receipt containing the file path, status,
counts and next request. When the recording summary fits, the receipt
includes the same per-record status, short-channel status and failure fields as
`view=receipt`. Larger summaries use counts and the file reference. The
file contains the full response JSON. Use a new path for each output file.

`task start_preview --wait --output FILE` and
`task start_formal --wait --output FILE` save the verified terminal status
of the submitted attempt. The CLI checks for an existing destination or a
missing parent before submission. It requests the full view when the server
supports it and uses that view during same-key recovery and status waiting.
The response reports `details_status: saved` after writing the file. If the
wait ends before the full terminal status is available, it preserves the
accepted attempt and reports `pending`, or `unavailable` for an incomplete
terminal view. If a local write fails after acceptance, it reports
`write_failed` with the original attempt ID and submission identity. An
existing file is preserved. An explicitly requested `--export-on-complete`
still uses the verified formal result for its separate export check.

Use `status_url` or `view=full` to retrieve the detailed step results
and artifact references. Direct HTTP requests and CLI submissions without
`--wait` default to the full view. On services with receipt support, the named
CLI defaults to receipts for `read_preview`, `read_formal`, `recover_submission`
and submissions with `--wait` when `--output` is absent. Automatic same-key
lookups after a submission also use receipts when neither a view nor
`--output` is specified.
Pass `"view": "full"` to request full step and artifact data. The CLI
uses an explicitly requested submission view for its same-key lookup.

For an invalid contrast label, `TASK_CONDITION_INVALID` includes the exact
`allowed_conditions` strings. Confirmation supplies a `next_request` for the
approved preview. The caller generates the requested idempotency key. The
formal export receipt includes `submission_lookup` for confirmed runs that
were submitted with an idempotency key.

## 7. FailureRecord

Structured failure information.

| Field | Type | Required |
|---|---|---|
| `failure_id` | `string` | yes |
| `subject` | `string` | yes |
| `session` | `string` | yes |
| `run` | `string` | yes |
| `atom_id` | `string` | yes |
| `exception_type` | `string` | yes |
| `message` | `string` | yes |
| `recoverable` | `boolean` | yes |
| `log_path` | `string \| null` | no |
| `timestamp` | `string` | yes |

## 8. Typed Error Codes

| Code | Severity | Domain | Description |
|---|---|---|---|
| `atom-compat-version-unsatisfied` | fatal | security | Atom requires fnirs-flow version that is not satisfied |
| `atom-manifest-missing` | fatal | security | Custom atom has no capability_manifest |
| `atom-path-escape` | fatal | security | Atom requests file access outside project root |
| `atom-shell-forbidden` | fatal | security | Atom requests shell execution capability |
| `adapter-schema-mismatch` | high | adapter | Source/target port schemas are incompatible |
| `adapter-ambiguous` | medium | adapter | Multiple adapters could satisfy a connection |
| `package-profile-unsupported` | fatal | export | Requested package profile does not exist |
| `flow-cycle-detected` | fatal | graph | Flow graph contains a cycle |
| `flow-missing-contrasts` | medium | design | No contrasts defined for statistical analysis |
| `flow-missing-events` | high | design | No events table provided for task-based analysis |
| `qc-sci-below-threshold` | medium | qc | SCI below quality threshold |
| `qc-sd-distance-invalid` | high | qc | Source-detector distance outside valid range |
| `qc-no-short-channels` | medium | qc | No short channels but systemic regression requested |
| `reproducibility-no-seed` | low | reproducibility | No random seed specified |
| `harmonization-site-missing` | fatal | harmonization | Site field missing for ComBat harmonization |
| `harmonization-site-confounded` | high | harmonization | Site completely confounded with group variable |
| `harmonization-insufficient-samples` | high | harmonization | Insufficient samples per site |

## 9. Execution Directory Layout

A compiled CLI project places portable inputs in `compiled/`. The analysis
writes recording, derivative, and provenance files under its `--outdir`.
This example shows common paths for a task GLM. The selected operations and
available data determine which derivative and report files are written.

```text
outputs/demo/
├── compiled/
│   ├── flow.json
│   ├── plan.json
│   ├── execution_dag.json
│   ├── data_manifest.json
│   ├── method_atom_manifest.json
│   └── risk_register.json
├── <recording-id>/
│   ├── <recording-id>_desc-design_matrix_summary.json
│   └── <recording-id>_desc-glm_summary.json
├── derivatives/
│   ├── channel/
│   ├── roi/
│   ├── group/
│   └── reports/
└── logs/
    ├── action_attempts.json
    ├── artifact_manifest.json
    ├── execution_summary.json
    ├── failure_manifest.json
    └── provenance_log.json
```

## 10. CLI Commands

Run `fnirs-flow` from an installed environment. From a source checkout,
`python cli.py` exposes the same commands.

```bash
fnirs-flow validate configs/demo_task_glm_real.json
fnirs-flow compile configs/demo_task_glm_real.json --outdir outputs/demo
fnirs-flow discover bids-nirs-tapping --outdir outputs/demo --data-root /path/to/bids-nirs-dataset
fnirs-flow dry-run outputs/demo --outdir outputs/demo
fnirs-flow run outputs/demo --outdir outputs/demo --data-root /path/to/bids-nirs-dataset
fnirs-flow export outputs/demo --outdir outputs/demo
fnirs-flow verify-package outputs/demo/demo_package.fnirsflow.zip
```

The [native recording guide](native_recordings_and_hb.md) covers
`prepare-nirs`, `infer-stimuli` and `fit-mixed`. Task preflight accepts
MATLAB and NIRx recordings with their required companion files. A measured
event table takes precedence over embedded markers. Keep inferred Hb
candidates separate from measured events.

Use `fnirs-flow <command> --help` for the options supported by that command.
For a guided project, use `fnirs-flow task actions` against its local WebUI server.

## 11. HTTP Flow Saves

`GET /api/projects/{project_id}/flow` returns the saved Flow as JSON and its
quoted version in the `ETag` response header. The response uses
`Cache-Control: no-store`. Send that exact quoted value in `If-Match` when
calling `PUT /api/projects/{project_id}/flow` with `{"flow": <FlowGraph>}`.

```python
import httpx2 as httpx

url = "http://127.0.0.1:8000/api/projects/PROJECT_ID/flow"
with httpx.Client() as client:
    current = client.get(url)
    current.raise_for_status()
    draft = current.json()
    draft["name"] = "Updated analysis"
    saved = client.put(url, headers={"If-Match": current.headers["ETag"]},
                       json={"flow": draft})
    saved.raise_for_status()
    next_version = saved.headers["ETag"]
```

A successful update returns `{"status": "updated", "flow_version": "..."}`
and the new quoted `ETag`. Missing or malformed `If-Match` returns 428 with
`FLOW_VERSION_REQUIRED`. A stale version returns 409 with
`FLOW_VERSION_CONFLICT` and leaves the saved Flow unchanged. Keep the local
draft, reload the current Flow, and merge changes before retrying with its new
ETag. The WebUI provides draft download and explicit reload actions for this
case.

HTTP request bodies are limited to 10 MiB of received bytes, including chunked
requests; larger bodies return 413. Invalid `Content-Length` values return 400.
See the [generated OpenAPI contract](../../generated/openapi.json) for exact HTTP shapes.

## AI Assist

| Request | Contract |
| --- | --- |
| `GET /api/ai/provider` | Read the server's provider and model catalog. API keys stay on the server. |
| `POST /api/ai/provider/preview` | Validate a provider JSON document and return its redacted catalog. |
| `POST /api/ai/provider` | Save the entire validated provider document. Each entry supplies `id`, `endpoint`, `api_key`, and `models`. Models can be ID strings or objects with an `id` and optional generation settings. WebUI applies the file when the operator saves settings. |
| `POST /api/ai/test-endpoint` | Probe the selected `provider_id` and `model` using a short completion without study data. |
| `POST /api/ai/draft-flow` | Return a candidate Flow. Provide the `scenario` and optionally `data_format`, `conditions`, `research_intent`, and `ai_settings`. |
| `POST /api/projects/{project_id}/ai/draft-flow` | Prepare a candidate from the project context and return a pending draft receipt with its `flow_id`. |
| `POST /api/projects/{project_id}/ai/validate-draft` | Return validation, risks, and readiness for the current candidate. |
| `POST /api/projects/{project_id}/ai/atom-parameters` | Request advice with provider/model IDs, `template_id`, `current_values`, optional `intent`, and measured `sampling_rate_hz` for cutoff changes. The server checks parameter names, types, units, ranges, and Nyquist limits. |
| `POST /api/projects/{project_id}/ai/participant-mapping` | Provide provider/model IDs, project-relative `path`, `grouping_intent`, and `allow_header_sharing: true`. The server withholds common identifying headers and sends the remaining header names and instructions. It requires an existing participant ID header. |

Provider connections require public HTTPS addresses. For a trusted local
provider, set `FNIRS_AI_ALLOW_LOOPBACK=1` on the server to allow literal
`127.0.0.1` and `::1` over HTTP or HTTPS. The server checks DNS results
before connecting and declines redirects. AI requests use up to four
worker slots per process. An occupied pool returns 429. Draft-provider
calls share a 120-second budget across the original request and one repair.

Template drafts record `generation_source: "template"` and
`model: "template_based"`. External model drafts and suggestions record
the server-selected model, prompt ID and hash, and a hash of the model input.
Accepted MethodAtom suggestions store the reviewed patch with the Atom.
Participant imports can carry the accepted column mapping in
`ai_assistance`; the server checks it against the imported mapping.
Packages include separate Flow generation, parameter, and participant
mapping provenance in their relink metadata.

### Review and apply a pending AI draft

Read the pending draft from `GET /api/projects/{project_id}/ai/draft`. Send
`draft_id` (the returned `draft.flow_id`), `confirmed_by`, and the exact
`requires_user_confirmation` items as `confirmed_parameters` to
`POST /api/projects/{project_id}/ai/confirm-draft`. A missing or empty draft
ID, missing or unexpected confirmation items, and fatal validation risks
return 422. A replaced draft or a changed saved Flow returns
`409 AI_DRAFT_STALE`. When overlapping generations start from the same
project revision, the first successful save wins. Other requests return
`409 AI_DRAFT_STALE` and preserve the newer committed state.

Applying an AI draft records `metadata.ai_generation.confirmed_flow_sha256`.
The successful receipt contains the applied Flow and its `flow_version`
from the same transaction. The legacy `not_used_for_execution` field
records draft origin. Managed review uses the confirmation list, reviewer,
timestamp and digest to determine whether the saved Flow may compile.
The WebUI checks for local unsaved edits before applying a candidate.
Project AI approvals without a digest, and edits to reviewed analysis
parameters or wiring, require fresh review before compilation. Use
`POST /api/projects/{project_id}/ai/review-saved-flow` with the current
Flow ETag as `If-Match` to prepare a candidate from saved parameters.

### Discard a pending AI draft

Send `DELETE /api/projects/{project_id}/ai/draft?draft_id=DRAFT_ID` with the
`draft.flow_id` returned by the pending draft read. A missing or empty ID
returns 422. If another draft replaced the one under review, the server
returns 409 with `AI_DRAFT_STALE` and keeps the new draft. Read the current
draft and review it before discarding it.

## 12. Evidence Pagination

`GET /api/evidence/lineage/{object_type}/{object_id}` returns matching events
in append order. Encode an object ID containing reserved URL characters before
building the path. The default `limit` is 200, with an allowed range of 1 to
1,000. The zero-based `offset` defaults to 0. The response includes
`events`, `total`, `limit`, and `offset`. The page and count come from the
same verified log. Appends preserve earlier offsets. A missing lineage returns
404, and an unavailable or invalid event log returns 503.

Evidence sources, proposals, the claim review queue, verification runs,
quarantine, clusters, and synthesis lists accept the same `offset` and
`limit` parameters with a default `limit` of 100. Their response includes
`items`, `count`, `limit`, and `offset`. The count covers the route and all
filters. Existing resources return an empty page for offsets at or beyond the
count. Missing verification runs or claim syntheses return 404.

For example, request the second page of a source document's lineage with
`limit=20&offset=20`. A successful lineage response includes the total across
pages, including when that second page is empty.

## Versioning

- Breaking changes to any surface above require a `schema_version` bump.
- Additive changes (new optional fields, new port schemas, new error codes) are non-breaking.
- Deprecated fields are kept for one major version with a deprecation warning.
