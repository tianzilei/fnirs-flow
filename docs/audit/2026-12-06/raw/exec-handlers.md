# fnirs-flow v1.3.0 Execution Handler Security/Correctness Audit

Scope: 18 files under `fnirs_flow/execution/` (scientific/acquisition/builtin/deep_learning/processed_hb_*/result_outputs/artifact_writer/artifacts/provenance/failures/models/dag_payload/operations/operation_*).
Method: line-by-line reading + reproduction with minimal snippets in `.venv` (pytest not run, no network, no repository files modified). All "measured" conclusions come from code snippets executed in this session.

Severity ordering is as follows (the first 5 entries are silent, incorrect scientific results; after being triggered, the flow is still marked completed).

---

## 1. [Critical] `pca_denoising` / `ica_denoising` return component space instead of the denoised signal, completely silent under default parameters

- Location: `fnirs_flow/execution/scientific_handlers.py:303-314` (`_replace_raw` see `:164-173`)
- Trigger: any flow using `pca_denoising` / `ica_denoising` (registered in the registry, reachable via `generic_handler_factory`, confirmed).
- Impact:
  - `pca_denoising(n_components=k)` returns the **(k, n_times) principal component scores**, and the channel count changes from n to k; when `_replace_raw` constructs a `RawArray` it throws because the channel count does not match, and after being swallowed by `except Exception` it **silently degrades to an ndarray** (losing ch_names/units/type). Observed: 6-channel Raw + `n_components=2` → returns `ndarray (2, 60)`.
  - With the default `n_components=None`, k=min(n_chans,n_times)=n_chans, the shape is unchanged and the type is still Raw, but the data is rotated into principal component space, and downstream keeps treating it as "channels" for GLM/QC with no error at all (observed: returns `RawArray`, only the values are rotated).
  - `ica_denoising` is the same: it returns the ICA time series without performing any component removal/back-projection; FastICA failing to converge also only produces a warning.
- Key code:
  ```python
  model = (PCA(n_components=n) if op == "pca_denoising"
           else FastICA(n_components=n or min(data.shape), random_state=0, whiten="unit-variance"))
  transformed = model.fit_transform(data.T).T
  return _replace_raw(raw, transformed)
  ```
- Minimal fix: denoising must back-project (`X_clean = (S - S_artifact) @ A.T` or `pca.inverse_transform`), preserving the original channel count and info; change the `except Exception` in `_replace_raw` to an explicit failure (or catch only known exceptions and record a warning); make a change in `n_components` an explicit error.

---

## 2. [Critical] The formulas of `eta_squared` and `bayes_factor` are unrelated to the data, and the output is always a predictable value

- Location: `scientific_handlers.py:387` (eta_squared), `:676-682` (bayes_factor)
- Trigger: calling `eta_squared`, `bayes_factor` (both are in `SCIENTIFIC_OPERATIONS`; registry confirmed executable as `generic_handler_factory`).
- Impact (observed):
  - `eta_squared` is always equal to `1/(1+n/(n-1)^2)`, determined only by sample size: n=10 → 0.8901, n=100 → 0.9899, unrelated to effect size; constant input → `nan` (the RuntimeWarning is recorded as a warning; the result is still `{"eta_squared": nan}`).
  - `bayes_factor` is always equal to `n^-0.5`: n=10 → 0.3162, n=100 → 0.1, and n=100 all-zero data still yields 0.1; `t` is only returned as an auxiliary field and does not participate in the BF computation. The more samples, the smaller the BF — the opposite direction from evidence accumulation.
- Key code:
  ```python
  return {"eta_squared": float(np.var(x) / (np.var(x) + np.var(x, ddof=1) / max(1, len(x) - 1)))}
  ...
  bic_alt = n * np.log(max(np.var(x - np.mean(x)), np.finfo(float).eps)) + 2 * np.log(n)
  bic_null = n * np.log(max(np.var(x), np.finfo(float).eps)) + np.log(n)
  return {"bf10": float(np.exp((bic_null - bic_alt) / 2)), "t": t}
  ```
- Minimal fix: eta² must use between-group/total sums of squares (`SS_between/SS_total`, requires grouped input); the BF's BIC must compare two different models on the same response variable (H0 with no effect vs H1 with an effect), and must not take the log of `var(x)` and `var(x-mean(x))`; when this cannot be implemented, `raise NotImplementedError` instead of returning an approximate value.

---

## 3. [Critical] Group-level statistics output `p=0.0` (the strongest significance) and a zero-width CI when variance is zero, instead of raising an error

- Location: `fnirs_flow/execution/result_outputs.py:276-294`
- Trigger: the beta of every subject under the same ROI/contrast is exactly identical (flat channel, quantized beta, single value injected repeatedly, etc.; `std_beta` is 0).
- Impact (observed): `ROIResult(beta=0.5)` × 3 subjects → `p_value=0.0`, `confidence_interval=(0.5, 0.5)`, `std_beta=0.0`. `se = std/√n = 0`, so `ttest_1samp` yields `t=inf` → `p=0.0`, which is then treated as "highly significant" and written verbatim into `group_summary.csv` / `group_summary.json`. Zero variance should be undefined and must not yield maximum significance.
- Key code:
  ```python
  n = len(betas)
  if n > 1:
      t_stat, p_value = stats.ttest_1samp(betas, 0)
      se = std_beta / np.sqrt(n)
      ci_lower = mean_beta - t_crit * se
  ```
- Minimal fix: before `ttest_1samp`, check `se == 0` (or `np.ptp(betas) == 0`): return `p_value=None`/`nan` + an explicit `reason_code` (such as `ZERO_VARIANCE`), or mark the entire summary as failed; outputting a finite p value is forbidden.

---

## 4. [Critical] RLS/Kalman use `np.empty_like` + `zip` truncation, silently outputting uninitialized samples when the reference is too short

- Location: `scientific_handlers.py:341-360` (core `:352-359`)
- Trigger: the `reference` length of `rls` / `kalman` is smaller than the signal length (or the reference field lengths are inconsistent, commonly seen when the reference channel and data sampling points are misaligned).
- Impact (observed): `data=(1,10)`, `reference=len 4` → the first 4 samples of the output are recursion values, and the **last 6 samples are never written** (undefined memory from `np.empty_like`; in this run's fresh process it measured 0.0, but a long-lived process reusing heap memory would show the previous run's residual data). `zip(row, ref)` silently truncates, with no length validation, no warning, and the result is marked success. With `data=(1,16)`/`ref=len 3`, 13/16 samples are undefined.
- Key code:
  ```python
  corrected = np.empty_like(row)
  for j, (sample, nuisance) in enumerate(zip(row, ref)):
      ...
      corrected[j] = err
  out[ci] = corrected
  ```
- Minimal fix: before entering the loop, `if ref.size != row.size: raise ValueError(...)`; change the buffer to `np.zeros_like` (or explicitly `fill(np.nan)`); fail explicitly when the reference is empty/contains NaN.

---

## 5. [Critical] `bootstrap_confidence_interval` rebuilds a same-seed RNG on every iteration → the CI is always zero-width and offset from the point estimate; `power_analysis` performs no power analysis

- Location: `scientific_handlers.py:735-741` (`power_analysis` is in the same branch, see `:731`)
- Trigger: calling `bootstrap_confidence_interval` or `power_analysis`.
- Impact (observed): `x=0..9, n_boot=200` → `{"estimate": 4.5, "ci": [3.3, 3.3]}`. `default_rng(0)` is called inside the list comprehension on every iteration, so all 200 resamples are identical → the quantiles degenerate to a single resample mean (3.3), which is both zero-width and does not contain the estimate (4.5); the confidence interval is completely invalid. `power_analysis` falls into the same branch and returns only the mean + this invalid CI, with no power/sample-size computation at all.
- Key code:
  ```python
  boot = np.array([
      np.mean(np.random.default_rng(0).choice(x, x.size, replace=True))
      for _ in range(int(p.get("n_boot", 1000)))
  ])
  return {"estimate": float(np.mean(x)), "ci": [float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))]}
  ```
- Minimal fix: move `rng = np.random.default_rng(int(p.get("random_state", 0)))` outside the loop and reuse it; `power_analysis` must either implement power/sample-size formulas or explicitly `raise NotImplementedError`, and must not return a bootstrap CI passed off as power.

---

## 6. [High] processed-Hb: a failed `continue` in the window/ML branch removes the record from the **primary GLM analysis**, contrary to what the comment says

- Location: `fnirs_flow/execution/processed_hb_pipeline.py:501-514` (see also `:530-555`, `:556-569`, `:586-600`)
- Trigger: the manifest supplies `window_set_uri` (or it is missing/corrupt), `channel_annotation_path` is missing/mapping fails, `artifact_mask_uri` is missing or cannot be read — all of these are window QC/feature ancillary branches.
- Impact: `except ...: rows["exclusions"].append(...); continue` sits inside `for run in manifest.runs:`, before GLM/design/estimate, so an error in one ancillary branch **skips all first-level analysis after that record's run rows**: no designs/estimates/contrasts/residual_qc are produced, and no window row is written. The comment (`:484-486`) explicitly states "Keep this separate from the first-level GLM rows ... do not alter model eligibility", but the implementation does the opposite. It manifests as "analysis succeeded + completed_with_exclusions", yet the subject silently disappears from the primary results, and acceptance's `frozen_record_count` counts only run rows, so it cannot detect the missing estimates.
- Key code:
  ```python
  except Exception as exc:
      rows["exclusions"].append({..., "reason_code": "WINDOW_SET_INVALID", ...})
      continue
  ```
- Minimal fix: on an ancillary branch failure, skip only that record's feature/window writes (after recording exclusions, `break` out of the window block or set `window_set=None`); do not `continue` the whole record; the primary GLM's eligibility is determined only by `analysis_included/event_primary_eligible`.

---

## 7. [High] `fnirs_record_id`/`model_id` are joined into output paths without sanitization, and can write outside `derivatives/`

- Location: `fnirs_flow/execution/processed_hb_outputs.py:102-113`
- Trigger: `fnirs_record_id` (or the design bundle's `model_id`) in `data_manifest.json` contains `../`, an absolute path, or system-reserved characters. `ProcessedHbRun.fnirs_record_id` is just a plain `str` (`fnirs_flow/data/processed_hb_models.py:17`) with no pattern validation; the manifest comes from a project/import package (`package_importer`, CLI) and is untrusted input.
- Impact (observed): `record_id="../../escaped"` → the file is written one level above `derivatives/` (in this run it landed at `.../escaped.csv.gz`, the parent directory of the output directory), and the returned relative path `native_timestamps/../../escaped.csv.gz` is also written into `design_matrix_manifest.csv` / provenance; `analysis_manifest["output_artifact_sha256"]` is computed with `derivatives.rglob`, and the escaped file is not in the manifest → an artifact outside the manifest and not auditable appears on disk. An attacker can use `../../...` to overwrite any writable file outside the output tree.
- Key code:
  ```python
  path = root / "native_timestamps" / f"{record_id}.csv.gz"
  ...
  path = root / "design_matrices" / f"{record_id}__{bundle.model_id}.csv.gz"
  ```
- Minimal fix: whitelist-sanitize `record_id`/`model_id` (e.g. `re.sub(r"[^A-Za-z0-9_.-]", "_", ...)`, rejecting a leading `.`), or assert with `resolved.relative_to(root)` before writing; add a pydantic pattern for these two fields when parsing the manifest.

---

## 8. [High] Manifest path resolution accepts absolute paths, `..` escapes, and basename fallback, allowing arbitrary local files to be read/silently binding the wrong file

- Location: `fnirs_flow/execution/processed_hb_pipeline.py:63-74` (`_resolve`), `:77-90` (`_resolve_manifest_artifact`)
- Trigger: the manifest's `signal_uri` / `events_uri` / `artifact_mask_uri` / `window_set_uri` / `channel_annotation_path` is crafted as an absolute path, `external-data://x/../../target`, or "missing path + same-named file".
- Impact (observed):
  - `_resolve("/etc/hosts", data_root)` returns `/etc/hosts` directly (`Path(value).is_file()` takes precedence over the `data_root` constraint);
  - `_resolve("external-data://x/../secret.txt", data_root)` returns `data_root/../secret.txt`, escaping `data_root`;
  - when `subjA/raw.txt` is missing, `_resolve_manifest_artifact("subjA/raw.txt", compiled, compiled)` falls back to `compiled/raw.txt`, and testing read `"ROOT-OTHER"` from another file → analysis continues with the wrong subject/sidecar data and no warning.
- Key code:
  ```python
  path = Path(value)
  if path.is_file():
      return path
  ...
  candidate = Path(data_root) / relative
  if candidate.exists():
      return candidate
  ...
  basename_candidate = root / Path(value).name
  ```
- Minimal fix: all manifest paths must be relative and, after normalization, validated with `resolve().relative_to(data_root)` (or the corresponding root), rejecting absolute paths and `..`; remove the basename fallback (`FileNotFoundError` when not found), and make `data_root` a mandatory parameter rather than an optional bypass.

---

## 9. [High] The generic implementations of several MethodAtoms return unrelated results yet mark success (`alff_falff` only detrends, `block_average`/`artifact_detection` return the input as-is)

- Location: `scientific_handlers.py:298-302` (alff_falff), `:724-730` (block_average / artifact_detection)
- Trigger: a flow uses `alff_falff`, `block_average`, or `artifact_detection` (registry confirmed all executable). Note that `signal_quality_check` is registered first by builtin, so it goes through native QC; these three do not.
- Impact (observed): the array returned by `alff_falff` is element-wise identical to `scipy.signal.detrend(x)` (ALFF/fALFF should be low-frequency power metrics, not a detrended time-domain signal); `block_average` returns `{"data": <original data>, "n_channels": ..., "finite": ...}` with no averaging at all (the real `block_averaging` is a different op); `artifact_detection` likewise returns only the raw data and finite flags, with no detection result. All three always report `status=completed`, so downstream receives raw data disguised as the target metric.
- Key code:
  ```python
  if op in {"detrending", "alff_falff"}:
      from scipy.signal import detrend
      data = _array(raw)
      return _replace_raw(raw, detrend(data, axis=-1))
  ...
  if op in {"block_average", "artifact_detection", "signal_quality_check", "batch_effect_diagnostics"}:
      data = _array(raw)
      return {"data": data, "n_channels": int(data.shape[0] if data.ndim > 1 else 1), "finite": bool(np.isfinite(data).all())}
  ```
- Minimal fix: remove the ops whose semantics are unimplemented from `SCIENTIFIC_OPERATIONS` or change them to `raise NotImplementedError` (the compile gate will fail rather than silently complete); if kept, `alff_falff` should at least output band power, `block_average` should delegate to the adapter implementation of `block_averaging`, and `artifact_detection` should output a detection mask/reason code.

---

## 10. [Medium] Non-finite value validation of run result tables is incomplete, causing invalid JSON and "a failed run leaves partial artifacts"

- Location: `fnirs_flow/execution/artifact_writer.py:53-84` (check `:58-61`, write to disk `:67-72`, register artifact `:73-84`)
- Trigger: `np.float32("nan")` appears in a channel/roi row, NaN in a nested list/dict, or one row kind contains a top-level `float('nan')`.
- Impact (observed):
  - The check only recognizes top-level `isinstance(value, float)`; `np.float32` is not a subclass of `float`, and nested arrays are not traversed. So `json.dumps` still writes a bare `NaN` token with the default `allow_nan=True` (a strict JSON parser fails; in testing a strict parse reported `bad const NaN`), and CSV writes `"[0.0, nan]"`; a `np.float32` NaN makes `json.dumps` throw `TypeError` (not `ValueError`), in the middle of writing to disk.
  - Validation runs in kind order: channel rows pass first and are **written to disk and the artifact registered**, then roi rows throw `ValueError` because of NaN; `run_executor` catches it and marks the run failed, but the channel json/csv and `run_result.artifacts` are already on disk (in testing two residual files remained) → partial artifacts of a failed run enter the artifact manifest.
- Key code:
  ```python
  for key, value in row.items():
      if isinstance(value, float) and not math.isfinite(value):
          raise ValueError(f"Non-finite {kind} result at row {row_index}, field '{key}'")
  json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
  ```
- Minimal fix: first perform recursive finiteness validation over all rows (`np.asarray(...)`/`np.isfinite` or traversing nested containers, covering `np.floating`), then write uniformly; `json.dumps(..., allow_nan=False)`; write via a temporary file + `replace`, and on failure at any step delete the files already written and clear this run's artifact list.

---

## Appendix: Points checked but not included in the top ten (for later cherry-picking)

- `processed_hb_pipeline.py:859`: `record_pair_success = len(bundles) == 3` conflicts with the `preset["models"]` subset feature at `:673-685` — when only 1–2 models are selected, all records are judged failed, and the manifest's `successful_record_pairs_by_chromophore` is always 0; `:1236` also uses `preset["models"]` directly, so a custom preset missing that key raises KeyError after all computation has finished.
- `processed_hb_acceptance.py:91-95`: `json.loads(regressor_names_json)` is outside the try, so a single row of bad JSON crashes the entire acceptance report (in testing: JSONDecodeError) instead of recording a failed check; `:188` raises AttributeError for a non-dict `analysis_manifest.json`; `:190-193` joins manifest keys into `derivatives / key`, which likewise allows path-traversal reads.
- `acquisition_handlers.py:47-49`: when `source_handle` is specified but does not exist in the source dict, the entire dict is silently bound; `_emit` writes the report first and then computes `file_hash` for each `files` entry, and when the writer produced no file it throws FileNotFoundError, leaving the written files and registered artifacts in a half-finished state.
- `deep_learning_handlers.py:138-147`: `accuracy/predictions` are both computed on the training set (no train/val split), `DataLoader(shuffle=True)` is not seeded, `epochs` defaults to 1, so the reported "accuracy" is in-training accuracy and is not reproducible.
- `operations.py:122-128`: when registering a duplicate alias, `operation_id` is written before the error is thrown, leaving the registry in a half-registered state; `operation_dispatcher.canonicalize` and the module-level `canonical_operation` give different results for an already-registered alias (only the latter returns the canonical id).
