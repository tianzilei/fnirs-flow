# Native recordings, exploratory Hb timing and nested models

These additions use the MNE backend. Install the project's `mne`, `acquisition` and `scientific` extras for the examples. Run the commands from the checkout with a Python environment containing these extras. Supply a fresh output directory outside the input tree. Use local study storage for all outputs, including the source path inventory.

## Discover recordings

```bash
python cli.py discover local-study --data-root /path/to/recordings --outdir /path/to/project
```

Local discovery accepts MATLAB CW `.nirs`, NIRx `.hdr` with sibling `.wl1` and `.wl2`, existing BIDS-style `*_nirs.snirf` and OMM inputs. The native MNE paths also support task preflight, raw timelines and guided preview. For an Aurora header named `<run>_config.hdr`, the matching configuration JSON identifies `<run>` as the stem of the wavelength and trigger files. A standalone NIRx directory still needs the complete set of vendor companions required by MNE. Unpack archives first. Within one directory a same-stem MATLAB export takes precedence over its NIRx header. Separate folders, different stems and converted SNIRF datasets are independent inputs. Keep converted and original trees separate.

For native files without participant and run entities a path-derived key distinguishes runs. Moving the file can change this key. The key cannot establish participant identity or visit order. Preserve the study's verified subject, session, task and run entities and supply a participant table for group work. A fallback acquisition date in MNE should never determine visit order.

### MATLAB import contract

- Supply a pre-v7.3 MATLAB file with `t` in seconds on a regular grid, positive finite `d` (samples × measurements), `SD.Lambda`, `SD.MeasList`, `SD.SrcPos`, `SD.DetPos` and an explicit `SD.SpatialUnit` of m, cm or mm. Two-coordinate probe positions are embedded in a flat plane. Verify physical distances before converting to Hb.
- The importer sorts measurements using their one-based source, detector and wavelength indices. Every active pair needs one column for every wavelength. Entirely disabled pairs may be left out via `SD.MeasListAct`. A partial pair or unknown geometry fails with a diagnostic. The full numbered optode table survives export, including gaps in active detector IDs. The probe frame stays unknown. Verify downstream backend support for the actual wavelength set.
- Optional binary `s` columns produce rising edges. The label `M5` identifies the fifth column even when earlier columns are empty. Simultaneous markers on different columns remain separate. An edge at the first sample is at 0 s. The raw timestamp and sample index remain available. No stimulation schedule is assumed.
- For NIRStar, condition durations are accepted only when a table in seconds uniquely matches all marker codes and onsets within the half-unit tolerance of the one-decimal source format. Conflicts with EVT files are flagged in the import metadata. Without independent evidence to disambiguate NIRx frame origin, the existing MNE frame convention is retained with `frame_base_verified=false`.
- The task design prefers an explicit sibling `<stem>_events.tsv` or applicable BIDS events table. Otherwise the manifest points to the native file for embedded events. Unknown durations become point events (0 s). Repeated labels share a design column unless explicitly split. The direct native reader reports measured annotations even when the task design uses a separate table.

### Optional staging for review and interchange

```bash
python cli.py prepare-nirs /path/to/matlab-files --outdir /path/to/staged
```

This command reconstructs events from the MATLAB recording and its acquisition companions. It does not import edits from a separate events TSV. Review `recordings.json` for one status per input. Each successful recording gets a technical run key, a SNIRF file, and an events TSV if markers exist. A failed input makes the command return a nonzero exit code without removing other successful conversions. This directory is organized for fnirs-flow discovery and still needs study-specific metadata for a complete BIDS submission.

Each successful row of `recordings.json` retains `source_sha256` for the MATLAB file.
The keys in `sidecar_sha256` are relative to the recording's folder. They cover the
trigger files and condition table used for event reconstruction and conflict checks.
The keys in `output_sha256` are relative to that row's output directory, named by
`key`. The `parameters` object records the effective input position unit, any unit
override, duration defaults in seconds and labels selected for splitting.
A change to an input during conversion invalidates that recording.

Use `--position-unit mm` only for known probe units. Use repeatable `--duration M5=12` to provide a protocol duration for point-only M5 events, and `--split-marker M5` to name their occurrences M5_1, M5_2 and so on. These are examples. Verified durations take precedence over supplied defaults. The table distinguishes `condition_table`, `point_only` and `user_supplied` in `duration_basis`. Match each GLM's condition list to the actual recording.

## Read Kernel Flow Moments

Use `kernel_reader` with `data_type=time_domain` and a multi-block Moments
SNIRF export. Choose `moment_order=0` for photon counts, the only output
suitable for intensity-to-optical-density conversion. Orders 1 and 2 keep
their exported units as MNE miscellaneous channels. The three blocks need
a shared, uniformly sampled time axis. Auxiliary streams are excluded.

## Use paired QC exclusions

In the expert Flow, connect **QC Metrics** output `qc_report` to the optional **First-Level GLM** input `qc_exclusions`. This applies the report's bad-channel mask. The built-in basic report uses SCI. A flag on either wavelength excludes both haemoglobin series for the named source-detector pair. The original channel indices survive. Inspect `data_quality.qc_excluded_indices` and `channel_indices` in the GLM summary. Unconnected QC remains descriptive. If a saved template lacks the new port, add the current GLM template or declare an optional input with schema `QCReport` in the Flow.

For separate short- and long-channel summaries, connect `channel_qc` and
`geometry` to `stratified_channel_qc_audit`. Set `sci_threshold` and
`short_channel_max_mm`. A pair at the distance cutoff counts as short.
Every wavelength must meet the SCI threshold. Invalid scores stay in the
denominator, and an empty group has a null pass rate.

## Infer stimulus candidates from Hb

Connect a haemoglobin output to **Hb Stimulus Inference**. The output schema is `HbStimulusCandidates` and its JSON artifact ends in `_desc-hb_stimulus_candidates.json`. It cannot be connected as a measured event table. Select a validated upstream preprocessing route. QC exclusions applied to another GLM branch do not change the input to this node.

```bash
python cli.py infer-stimuli /path/to/recordings --outdir /path/to/review \
  --durations 0 8 24 --hrf-model spm --polarity either \
  --min-score 0.6 --min-fraction 0.5 --min-separation-s 12 --baseline-s 8
```

The CLI accepts native recordings or SNIRF containing CW intensity, OD, or paired HbO and HbR. CW is converted to OD. OD uses TDDR unless disabled with `--no-tddr`, then a configurable pathlength factor (`--ppf`, default 6) for Hb conversion. Optional `--sci-threshold` operates before Hb conversion. Use repeated `--pair S1_D2` options to limit the search. The array API `fnirs_flow.analysis.hb_stimulus.infer_hb_stimuli(hbo, hbr, sfreq, ...)` accepts matching matrices in pairs × samples order, independent of file format.

The CLI option `--bandpass LOW_HZ HIGH_HZ` applies zero-phase FIR filtering after optional TDDR and before Hb conversion. For a paired Hb input it filters the Hb directly. No band-pass filter is applied by default. In a Flow, connect the existing band-pass Atom upstream.

The estimator searches fully observed baseline and response windows. Each candidate duration is convolved with a 32 s Glover or SPM response. A zero duration represents an impulse. Traces and templates are locally linearly detrended. In the default `score_mode=paired` with positive polarity each pair contributes the smaller of the HbO correlation and the negated HbR correlation. Negative polarity reverses both signs. Only pairs meeting `min_score` contribute. Divide their sum by the number of pairs in the evaluated group. At least `min_fraction` of that group must contribute. Each sample uses the strongest qualifying group. Overlapping groups never add votes. Local peaks compete across templates and polarities within `min_separation_s`. Flat traces and windows crossing nonfinite samples do not contribute. BAD annotations mask affected samples.

New templates and the CLI use `support_mode=auto`. With usable optode locations, `local` groups each long pair with its nearest neighbours by midpoint distance. The default group size is five, including the central pair. Pairs shorter than 10 mm and pairs marked bad are excluded from local scoring. Set `--neighborhood-size` to an integer of at least three. If locations are missing, inconsistent or insufficient, `auto` records a warning and evaluates the entire usable probe. Explicit `local` fails in that situation. Use `--support-mode global` for whole-probe support. Saved plans without a mode and the direct Python recording API retain global support.

Inspect `support_mode_used`, `support_groups`, `pairs_excluded` and `warnings` in the JSON. Each candidate lists its evaluated pairs and supporting subset. Searching multiple groups can increase false detections. The score measures agreement with a shape. It has no probability or significance interpretation. Template duration is a hypothesis. No peaks is a valid result. Systemic responses, motion, spatial heterogeneity and individual haemodynamic delays can all change the estimates. Validate using held-out measured triggers and report misses, unmatched candidates and timing errors. Do not use candidates selected from a signal as independent evidence of activation in the same signal.

### Direction-checked CBSI and short-separation regression

For a recording with a known 5 s task duration, reliable short channels and measured geometry, this example filters optical density and regresses short channels. Replace the duration and preprocessing according to the acquisition protocol. No task schedule enters the estimator.

```bash
python cli.py infer-stimuli /path/to/recordings --outdir /path/to/new-review \
  --no-tddr --bandpass 0.01 0.2 --ppf 6 --durations 5 --score-mode cbsi \
  --min-projection-sd 1.5 --support-mode auto --short-regression nearest \
  --max-short-distance-mm 25
```

- **Scoring.** `score_mode=cbsi` subtracts standardized HbR from standardized HbO on jointly finite samples per pair. This is the [Cui et al. contrast](https://doi.org/10.1016/j.neuroimage.2009.11.050) up to scale and offset. Inspired by [Pinti et al.](https://doi.org/10.1016/j.neuroimage.2017.05.001), we evaluate HRF templates over onset and duration. The implementation uses local detrended correlations and omits AIDE's statistical testing and FDR step.
- **Pair evidence.** For a positive response, HbO and HbR must independently correlate positively and negatively with the template before taking the contrast. Reverse both directions for negative responses. Apply `min_score` to the signed contrast correlation. A second check requires the signed template projection to exceed its mean by at least `min_projection_sd` standard deviations across that pair's valid windows for that duration. Set it to zero to disable this check. Windows overlap, so the standardized amplitude has no normal-tail interpretation. With too few varying windows the amplitude check cannot pass. Candidate JSON includes `contrast_r`, `projection_sd`, `hbo_r` and `hbr_r`.
- **Optional superficial correction.** `short_regression=nearest` uses the nearest eligible short pair by midpoint. Each long channel is adjusted separately for each chromophore by centered least squares on jointly finite samples. Retain the short pairs in any explicit pair selection. Verify the assignments under `short_references`. The operation rejects missing geometry, missing or flat references, excessive distances and upstream regression marked by fnirs-flow. Set `short_regression=off` when the input has already been corrected. MNE bad channels and BAD intervals remain excluded from fitting.
- **Distance and specificity.** [Gagnon et al.](https://doi.org/10.1016/j.neuroimage.2011.08.095) found that short-channel proximity mattered and recommended about 15 mm in their setup. Choose the ceiling for your montage. Both that ceiling and the 1.5 SD gate are project settings. Validate them for your probe. A 5 s stimulus template only specifies the modeled duration. It does not supply an onset.
- **Choosing a mode.** Compare unmatched candidates and timing error on held-out recordings with measured markers. Include a task-free control and keep the detection settings fixed across both checks.

### Evaluate candidate timing

Use `fnirs_flow.analysis.hb_stimulus.match_onsets(targets, predictions, tolerance)`
with measured and predicted onsets in seconds. It matches each event at most once,
maximizes the number of matches within the inclusive tolerance, and minimizes total
absolute error among those assignments. Returned signed errors are prediction minus
target. Count unmatched events against the original lengths of both vectors.

## Fit random intercepts from a long table

```bash
python cli.py fit-mixed observations.tsv --outcome estimate --group participant --nested visit \
  --factor condition --factor stage --factor period --factor sequence \
  --interaction condition:stage --output model.json
```

Use one continuous response and one feature per fit. Column names, number of levels, sample size and task schedule are supplied by the study. Omit `--nested` for a single grouping level. Declare continuous predictors with `--covariate`. Every interaction component must be declared. The model uses a group random intercept and, when requested, an independent intercept for each nested level within each group. There must be within-level replication. REML is the default, with `--no-reml` for ML.

The JSON lists factor levels (first lexicographic level is reference), coefficients in original units, asymptotic 95% intervals, uncorrected p values, variance components and fitting warnings. Review singularity and small-sample limitations and apply a multiplicity plan across outcomes. The command rejects missing data, rank-deficient fixed effects and nonconvergence. It does not alter the legacy group design modes or automatically pair recordings.
