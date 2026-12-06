# fNIRS-Flow Adapters I/O Layer Read-Only Audit Report

- Repository: `<REPO_ROOT>` (fnirs-flow v1.3.0)
- Scope: all 16 files under `fnirs_flow/adapters/` (homer3_import/export, analyzir_import/export, nirs_spm_tools, nirsspm_projection, localization_import, shimadzu_layout, vendor_processed_hb, processed_hb_split, processed_hb_mne_bridge, backend_registry, backend_protocol, backend_compatibility, cedalion_io, cedalion_capabilities) were read line by line.
- Method: static audit + small reproduction snippets with `.venv/bin/python` (3.10); pytest was not run, no network access was used, and no repository files were modified (temporary scripts/fixtures were all under `.tmp/audit/` and have been cleaned up).
- Environment limitation: `cedalion` is not installed on this machine; behavior involving Cedalion/external R that lacks in-repository evidence is marked "suspected".
- Conclusion: 10 real defects confirmed, sorted by severity below.

| # | Severity | Location | Category |
|---|--------|------|------|
| 1 | High | homer3_export.py:115 | Data correctness / contract |
| 2 | High | homer3_import.py:417 | Data correctness / silent drop |
| 3 | High | processed_hb_mne_bridge.py:52 | Unbounded size / resource |
| 4 | High | localization_import.py:133 | Silent overwrite / partial import |
| 5 | Medium-high | vendor_processed_hb.py:183 | Data correctness / QC contract |
| 6 | Medium | analyzir_import.py:238 | Data correctness / header parsing |
| 7 | Medium | analyzir_export.py:221 | Code generation injection / error handling |
| 8 | Medium-low | analyzir_export.py:113 | Contract / analysis semantics |
| 9 | Medium-low | backend_registry.py:202 | Error handling / contract |
| 10 | Low-medium | nirs_spm_tools.py:304 | Header parsing |

---

## 1. [High] Homer3 export mixes fnirs-flow parameter names with Homer3 parameter names, silently overwriting real parameters with defaults

**Location**: `fnirs_flow/adapters/homer3_export.py:115` (`convert_flow_to_homer3`; the artifact is written to disk by `write_homer3_config`, and the CLI command `fnirs-flow export-homer3` reaches it directly)

**Key code**:
```python
homer3_step = Homer3ProcessStep(
    name=atom_type,
    func=mapping["func"],
    params={**mapping["params"], **params},
)
```

**Trigger**: exporting with standard flow atoms (in the registry, `bandpass_filter`'s parameters are exactly `l_freq`/`h_freq`, `beer_lambert_law`'s is `ppf`, `block_averaging`'s are `baseline_window`/`response_window`; see `registry/methods.py` and the fixture in this repository's `tests/test_homer3_bidirectional.py`).

**Impact** (reproduced):

```
EXPORT bandpass_filter {'lpf': 0.5, 'hpf': 0.01, 'Order': 2, 'l_freq': 0.01, 'h_freq': 0.2}
EXPORT beer_lambert_law {'DPF': [6, 6], 'ppf': 6.5}
EXPORT block_averaging {'tRange': [-5, 20], 'baseline_window': (-2, 0), 'response_window': (0, 15)}
```

Homer3/AnalyzIR only recognizes `lpf/hpf/Order`, `DPF`, and `tRange`; the real flow parameters hang on `h_freq/l_freq/ppf/...` keys that nothing reads. Therefore:

- The high cutoff is pinned at 0.5 Hz (actually 0.2 Hz, a 2.5× difference), and the low cutoff at 0.01 (which happens to equal the example default, masking the problem);
- `DPF` is always `[6, 6]`, ignoring `ppf` (6.5 in the example);
- The block-averaging window is always `[-5, 20]`, ignoring `(-2, 15)`;
- `write_homer3_mapping_report` outputs only atom→function name, not parameters, so users cannot discover the discrepancy from the report.

That JSON is the artifact the repository claims is "Homer3-compatible and externally reproducible" (module docstring), yet what is replayed externally is a preprocessing pipeline different from flow's — a silent scientific parameter error. Note that `analyzir_export` has a `param_mapper` while `homer3_export` has none at all, which is an implementation inconsistency.

**Minimal fix**: add a `param_mapper` to every `ATOM_TO_HOMER3` entry (the mapping approach in `analyzir_export._r_bandpass_params` can be reused) and emit only Homer3 parameter names; remove the `**params` pass-through, and collect unmappable keys as warnings/`unmapped_params`. Explicitly warn on lossy mappings such as `ppf → DPF` (a single ppf value cannot express a dual-wavelength DPF).

---

## 2. [High] Homer3 `.cfg` positional parameters are dropped wholesale, leaving imported atoms with only default parameters

**Location**: `fnirs_flow/adapters/homer3_import.py:417-418` (parse entry point at `:299`; by contrast `parse_homer3_process_func` uses `_positional_to_dict` at `:375`, but the `.cfg` branch does not)

**Key code**:
```python
# Positional format - return as list wrapped in dict
values = [_try_parse_value(v.strip()) for v in raw.split(",")]
return {"positional": values}
```

**Trigger**: positional parameters are used in `.cfg`, e.g. those written by this repository's own tests:
`[data] = hmrR_BandpassFilt(data, 0.5, 0.01, 2)`, `[data] = hmrR_OD2Conc(data, [6, 6])`.

**Impact** (reproduced):

```
IMPORT hmrR_BandpassFilt {'method': 'bandpass'}      # both 0.2/0.01 cutoffs lost
IMPORT hmrR_MotionCorrectSpline {'method': 'spline'} # p/FrameSize/Weight all lost
IMPORT hmrR_OD2Conc {}                               # DPF lost
```

When there is no `=`, `_parse_homer3_params` returns `{"positional": [...]}`, but `_map_bandpass_params`/`_map_bll_params` only look for `lpf/hpf/DPF`, so the mapper returns an empty dict and the atom enters flow with default parameters, with nothing recorded in `warnings`; the leading `data` handle is not stripped either. Even when named parameters are written, the mapper still silently discards `Order` and any spline information other than `Weight` and `FrameSize` (`_map_spline_params` maps only p/FrameSize).

**Minimal fix**: on the `.cfg` path, strip the leading `data`/`d` handle after `_parse_homer3_params`, then reuse `_positional_to_dict(func_name, values)`; after the mapper returns, write unconsumed keys into `result.warnings`. Also add comment-line filtering to cfg parsing (lines starting with `%`) so that commented-out steps are not imported as active atoms.

---

## 3. [High] Time regularization computes nearest distances with an N×N dense matrix, so an ordinary recording can OOM

**Location**: `fnirs_flow/adapters/processed_hb_mne_bridge.py:52` (`regularize_processed_hb_time`, called for every record by `execution/processed_hb_pipeline.py:476`)

**Key code**:
```python
count = int(np.floor((native[-1] - native[0]) * sfreq)) + 1
target = native[0] + np.arange(count) / sfreq
nearest = np.min(np.abs(target[:, None] - native[None, :]), axis=1)
max_deviation = float(np.max(nearest))
```

**Trigger**: any recording of ordinary length; `sfreq` defaults to 1/median_dt, so `count ≈ n`. Alternatively, the caller sets `target_sfreq_hz` higher than the native sampling rate (the configuration comes from `preset["time_regularization"]` with no upper-bound validation).

**Impact**: `target[:, None] - native[None, :]` allocates `count × n` float64 values, plus intermediate arrays. Measured at n=3000, `tracemalloc` peaks at 144 MB (two 3000² arrays), and 0.02 s covers only the allocation plus reduction time; 20 minutes @10 Hz (n≈12000) comes to about **2.3 GB** peak, so an ordinary laptop/container gets OOM-killed. The `max_interpolation_deviation_s` gate is checked only **after** allocation, so a malicious or misconfigured `target_sfreq_hz` (e.g. 1e4 Hz) exhausts memory before reporting an error. In addition, when n=1, `np.max(np.abs(dt - median_dt))` raises `ValueError: zero-size array` on the empty array instead of going through a structured error.

**Minimal fix**: use `idx = np.searchsorted(native, target)` to take the two neighboring points, `nearest = np.minimum(|target-native[idx-1]|, |target-native[idx]|)`, giving O(n log n) time and O(n) memory; cap `count` (e.g. `count <= 10 * n`), and explicitly reject `n < 2`.

---

## 4. [High] Localization projection import derives output file names from group_id alone, so multiple CSVs silently overwrite one another

**Location**: `fnirs_flow/adapters/localization_import.py:132-135` (`import_projection_coordinate_csv`; the caller `execution/group_executor.py:229-243` passes the shared `outdir/derivatives/localization`)

**Key code**:
```python
safe_stem = _safe_stem(coordinate_set)          # coordinate_set = coordinate_set_id or group_id or source.stem
csv_path = output_path / f"{safe_stem}_projected_mni_channels.csv"
json_path = output_path / f"{safe_stem}_projected_mni_channels.json"
manifest_path = output_path / f"{safe_stem}_projection_import_manifest.json"
```

**Trigger**: during a group run the atom is called for multiple source CSVs, and those files have the same `group_id` (the column name is group_id, and a constant value across subjects is very common), or the template configures the same `coordinate_set_id`.

**Impact** (reproduced): importing `sub-01.csv` then `sub-02.csv` (both `group_id=GROUP_A`) makes the second write use exactly the same three paths as the first; the first run's standardized CSV/JSON/manifest are overwritten, while the first atom's `artifact_paths`/manifest still point to the same paths — `derivatives` contains only the last file's content, and the first subject's data is lost without warning. Under concurrent group execution the two atoms also `write_text` the same path at the same time, which may write truncated JSON. `nirsspm_projection.py:143-146` uses the same naming pattern (`coordinate_set = coordinate_set_id or group_id or source.stem`) and is equally affected.

**Minimal fix**: append a source identifier to the output stem (`source.stem` or the first 8 hex digits of the file's sha256; if `coordinate_set_id` is explicitly configured, also concatenate the atom id), or raise `FileExistsError` when the target already exists; switch writing to a temporary file plus `os.replace` for atomic replacement.

---

## 5. [Medium-high] Non-finite HbT values in vendor processed-Hb bypass the gate while QC/provenance still report pass

**Location**: `fnirs_flow/adapters/vendor_processed_hb.py:182-186` (the finiteness gate covers only hbo/hbr) and `:247` (hbt_status looks only at finiteness), `:282` (parser_status hardcoded to "pass")

**Key code**:
```python
finite_channels = np.isfinite(
    numeric_values[:, [fields[(number, chrom)] for number in channels_numbers for chrom in ("hbo", "hbr")]]
)
if not finite_channels.all():
    raise ProcessedHbParseError("NONFINITE_UNRESOLVED: HbO/HbR data contain non-finite values")
```
```python
hbt_status = "pass" if np.isfinite(err).all() else "fail"
```

**Trigger**: `nan`/`inf` appears in the `totalHb` column (`float("nan")` does not raise `ValueError`, so the per-cell `float()` try/except above does not catch it).

**Impact** (reproduced): `hbt_validation` returns `[[0.05 0.05 nan 0.05]]`, `ParserQC.status="pass"`, `warnings=()`, `provenance.parser_status="pass"`, and only `hbt_check_status="fail"` and `hbt_mae/rmse=nan`. Direct API/CLI (`fnirs-flow split-processed-hb`) consumers receive HbT containing NaN and keep processing it; the flow pipeline then gets NaN from `nan > tol`, `nan <= max` is False, and the record is excluded as `HBT_TOLERANCE_EXCEEDED`, misattributing the cause to "HbT exceeds tolerance" rather than "data is non-finite", while `observed_value` is written as NaN (a non-canonical NaN in JSON/CSV). In addition, the semantics of `hbt_check_status` are merely "finite" and completely ignore the `hbt_mae` tolerance, so the naming does not match the external contract.

**Minimal fix**: include the hbt columns in `finite_channels` (raise `NONFINITE_UNRESOLVED` as well when present); derive `ParserQC.status`/`parser_status` from the warnings/fail state (do not write pass when >=warn); make `hbt_check_status` return `pass/fail/unavailable` based on tolerance, or rename it to `hbt_finite_status`.

---

## 6. [Medium] AnalyzIR import parameter parsing silently loses positional arguments and truncates scientific notation

**Location**: `fnirs_flow/adapters/analyzir_import.py:238` (`_extract_r_param` numeric regex) and `:133-147` (the bandpass mapper reads only named parameters; `:375` strips only the data handle)

**Key code**:
```python
pattern = rf"{param_name}\s*=\s*([-+]?\d*\.?\d+)"
match = re.search(pattern, r_params)
```
```python
lpf = _extract_r_param(r_params, "lpf")
hpf = _extract_r_param(r_params, "hpf")
```

**Trigger**:
1. The R script uses positional arguments that the module docstring itself declares as supported: `data <- hmrR_BandpassFilt(data, 0.5, 0.01)`;
2. Parameters use scientific notation: `lpf=1e-3`, `hpf=1.5e-2`.

**Impact** (reproduced):

```
hmrR_BandpassFilt {'h_freq': 1.0, 'l_freq': 0.01, 'method': 'bandpass'}   # 1e-3 truncated to 1.0
hmrR_BandpassFilt {'method': 'bandpass'}                                  # all positional parameters lost
```

The first case reads a 0.001 Hz high cutoff as 1.0 Hz (1000×); the second discards both the 0.5/0.01 cutoffs wholesale — neither produces a warning. The imported pipeline therefore differs from the source analysis parameters, and `write_import_report` lists only function names, so this cannot be discovered. The JSON path goes through these same mappers (`parse_analyzir_json` converts the dict to an R string), and `_to_r_value` also generates scientific-notation text for floats such as `1e-05`, triggering the same truncation.

**Minimal fix**: change the numeric regex to `[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?` and validate conversion failures; build a positional-parameter order table for each function (stripping the leading `data`/`d` argument) consistent with `homer3_import._positional_to_dict`; when no known parameter can be parsed, write warnings instead of silently returning defaults.

---

## 7. [Medium] Generated AnalyzIR R scripts do no string escaping/quoting: script syntax is broken and R code injection is possible

**Location**: `fnirs_flow/adapters/analyzir_export.py:221-222` (list parameters `str()`-ed element by element) and `:247` (paths inserted directly into R string literals)

**Key code**:
```python
elif isinstance(val, list):
    r_vec = ", ".join(str(v) for v in val)
    parts.append(f"{key}=c({r_vec})")
```
```python
script.data_load_cmd = f'data <- load("{data_path}")'
```

**Trigger**: `atoms` contains a string-list parameter (`estimate_contrast`'s `contrasts: ["A>B"]` is the registry default form), or `data_path`/`output_dir` comes from user input and contains `"`, `\`, or a newline.

**Impact** (reproduced):

```r
data <- load("my "quoted" data.snirf")          # syntax broken
data <- hmrR_GLM(data, contrasts=c(A>B))        # unquoted, so A>B is treated as a symbol/comparison: syntax or semantic error
```

The generated `fnirs_pipeline.R` is written out by the CLI `export-analyzir` and is usually executed by the user in R: with a quote in the path the script simply cannot be parsed; more seriously, arbitrary R expressions can be injected through paths/parameters (e.g. `"); system("..."); #`), constituting code injection. A related problem: R's `load()` reads only `.RData/.rda` and returns a character vector of the loaded object names, so `data` becomes a character vector rather than data, and SNIRF cannot be loaded at all — hence even with correct syntax the script is not a runnable artifact.

**Minimal fix**: use consistent R literal encoding (escape `\`, `"` and newlines in double-quoted strings, or use `shQuote`); quote string elements in lists individually; use a read function that matches the data format; after generation, validate syntax with `Rscript -e 'parse(...)'` and raise an error on failure instead of writing to disk.

---

## 8. [Medium-low] `build_design_matrix`/`estimate_contrast` are collapsed into three sequential `hmrR_GLM` calls (suspected that the external API does not accept these parameters)

**Location**: `fnirs_flow/adapters/analyzir_export.py:108-122`

**Key code**:
```python
"first_level_glm": {"func": "hmrR_GLM", "params": {}, ...},
"build_design_matrix": {"func": "hmrR_GLM", "params": {}, ...},
"estimate_contrast": {"func": "hmrR_GLM", "params": {}, ...},
```

**Trigger**: the standard analysis chain `build_design_matrix → first_level_glm → estimate_contrast`.

**Impact** (generated script reproduced):

```r
data <- hmrR_GLM(data, hrf_model="glover")
data <- hmrR_GLM(data, method="OLS")
data <- hmrR_GLM(data, contrasts=c(A>B))
```

One GLM stage in flow is expanded into three GLM calls: from the second call onward the GLM result is treated as input data, and `hrf_model`/`method`/`contrasts` are not parameters of `hmrR_GLM` either (the parameter set on the Cedalion/AnalyzIR side is not verified by this repository, so it is marked "suspected"). The result is either a script that fails to run or repeated fits that produce statistical results different from flow's; meanwhile `write_analyzir_mapping_report` marks all three steps as Mapped, with no "merged/unmappable" indication.

**Minimal fix**: in `convert_flow_to_analyzir`, recognize `build_design_matrix`/`estimate_contrast` as GLM configuration fragments and merge them into a single `hmrR_GLM` step; when merging is impossible, put them in `unmapped_atoms` and explain this in the report.

---

## 9. [Medium-low] Backend `load()` only catches ImportError/AttributeError, so import-time errors pass through unchanged and the root cause is lost

**Location**: `fnirs_flow/adapters/backend_registry.py:196-204` (`load`) and `:215-219` (the `BackendLoadError` raised by `create` has no cause)

**Key code**:
```python
try:
    module = importlib.import_module(module_path)
    backend_class: type[BackendProtocol] = getattr(module, class_name)
    ...
except (ImportError, AttributeError) as e:
    logger.warning(...)
    return None
```

**Trigger**: a backend module raises an exception other than `ImportError`/`AttributeError` during import, e.g. a native library the adapter depends on is missing (`OSError`), or module-level initialization raises `RuntimeError`/`ValueError`. In this case `find_spec` can still locate the module, so `is_available()` returns True.

**Impact** (reproduced with a temporary package): `registry.is_available("broken")` returns True; `registry.load("broken")` lets `OSError: libfoo.so missing` pass straight through; `create()` raises it unchanged as well. `execution/orchestrator_impl.py::_create_backend_adapter` converts only `BackendNotAvailableError`/`BackendLoadError`/`ValueError` into a structured `ImportError`, so the user gets an unwrapped traceback instead of the "backend failed to load/please reinstall" guidance; and on the path where `load()` returns None, the `BackendLoadError` raised by `create()` has `cause` set to None, the original OSError remains only in the logs, and the structured error loses its root cause. `describe()` simultaneously reports `is_available=True` and then a failing `create()`, so the capability declaration is inconsistent with actual loadability.

**Minimal fix**: have `load()` catch `Exception`, store it, and expose it via `BackendLoadError(cause=...)` (or record last_error); have `create()` propagate the cause; have `is_available` at least evaluate module importability (or cache import-time failures as not-available), avoiding the contradictory state of "available but fails to load".

---

## 10. [Low-medium] NIRS-SPM header check reports a mis-inferred channel count, drops integer wavelengths, and still leaves issues empty

**Location**: `fnirs_flow/adapters/nirs_spm_tools.py:304` (channel-count heuristic) and `:297` (wavelengths match decimals only)

**Key code**:
```python
if measurement_columns:
    inferred_channels = measurement_columns // (3 if measurement_columns % 3 == 0 else 2)
```
```python
wavelengths.extend(float(value) for value in re.findall(r"\d+\.\d+", line))
```

**Trigger**: the measurement column count is divisible by 3 but is actually 1 column per channel (or 2 wavelengths per channel); wavelengths are written as integers (`Wavelength 760 850`).

**Impact** (reproduced): for a file with 12 measurement columns and 6 `(1,1)…(6,6)` channel pairs in the header, the report gives `inferred_channels=4` (the actual count is 6; `3 if %3==0 else 2` assumes 3 chromophore columns per channel); `wavelengths=[]` (`\d+\.\d+` does not match the integers 760/850); `issues=""`, i.e. the report marks that file as having a "valid header", and the `valid_headers` count includes it. If downstream code relies on this report for channel-count/wavelength QC, it gets wrong metadata with no warning (the function does not touch signals, so this is a metadata error rather than numeric corruption).

**Minimal fix**: prefer the number of `(x,y)` pairs in the header, or the `[Channels]`/`Channels=` section, for the channel count; when the column-count heuristic does not divide evenly or is ambiguous, output `None` and add an issue (e.g. `channel_inference_ambiguous`); change the wavelength regex to `\d+(?:\.\d+)?`, and add a `wavelengths_not_found` issue for missing wavelengths.

---

## Appendix: Points confirmed to have no problems during the audit (to avoid duplicate investigation)

- `shimadzu_layout`: fail-closed for both binary and invalid INI, `interpolation=None`; no exploitable defect found (but it always returns `channels: []`, which is an incomplete capability rather than a defect).
- `backend_compatibility`: performs only static version-conflict determination; the logic is consistent with the dependency profile.
- `cedalion_io` / `cedalion_capabilities`: no calls from production code (used only by integration tests); no reachable real defect found. `glm_fit_with_uncertainty` sharing `fit` with `glm` is duplicate capability, but there are no consumers, so no entry is listed.
- `processed_hb_split`: shape/label alignment validation is adequate; the comment on writing `npz` through a file handle matches the actual behavior.
- The other two functions in `nirs_spm_tools` (inventory, probe_layout_split) have complete path and column validation.
