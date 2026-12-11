# AI Flow Generation Guide

Use this guide with a study description and the public MethodAtom catalog to
draft a FlowGraph for review. The output is a candidate `flow.json`.

For an external tool host, start with the
[fnirs-flow harness entry point](docs/specs/fnirs_flow_harness.md).

## What to ask for

- Study objective and input format, including whether the inputs are raw
  intensity or already converted haemoglobin data.
- Task conditions, contrasts, and planned outputs. For resting-state analysis,
  ask for the connectivity measure and the intended channel or ROI summaries.
- Proposed QC, motion correction, filter band, pathlength factor, and
  short-channel policy. Record unresolved parameters for human confirmation.
- For predictive workflows, collect the target, grouping key, and held-out
  evaluation policy before specifying feature extraction or splits.

## Drafting rules

1. Return one JSON object using `schema_version: "0.4.0"` and `flow_atoms`.
   Current Flows use `atom_type`, named ports, and one `edges` array.
2. Use MethodAtom template IDs and operations from the running
   `/api/atom-templates` catalog. Copy the input and output port names and
   schema IDs from the selected templates. Use the supported categories
   `data`, `design`, `preprocessing`, `analysis`, `output`, `validation`,
   and `export`.
3. Keep the draft to registered built-in or evidence-derived operations.
   Put an unimplemented method requirement in the review notes.
4. Put assumptions and decisions requiring approval in
   `metadata.ai_generation`. Use `evidence_refs` for concrete evidence IDs
   supplied by the caller or confirmed in the catalog.
5. Use dataset identifiers and portable references. Keep recordings, personal
   identifiers, credentials, and machine-local paths outside the draft.
6. Validate the draft before compiling it. Review scientific choices with
   the user before execution.

## JSON shape

Use this envelope. Populate the atoms and edges from the selected templates.

```json
{
  "schema_version": "0.4.0",
  "flow_id": "candidate-task-glm",
  "name": "Candidate task GLM",
  "flow_atoms": [],
  "edges": [],
  "metadata": {
    "ai_generation": {
      "generated_by": "generative_ai",
      "assumptions": [],
      "requires_user_confirmation": [],
      "not_used_for_execution": true
    }
  }
}
```

Each atom has an `id`, `atom_type`, and `category`. Set its `template_id`
and `operation` from the catalog, then put scientific parameters in
`config`. The `ports` array identifies each input or output by `name`,
`direction`, and `schema`.

An edge's `source` and `target` are atom IDs. Its `source_handle` and
`target_handle` are port names. Match each output schema to the input it
feeds. The [Flow schema](schemas/fnirs_flow.schema.json) and
[public API contract](docs/specs/fnirs_flow_public_api.md#1-core-models)
define the accepted fields.

## Scenario choices

### Task GLM

Start from the [complete task example](configs/demo_task_glm_real.json) for
the order and wiring. The MNE run reads the recording, converts and
preprocesses the signal, builds the design, estimates the first-level GLM
and contrasts, and writes channel and ROI outputs when configured.

Request confirmation for the model conditions, control, contrast weights,
motion and filter choices, short-channel handling, and ROI mapping. The
First-level GLM template defaults to `config.noise_model: "ols"`. Select
`"ar1"` when the study calls for Prais–Winsten AR(1) on a contiguous
recording. The [MNE noise model contract](docs/specs/fnirs_flow_public_api.md#mne-task-glm-noise-model)
describes its diagnostics and contrast outputs.

### Resting-state connectivity

Start from the [resting-state example](configs/demo_resting_state_flow.json).
Confirm the frequency band, connectivity estimator, motion and systemic
physiology handling, and channel or ROI aggregation. Review inferential
decisions, including multiple comparisons, before adding them to the Flow.

### Predictive validation

Keep related observations together when splitting data, using participant,
family, dyad, or another study-specific grouping key. Define the held-out
test policy before model selection. Fit data-dependent preprocessing and
feature selection within the training split and specify how the Flow will
audit leakage, exclusions, and reporting.

### Vendor-processed Hb

Use the [frozen-input pipeline](docs/specs/vendor_processed_hb_analysis.md)
for already converted HbO/HbR data. The inputs and provenance determine the
applicable operations and confirmatory settings.

## Validate and review

Generate a template-based task draft and inspect the validation report
from the source root. The validator reports a blocking risk while the
high-impact confirmation items remain unsigned.

```bash
python cli.py generate-flow-draft task --format snirf --conditions condition_a,condition_b --output draft-flow.json
python cli.py validate draft-flow.json
```

For a project-scoped draft, review its assumptions and confirmation items in
the WebUI. API clients read the candidate with
`GET /api/projects/{project_id}/ai/draft`, validate it with
`POST /api/projects/{project_id}/ai/validate-draft`, and apply it with
`POST /api/projects/{project_id}/ai/confirm-draft`. The reviewer supplies
`confirmed_by` and the acknowledged `confirmed_parameters`.

The bundled [legacy AI draft](configs/ai_draft_task_glm.json) illustrates
historical metadata. For validated task wiring, use the
[complete task example](configs/demo_task_glm_real.json).

Before handing off a candidate, check that atom and edge IDs are unique, each
edge connects valid ports, and every dataset-specific decision is either
specified by the caller or listed for review.
