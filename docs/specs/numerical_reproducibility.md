# Numerical Reproducibility Specification

This is the design and review contract for changes that can alter a measurement,
a statistical result, the records included in an analysis, or the result a user
receives. It applies to both the development and public editions. Acceptance
requires evidence of numerical correctness **and** complete execution coverage
in each edition.

## Review procedure

1. **Define the expected result before changing code.** Identify the input,
   units, valid range, ordering, missing-data policy, method and expected output
   or error. Choose an independent reference, such as an analytical result,
   a published example, a direct backend call or a known byte sequence.
2. **Trace the complete path.** Follow each affected value from acquisition or
   import through validation, compilation, backend dispatch, calculation, storage,
   reporting, export and reload. Check CLI, API and WebUI paths that supply or
   consume the same value. Compare effective parameters with the saved plan.
3. **Reproduce the defect.** Select the [relevant regressions](#regression-requirements-by-change).
   Add a focused pytest case for Python changes and a frontend test for WebUI
   changes in each affected repository. Capture the failing output and the
   first stage that diverges. Assert the value, identity, units and persisted
   result even when execution succeeds.
4. **Fix the first incorrect conversion or decision.** Reuse the same validation
   across equivalent paths. Run the reproducer, neighboring cases and affected
   end-to-end workflows. Check whether earlier results need recomputation.
5. **Verify the final candidate.** Inspect missing statements and both outcomes
   of each missed branch. Exercise them with meaningful assertions. Repeat the
   [independent acceptance run](#independent-acceptance-run) after fixes.
   Record residual uncertainty and any change in scientific interpretation.

## Required checks

| Boundary | What the tests must establish |
|---|---|
| Recording and metadata | Identify records, participants, channels, wavelengths and events before comparing arrays. Check units, sampling intervals, time origins, finite event bounds and nonnegative durations. Reject truncated records, conflicting declarations and ambiguous sidecars. Check reader-specific quality flags for metadata mismatches. |
| Parameters and conversion | Preserve the distinction between absent, zero and invalid values. Check aliases, repeated keys, positional arguments, booleans, scalar versus vector shape, scientific notation, representable limits, overflow and underflow. Reject silent defaults, truncation and clamping that change the requested calculation. |
| Design and inference | Check row alignment, paired identities, condition order, contrast direction, rank, degrees of freedom and estimability. Test missing pairs, insufficient clusters, singular covariance and nonfinite or ill-conditioned solutions. Verify the declared failure policy before results can be published. |
| Results and export | Compare returned values, stored tables, reports and reloaded artifacts by stable keys. Preserve channel exclusions, masks and provenance. Failed imports and incomplete calculations must report failure and preserve the last valid output. |
| Concurrency and recovery | Force simultaneous initialization, imports and edits. In a process, first requests for the same project store must share its job manager. Independent writes must survive. Competing creates or same-revision edits must produce one complete winner and explicit conflicts. Read the saved contents back and check for partial writes, stale results and lost updates. |

Concrete regression cases include the following.

- **Homer3 and AnalyzIR.** Validate integer settings before float conversion.
  A frame count of `2.0000000000000001` must fail even if conversion would
  produce `2.0`. A frame count of `2e1` must become integer `20`. Frame sizes
  and Homer3 filter orders must be positive integers within the supported
  exact range. A nonzero cutoff or window boundary such as `1e-999` must never
  silently become zero. Retain representable subnormals. See the
  [import](../../tests/test_pipeline_calculation_inputs.py) and
  [export](../../tests/test_external_parameter_units.py) tests.
- **Real recordings.** Use the configured data root and test default directory
  resolution separately. Verify the selected cohort, recording counts and event
  assignments. Compare binary INF files byte for byte after decoding and
  re-encoding. Account for every byte and channel pair. Classify text INI
  files separately. Exercise corrupt variants on temporary copies. See
  [record integrity](../../tests/test_native_recording_integrity.py) and
  [dataset discovery](../../tests/test_dataset_discovery.py).
- **Order and load.** Use barriers or controlled competing operations for
  [initialization](../../tests/test_job_manager_concurrency.py) and
  [import conflicts](../../tests/test_api_atom_import.py). For high-load changes,
  record thread and process counts, request identities and read-back results.
  Vary hash seeds or traversal order when relevant. Use deterministic fixtures
  for both a valid history chain and a [tampered parent link](../../tests/test_bundle_result_integrity.py).

## Regression requirements by change

For each affected behavior, record the failing input, the first incorrect value,
the independent expectation and the test ID that protects it. Include the
nearest valid case. When an upstream check starts rejecting an input, exercise
the downstream guard directly as well. A successful call alone cannot detect
a value assigned to the wrong sample, column or participant.

The review on 2026-12-26 added **89 pytest cases per edition**. The counts
below identify those additions only. File totals will change as tests evolve.
Preserve the cases and their assertions across moves and splits.
Record the old and new IDs together whenever a test changes name.

| Change | Regression tests | Added cases |
|---|---|---:|
| Event conversion, design, solvers and time series | [Numerical boundaries](../../tests/test_numerical_review.py) | 58 |
| Processed Hb imports and metadata | [Both readers](../../tests/test_processed_hb_reader_edges.py) | 18 |
| Repeated runs and persisted statistics | [Group inputs and exports](../../tests/test_group_input_integrity.py) | 6 |
| Probability checks and label adjacency | [Group inference](../../tests/test_group_model_contracts.py) | 7 |

### Event times and processed Hb

- **Nonzero times became zero.** Validate the original token before conversion
  in BIDS and frozen events, synchronization uncertainty, Hb event audits,
  mask timestamps and measurements. Reject booleans, `1_2`, nonfinite values
  and either sign of `1e-999` in numeric fields. Accept `0e-999` as zero and
  preserve `5e-324`. Mark an unreadable time on an excluded row as missing.
- **Sample assignments changed.** Reject duplicate declared conditions and
  nonfinite sample positions. Check the signed start, length and exclusive
  stop against the index range before casting, including a stop that overflows
  when both operands fit. At 10 Hz, durations of zero and `5e-324` seconds
  give zero and one sample respectively. For intervals crossing time zero,
  retain the signed start in the audit and check the clipped design and preview.
  Compare sample, duration and condition with the source rows and audit.
- **Counts were rounded or overwritten.** Run the same malformed measurements
  through both readers. Parse the entire count token exactly. Accept `3e0`
  and reject `3.0000000000000001`. Reject conflicting repeated declarations,
  including aliases and time ranges. Check an absolute end against the last
  timestamp and a duration against last minus first. For times 10, 11 and 12 s,
  end 12 s and duration 2 s must produce no mismatch. Assert the
  [reader diagnostics](vendor_processed_hb_analysis.md#reader-validation)
  for a declared point count or end time that disagrees with observed data.
- **Broadcasting concealed misalignment.** Align sample and channel identities
  before comparing HbT with HbO + HbR. Reject unequal shapes even if they
  broadcast. Retain the low bits of the sum, for example with TwoSum.
  Check the absolute residual against an independent high-precision reference.

### Design, solvers and time series

- **Rounding changed the model.** Accumulate decimal terms exactly by column
  and round once. For columns `[x, y]`, `0.1*x + 0.2*x - 0.3*x + y` must
  give `[0, 1]`. Removing `y` leaves an unestimable zero contrast. Validate raw
  T vectors and F matrices for type, dimensions, finiteness and range before
  fitting. Center before rounding the mean. Adding `2**53` to each of
  `[0, 2, 2, 0]` must still give centered values `[-1, 1, 1, -1]`.
- **Finite inputs overflowed during decomposition.** Check the entire design
  before scaling. Test `_scaled_design` directly with columns near `1e-200`
  and `1e200`. Require absolute column maxima in `[1, 2)` after scaling and
  exact reconstruction for this fixture. Replace the last cell with infinity
  and require `GROUP_GLM_NONFINITE`. For a pseudoinverse, use a common
  power of two, preserve the relative rank cutoff and restore units. With
  `S = [[1, 1], [1, -1]]` and `a = 1.5e308`, require rank 2, condition
  number 1 and `a * pinv(a * S)` equal to `S / 2` within numerical tolerance.
- **Results depended on measurement units.** Repeat with `k = 1e-200` and
  `k = 1e200`. Scale before squaring for RMS, including downstream exports.
  For residuals `[0, 0, 0, 2*k]` and Huber tuning constant 1, require scale
  `k` and weights `[1, 1, 1, 0.5]`. Verify clipped and unclipped AR estimates,
  lag correlations, CBSI and template scores against independent references.
  Use a relative covariance test. At both `s = 1e-200` and `s = 1e308`,
  accept `diag(s, s)` and reject `diag(s, -s)`.
- **Short stimuli and small residuals disappeared.** Integrate relative to
  event time. At origin `1e16` s and interval 2 s, a 1 s stimulus at the
  first sample contributes mass 1. Check the last sample and impulses too.
  Match the most eligible onset pairs, then minimize timing error without
  overflowing on distant pairs. Verify mixed tiny and huge distances.
  Recompute unstable windows with accurate summation. Compare to a direct
  window calculation, including `[1e16, 1, -1e16]` with mean `1/3`.

### Participant summaries and clusters

- **Runs changed a participant's weight.** For participant-level summaries,
  combine eligible runs within participant and feature before pooling people.
  Keep source Atom, channel or ROI, chromophore and contrast distinct. Preserve
  repeated-measures keys required by the design. Run one participant's
  estimates `[1e16, 1, -1e16]` in both orders. Reload
  `channel_group_summary.json`, `group_summary.json` and `analysis_table.csv`.
  Both summaries must count one participant and all three means must be `1/3`.
  For three participants with values `[-k, 0, k]` at both scales above,
  require mean zero and sample SD `k`. Reject nonfinite or unrepresentable
  results before publishing the affected summary.
- **Unrelated features formed clusters.** Validate `0 < alpha <= 1` even
  with no rows. Require finite observed and permutation probabilities in
  `[0, 1]`. Test both row orders. Only a single consecutive ordinal with the
  same prefix and suffix implies label adjacency. Group `CH1 HbO` with
  `CH2 HbO`. Keep `CH3 HbR`, `S1_D1` and `S2_D9` separate. Report this as
  descriptive label adjacency. Spatial inference requires a spatial model.

### WebUI input and result integrity

The same review added six frontend unit tests per edition across the three
files below. Preserve their input and output checks separately from pytest.

- [Bulk parameters](../../webui/tests/parameterBulkIO.test.ts) must validate
  the entire CSV or JSON payload before applying changes. Reject malformed
  rows, duplicate columns, repeated parameters, duplicate decoded keys in
  one object, invalid booleans, blank numeric cells, unsafe integers, numeric
  overflow, underflow and invalid list elements. Verify that a bad row leaves
  previous settings intact. Preserve text such as `0007` and `false`.
- [Condition editing](../../webui/tests/flowFeatureModels.test.ts) must bind
  weights by name. Inserting a condition into a legacy single-condition
  contrast for `right` gives `[0, 0, 1]` for `[left, distractor, right]`.
  Keeping only `left` gives `[0]`. Never transfer the weight to the first
  column. Check the name, order and effective weights after save and reload.
- [Result formatting](../../webui/tests/resultFormat.test.ts) must preserve
  identifiers, missing values, p-value text and out-of-range numeric text
  such as `1e-999` and `9007199254740993`. Rounding a measurement for display
  must leave the stored and exported value intact.

Run the [locked WebUI checks](../README.md#validation-baseline) in both trees.
Exercise [condition selection and saving](../../webui/e2e/flow-validation-real.spec.ts),
[import](../../webui/e2e/atom-import-real.spec.ts) and
[result display](../../webui/e2e/workflows.spec.ts) in Chromium, Firefox and
WebKit with the isolated API and configured test data. Record missing fixtures
or skipped scenarios as incomplete. Compare rebuilt assets with the packaged
bundle. Report these outcomes separately from Python coverage.

### Reference data and concurrent imports

Repeat the relevant checks when changing a reader, solver, store or import
path. Record the fixture revision and expected counts before running. The
following examples describe the reviewed fixtures. For different fixtures,
derive the expectations from their own inputs.

- Compare every event to its source sample, condition and duration computed
  with the decimal sampling rate from the recording metadata. The reference
  set has 460 events across five 7.8125 Hz records. Require zero discrepancies
  in onset samples, lengths and labels. Account separately for 102 binary INF
  round trips and two text INI files in the recording fixture.
- For a solver change, repeat a deterministic range of inputs and retain
  the generator and seed. The review used 64 cases with seed `72622`.
  Compare least squares to pivoted QR, variance to the direct residual sum
  of squares divided by residual degrees of freedom, and contrasts to an
  independent calculation. Check the [SPM reference](#statistical-and-backend-equivalence)
  separately. Keep standalone diagnostics outside the coverage run.
- In an isolated store, release 16 threads together in each of three phases.
  Require one manager identity at initialization, 16 successful distinct
  imports and, for competing creates of the same batch, one success and
  15 HTTP 409 responses. Verify all independent records and every item of
  the winning batch on disk. Record the winning request without assuming
  which thread wins. This test covers a single process.

### Assess earlier results

Keep the original inputs, saved plan and previous outputs. Locate the first
affected stage and record the rerun decision.

| Earliest affected stage | Required action |
|---|---|
| Import or timing | Reimport from the original tokens and verify identities, samples and units. A rounded zero cannot recover the source value. |
| Condition binding, design or fit | Check saved names and effective weights, correct the design if needed and recompute the affected fits and downstream statistics. |
| Aggregation or label adjacency only | Regenerate affected tables or clusters and dependent reports from verified upstream estimates. |
| Display only | Verify that persisted and exported values agree with the original results. Refresh the view without refitting. |


## Tolerance levels

### Exact comparisons

Require exact agreement for input identities, inclusion masks, dimensions,
units after conversion, schema types, counts, categorical decisions and ordered
keys. JSON object key order can vary. Serialize capability sets in sorted
order. Channel, node and contrast lists retain their semantic order. If an
algorithm permits reordering, document a one-to-one mapping before comparing
values. A missing, duplicate or extra key fails.

For artifacts with a specified integrity digest, verify the declared bytes or
canonical representation exactly. The compiled `reproducibility_manifest.json`
records Python and package versions and the canonical JSON SHA-256 values
for `flow.json`, `plan.json` and `execution_dag.json`. The dry-run report
records the DAG path relative to the plan directory and the SHA-256 of the
exact bytes read by the runner. A digest identifies its input. It cannot establish
that the selected inputs, model or computed values were correct.

### Numerical comparisons

Set tolerances before reviewing the observed difference. For each aligned
finite pair, require
`abs(actual - reference) <= atol + rtol * abs(reference)`.
Use absolute tolerance near zero. Confirm the same units before applying
`atol`. A more specific validated method or fixture contract takes precedence.
Document the reason for a different tolerance and its effect on interpretation.

| Quantity | Absolute tolerance | Relative tolerance |
|---|---:|---:|
| Default arrays and optical density | 1e-12 | 1e-10 |
| HbO and HbR concentrations in µM | 1e-12 | 1e-10 |
| GLM coefficients and contrasts | 1e-10 | 1e-8 |
| p-values | 1e-6 | 1e-4 |
| t-statistics | 1e-8 | 1e-6 |
| Prepared SPM DCM reference outputs | 1e-6 | 0 |

For preservation and scale tests, assert the expected zero status and sign
explicitly. A default absolute tolerance of `1e-12` would accept zero for an
expected SD of `1e-200`. Compare the SD divided by its known scale with 1,
or use zero absolute tolerance and a justified relative tolerance. Check
exact token conversions and sample counts separately.

Check shapes before comparison to prevent broadcasting. Compare missingness
and exclusion masks exactly before extracting the valid elements. Require
finite values on that subset. When an empty result is expected, assert its
status and reason explicitly. For a nonempty floating-point result, a minimal
check after alignment is

```python
import numpy as np


def verify_arrays(actual, reference, *, atol=1e-12, rtol=1e-10):
    actual, reference = np.asarray(actual), np.asarray(reference)
    assert actual.shape == reference.shape and reference.size > 0
    assert np.isfinite(actual).all() and np.isfinite(reference).all()
    np.testing.assert_allclose(actual, reference, atol=atol, rtol=rtol, equal_nan=False)
```

### Statistical and backend equivalence

- For repeated deterministic fits, compare coefficients, uncertainty estimates,
  degrees of freedom, test statistics, p-values and interval endpoints. Check
  decisions against the declared threshold as a separate assertion. Agreement
  on significance or overlapping confidence intervals alone cannot pass a fit.
- For resampling or stochastic methods, record the generator, seed, number of
  draws and a justified comparison rule. Check results under repeated runs and
  different worker counts when scheduling may affect the calculation.
- For direct MNE and Cedalion comparisons, align inputs, method settings, units,
  reference channels and exclusions first. Record backend versions, numerical
  precision, platform and relevant solver or BLAS details. Explain algorithmic differences
  and report materially different conclusions. If methods differ, validate
  each against its own reference before making any equivalence claim.
- For the [SPM cold-start reference](../../tests/test_atom_agi_spm_inference.py),
  verify the source example and solver revision, initialize from the prior and
  check convergence. Compare free energy, every posterior field, posterior
  covariance and log noise precision against the archived result. The reference
  posterior must never initialize the calculation.

## Independent acceptance run

Complete the [one-time local setup](../README.md#one-time-local-setup). Run
the following command separately at the root of each repository on its final
candidate, without extra arguments or per-run environment assignments.

```bash
python -m pytest
```

The [entry point](../../tests/conftest.py) starts the
[full suite](../../tests/full_suite.py) on a bare invocation. Explicit paths,
filters and collection commands support diagnosis. Only the complete run
qualifies for acceptance.

| Check | Passing condition for each repository |
|---|---|
| Ownership | Load this checkout's code and tests. Run real-data, malformed-input and numerical reference checks as repository pytest cases, including the public edition's migrated reference cases. External datasets, solvers and installed dependencies may be shared. External test injection and borrowed traces are prohibited. |
| Collection | Run the main, Cedalion and SPM groups once each in compatible environments. Their test IDs must be disjoint and cover the full inventory. Reconcile collected and passed IDs with JUnit and the previous accepted inventory. Explain additions and map renames. Preserve existing regression coverage. |
| Execution | Require exit code 0, zero failures, zero errors, zero skips and zero warnings, including third-party warnings. A missing dependency, reference input, absent group or incomplete run blocks acceptance. Fix the cause or isolate incompatible versions. Never mask a warning or convert a failure into a skip to pass. |
| Coverage | Measure every Python module under this edition's `fnirs_flow/` with branch collection enabled. Require **100% statement coverage and 100% branch coverage** independently. Verify zero missing statements, missing branches and partial branches using raw counts. Rounded percentages cannot decide acceptance. |
| Integrity | Keep each run in a fresh directory. Never merge repositories, earlier runs, partial reruns or standalone scripts into a qualifying result. Do not delete cases, weaken assertions, widen tolerances, omit modules or expand exclusions to meet a target. |

If any check fails, keep the diagnostic log, correct the cause and run the
complete affected suite again in a fresh directory. A shared correction
requires both editions to pass again. Frontend, packaging and synchronization
checks remain separate from the Python coverage denominator.

## Review evidence

Keep the following evidence with the reviewed source revision or working-tree
snapshot. The reviewer checks the inventory, exclusions and numerical evidence
in addition to the automated exit status. For shared changes, match each
affected regression to a passing case in both editions. Record any
edition-specific path and its evidence separately.

- Record the checkout, command, exit code, Python and dependency versions,
  reference data identifiers, solver configuration and any local dependency
  corrections. Keep data, machine paths and local settings out of the public tree.
- Retain each edition's `outputs/pytest/run-*/` logs, JUnit XML, raw
  `.coverage.main`, `.coverage.cedalion` and `.coverage.spm` files,
  `combined.db` and `coverage.json`. Recompute from those three databases
  with the same source and coverage configuration. Verify the module inventory,
  per-file execution arcs, exclusions and totals against the reported result.
- For each defect, record the reproducer, expected and observed behavior,
  affected outputs, fix and regression test. For each comparison, give units,
  `atol`, `rtol`, element count, maximum absolute error, number outside
  tolerance and the keys of any mismatches. A passing comparison has zero
  out-of-tolerance elements.
- Report test counts and measured errors by edition and revision. Counts vary
  with the source and fixtures. Full coverage confirms execution of the
  measured paths. Scientific correctness also requires the independent
  numerical comparisons and explicit limits on what was verified.

## References

- [NumPy allclose documentation](https://numpy.org/doc/stable/reference/generated/numpy.allclose.html)
- [IEEE 754 Floating-Point Standard](https://ieeexplore.ieee.org/document/8766229)
- [Reproducibility in Scientific Computing](https://doi.org/10.1145/2492517)
