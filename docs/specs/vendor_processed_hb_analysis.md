# Vendor-Processed Hb Analysis

This specification defines a reusable analysis branch for vendor-processed
haemoglobin time series. It is intentionally independent of any research
project, intervention, dataset, clinical indication, or fixed condition set.

## Data semantics

The `vendor_processed_hb` core requires eight MethodAtoms. The
[bundled example Flow](../../configs/vendor_processed_hb_flow.json) connects
them in this order.

1. `frozen_manifest_discovery`
2. `read_vendor_processed_hb`
3. `ingest_frozen_events`
4. `regularize_processed_hb_time`
5. `compile_processed_hb_designs`
6. `fit_processed_hb_first_level`
7. `estimate_full_contrasts`
8. `write_processed_hb_derivatives`

The example contains 18 nodes. The other ten declare the optional v1.3
extension for window ingestion, channel annotations, quality and availability
checks, feature extraction and export, feature freezing, grouped regression,
information boundaries and continuous VAS models. Declare the whole extension
or omit it. These disconnected declarations alone do not run those analyses.

Supply `--data-root` for signal binding during discovery, dry-run and execution.
Check the eligible count before freezing study-specific thresholds in
`compiled/processed_hb_preset.json`. Repeating discovery preserves that file.

The input is already converted to HbO/HbR and may include HbT for consistency
checks. The branch must not claim or reconstruct raw intensity, optical density,
motion correction, filtering, short-channel regression, or MBLL processing.
Absolute concentration units remain unverified unless independently established
by input provenance.

## Portable input contract

Discovery joins a signal-provenance table and a population table exclusively by
`fnirs_record_id`. Optional cross-modal identity uses the neutral
`linked_record_id`; `record_pair_id` is the stable analysis-unit key. Runtime
local paths are excluded from serialized manifests. Portable signal references
use `external-data://vendor-processed-hb/<filename>` and are rebound explicitly
when a package is imported.

The event table and any supplied contrast table are authoritative inputs.
The runner verifies their frozen digests when the manifest supplies them.
Unknown columns, duplicate identifiers, non-finite timing, missing model
definitions, and non-estimable contrasts fail closed.

### Reader validation

Apply the [same boundary tests](numerical_reproducibility.md#event-times-and-processed-hb)
to both readers. Check original declarations before constructing a metadata
dictionary. Reject conflicting aliases, fractional counts and measurements
that would underflow to zero. A well-formed point count or time outside the
reader's tolerance must leave a quality flag. Keep the observed samples and
timestamps intact.

| Reader | Point count mismatch | Timing mismatch |
|---|---|---|
| `parse_vendor_processed_hb` | `HEADER_POINT_COUNT_MISMATCH` | `HEADER_END_TIME_MISMATCH` for the absolute end or elapsed duration |
| `read_vendor_processed_hb` | `declared_points_mismatch` | `declared_start_mismatch` or `declared_end_mismatch` for the time range |

Assert these data quality fields in the [reader tests](../../tests/test_processed_hb_reader_edges.py).
They are part of the result. Python runtime warnings still fail acceptance.

## Channel identity and record-specific windows

Annotation IDs and artifact-mask headers align by positive vendor channel
number. Aliases such as `ch-1`, `ch_1`, `ch001`, `channel 1` and localized
channel labels with the same numeric suffix identify the same channel.
Annotation output IDs retain the recording's names, and mask
columns follow the recording's order. Duplicate, unknown, missing or conflicting
identities fail closed rather than falling back to column position.

The population or signal table can specify `window_set_uri` (alias
`window_set_path`), with population values taking precedence. A nonempty value
loads a frozen window-set JSON for that recording and overrides the preset's
static `windows`. Empty values retain the static-window behavior. An unreadable
or invalid window set emits `WINDOW_SET_INVALID` at stage `window_qc`.
The affected window QC and feature extraction are skipped. A later optional
window error can emit `WINDOW_BRANCH_FAILED`. The record can still contribute
to the first-level GLM if its GLM inputs pass validation.

Discovery records the SHA-256 of a readable window set or retains the checksum
declared by the selected source table. Portable archives embed the exact JSON
for each included record under `frozen_inputs/windows/<sha256>.json` and store
the relative path and checksum in `data_manifest.json`. The runner verifies that
checksum before using the windows. Signal files and masks still use external
data bindings.

## Generic design models

The default experimental preset supplies three reusable model structures.
Set the preset model subset to restrict the first-level fits to the selected
models.

- `glm_conditions_canonical_td_v1`: one canonical HRF and temporal derivative
  pair per unique input condition.
- `fir_post_event_0_30_10s_v1`: pooled post-event FIR bins from 0 to 30 seconds.
- `glm_event_order_linear_canonical_td_v1`: an aggregate event response plus a
  centered linear event-order modulation for two or more events.

Condition labels and event counts come from the frozen event table. No model
assumes a study-specific label sequence. Contrast definitions bind by model ID
and regressor name, never by column position.

## Low-order drift regressors

A frozen preset may set `design_models.drift_order` (integer 0-10, default 0).
The condition, FIR and event-order designs then append `drift_1..drift_k`
polynomials of the centred, record-scaled time axis before the constant term.
Nonzero orders are included in the design hash. Order `0` preserves the
historical matrix and design hash. Drift terms are auxiliary nuisance
regressors and must not be used in contrasts.

## Statistical and release constraints

The default solver request is AR(1) plus robust IRLS with explicit covariance
and diagnostics. Fallback is forbidden unless the caller opts into a documented
alternative. Design hashes bind normalized events, the regularized time axis,
model parameters, matrix bytes, contrast definitions, and the contrast-table
hash.

The bundled preset is experimental and is not suitable for confirmatory
inference until every scientific threshold is supplied and marked frozen.
Software must not infer project-specific QC cutoffs. Outputs are written below
`derivatives/processed_hb_first_level` with provenance, exclusion decisions,
design metadata, coefficients, covariance, contrasts, QC, and audit tables.

## Naming gate

All public paths and text pass the generic naming gate defined in the
[public sync specification](../../PUBLIC_SYNC_SPEC.md). Research-specific project, dataset, intervention,
condition-sequence, freeze, and model names are prohibited from code, configs,
tests, documentation, evidence records, and generated WebUI assets.
