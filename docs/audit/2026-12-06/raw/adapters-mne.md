# fnirs-flow v1.3.0 Adapter Read-Only Audit (MNE-NIRS / Cedalion)

- Repository: `<REPO_ROOT>`
- Scope (full read): `mne_nirs_adapter.py`, `mne_nirs_preprocessing.py`, `mne_nirs_analysis.py`, `mne_nirs_io.py`, `mne_nirs_steps.py`, `cedalion_adapter.py`, `cedalion_steps.py`, `cedalion_bindings.py`
- Environment: Python 3.10.22; MNE 1.12.1; mne-nirs 0.7.3; SciPy 1.15.3 (project `.venv`) and 1.17.1 (`.venv-atoms`). Cedalion is not installed, so conclusions involving Cedalion runs are static review.
- Method: read-only static review + small runtime probes (`HOME=$PWD/.tmp/home`); pytest was not run, no network access was used, and the repository was not modified (except this report).

## Summary of Conclusions

10 real defects in total: 3 high severity (#1-#3: GLM statistical basis, SNR numerical stability, QC sampling-rate inconsistency), 2 medium-high (#4-#5: loss of data metadata, silent failure of short-channel method), and 5 medium/low severity. Fix the first three with the highest priority; they cause the default pipeline to produce untrustworthy statistics or QC results without raising any error.

| # | Severity | Location | One-line issue |
|---|--------|------|------------|
| 1 | High | `mne_nirs_analysis.py:224,304,331` | `noise_model="ar1"` is only recorded; the fit is always OLS |
| 2 | High | `mne_nirs_preprocessing.py:294-302` | `butter`+`filtfilt` blow up numerically at fs≥25 Hz; SNR can reach hundreds of dB or `-inf` |
| 3 | High | `mne_nirs_preprocessing.py:343` | `detect_bad_channels` internally fixes fs=10, inconsistent with the SNR computed and reported by the adapter at the real fs |
| 4 | Medium-High | `mne_nirs_adapter.py:49-56` | `RawArray` reconstruction loses annotations and `_fnirs_flow_acquisition`, which can make MBLL silently fall back to DPF=6.0 |
| 5 | Medium-High | `mne_nirs_preprocessing.py:622-630` | Non-`linear` short-channel regression methods silently skip correction but are still recorded as executed |
| 6 | Medium | `mne_nirs_analysis.py:72-89` | Trials whose baseline window is out of bounds are still included in the average (no baseline correction), and zscore can produce NaN |
| 7 | Medium | `mne_nirs_preprocessing.py:582-584` | CBSI formula is wrong: clean anti-correlated signals are split into "HbO≈artifact, HbR≈functional signal" |
| 8 | Medium-Low | `mne_nirs_adapter.py:421-425` | The error message claims `cbsi` is supported, but the actual branch raises immediately; imported CBSI pipelines cannot execute |
| 9 | Low | `mne_nirs_adapter.py:61-73` | The so-called "content hash" takes only the first and last 100 samples each; different data can yield the same `sha256` |
| 10 | Low | `cedalion_adapter.py:186-188` / `cedalion_steps.py:51-56` | Multi-recording SNIRF prompts "set recording_index", but the adapter has no such parameter, so the file cannot be read |

---

## 1. High: `noise_model` is silently ignored; AR(1) results are actually OLS

**Location**: `fnirs_flow/adapters/mne_nirs_analysis.py:224` (parameter), `:304` (OLS solve), `:319-333` (writes `noise_model` back unchanged)

**Trigger**: any GLM going through `MneNirsAdapter.fit_first_level_glm` / `first_level_glm`. The adapter and execution-layer defaults are both `noise_model="ar1"` (`mne_nirs_adapter.py:916`, `execution/builtin_handlers.py:234`), so it is hit whenever the node template does not override it.

**Impact**: the function never reads `noise_model` to select the fit/covariance; `std` and `t_stats` all come from the OLS results of `np.linalg.lstsq`, yet they are labeled `ar1` in the return value and in provenance. With positive autocorrelation the t-values inflate substantially, and the report gives over-significant results without any warning.

I verified this with simulated data with AR(1) ρ=0.78 (n=600, single condition + constant):

- Adapter (labeled ar1): beta=1.6889, t=12.255
- Correct Prais-Winsten AR(1): beta=1.7089, t=5.259

The t-value is inflated by about 2.3×. The repository already has an AR(1) implementation in `analysis/first_level_solvers.py`, but this adapter does not use it.

**Minimal fix**: for `noise_model != "ols"`, call `fit_first_level(..., solver_requested=noise_model)` (per channel), or implement Prais-Winsten and update the SE accordingly; raise immediately for an unknown `noise_model` instead of writing back an unused label.

**Key code (≤5 lines)**:
```python
scaled_betas = np.linalg.lstsq(X, scaled_data.T, rcond=None)[0].T
...
"noise_model": noise_model,
```

---

## 2. High: SNR's IIR filter is numerically unstable; output is invalid at common sampling rates

**Location**: `fnirs_flow/adapters/mne_nirs_preprocessing.py:294-302` (`butter` returns `ba`, `filtfilt` uses that `ba`)

**Trigger**: `compute_snr` is called by `compute_snr_qc` / `compute_advanced_qc` with the real sampling rate, and `fs` is about 25 Hz or above (50 Hz and 100 Hz are common fNIRS sampling rates); the longer the recording, the worse it gets. At 50 Hz sampling the 0.01 Hz low end of the signal band has a normalized frequency of only 0.0004, and the transfer-function coefficients of a 4th-order bandpass are extremely badly conditioned.

**Impact**: `filtfilt` output can reach 1e22–1e39, squaring then overflows, and `snr_values` becomes hundreds of dB or `-inf`. I measured a 60 s synthetic signal (0.1 Hz signal + noise):

- fs=10 Hz: SNR≈29.0 dB
- fs=50 Hz: SNR≈472.9 dB
- fs=100 Hz: SNR≈808.2 dB

At 10 minutes and fs=50 Hz it overflows directly to `-inf`, and all channels fail in `snr_check`. `compute_advanced_qc`'s `snr_min` also writes out `-Infinity` (not strict JSON). This is not a threshold problem but a filter implementation error.

**Minimal fix**: switch to second-order sections: `butter(..., output="sos")` + `sosfiltfilt`, and adjust `min_samples` per the SOS padlen rule (e.g. `3*(2*n_sections+1)`); add fixed regression tests for fs=10/19.53/50/100.

**Key code (≤5 lines)**:
```python
b_signal, a_signal = butter(4, [signal_band[0], signal_high], btype="band", fs=fs)
...
signal_filtered = filtfilt(b_signal, a_signal, data[ch, :])
noise_filtered = filtfilt(b_noise, a_noise, data[ch, :])
```

---

## 3. High: `detect_bad_channels` fixes fs=10, so it is not the same metric as the reported SNR

**Location**: `fnirs_flow/adapters/mne_nirs_preprocessing.py:313` (signature has no fs), `:343` (`compute_snr(data)` uses the default `fs=10.0`)

**Trigger**: `MneNirsAdapter.compute_advanced_qc` first computes `snr_values` with `raw.info["sfreq"]` (`mne_nirs_adapter.py:558`), then calls `detect_bad_channels(data, ...)`; the latter computes SNR again internally, but with the default 10 Hz. Any data not sampled at 10 Hz hits this.

**Impact**: the returned `snr_values` and `bad_channel_mask` come from different filters/sampling rates; at high fs, and when affected by item 2, you can get directly "mask judges the channel good while the reported SNR is `-inf`". I constructed a signal at fs=50 Hz, 10 minutes, with CV only 0.014: `compute_snr(data, fs=50)=[-inf]`, while `detect_bad_channels` gives `bad_mask=[False]` and `snr_bad=[False]`. In addition, CV/SNR are computed twice, so future parameters cannot be unified.

**Minimal fix**: add an `fs` parameter to `detect_bad_channels` (or have it accept the already-computed `cv_values`/`snr_values` directly), pass `raw.info["sfreq"]` from the adapter, and delete the internal duplicate computation.

**Key code (≤5 lines)**:
```python
snr_values = compute_snr(data)                         # 343: fs defaults to 10.0
snr_values = compute_snr(data, fs=raw.info["sfreq"])   # adapter:558
```

---

## 4. Medium-High: `_copy_raw_with_data` loses annotations and acquisition metadata, which can make MBLL silently use the wrong DPF

**Location**: `fnirs_flow/adapters/mne_nirs_adapter.py:49-56` (called at `:387/:398/:409/:420/:453/:736`)

**Trigger**: using `wavelet`/`spline`/`ica`/`pca` motion correction between OD and MBLL, or using short-channel regression before those steps, when the raw data carries `_fnirs_flow_acquisition` (produced by the acquisition/geometry pipeline).

**Impact**: `mne.io.RawArray(new_data, info, ...)` keeps only `info`; it copies neither `raw.annotations` nor `raw._fnirs_flow_acquisition` (I verified with MNE 1.12.1: annotations count 1→0, and the custom attribute disappears). If MBLL follows, `_execute_beer_lambert_law` cannot find the acquisition and takes the fallback path `to_haemoglobin(..., ppf=context.parameters.get("ppf", 6.0))`, so the explicit geometry/wavelength DPF is silently discarded and the Hb concentration amplitudes are wrong; short-channel regression usually comes after MBLL and does not trigger that fallback, but it likewise loses annotations and acquisition metadata. The repository's own `mne_nirs_preprocessing.filter_raw` already copies annotations and acquisition explicitly at `:187-190`, which shows this is an omission rather than by design.

**Minimal fix**: in `_copy_raw_with_data`, copy `raw.annotations.copy()` and migrate `_fnirs_flow_acquisition` with `deepcopy` (see lines 187-190 of `filter_raw`); add a metadata-preservation test for "ICA→MBLL".

**Key code (≤5 lines)**:
```python
info = raw.info.copy()
new_raw = mne.io.RawArray(new_data, info, first_samp=raw.first_samp, verbose=False)
```

---

## 5. Medium-High: unknown `method` in short-channel regression silently performs no correction

**Location**: `fnirs_flow/adapters/mne_nirs_preprocessing.py:622-630`

**Trigger**: `method` is not the string `"linear"`. Real paths include: Homer3 `hmrR_tCCA` is mapped to `short_channel_regression` with `default_params={"method": "tcca"}` on import (`homer3_import.py:115`); or `"ols"` is written per this function's docstring (`:606` claims support); or any typo.

**Impact**: the function only handles `if method == "linear"`; every other value goes straight to `cleaned_long[ch, :] = signal` and the data is returned unchanged; yet the caller `MneNirsAdapter.apply_short_channel_regression` still records `method` and registers an artifact/provenance, forming a false record that "short-channel regression was performed". I measured a change magnitude of 0.649 for `linear`, and 0.0 for both `tcca` and `ols`. This carries unremoved systemic physiological noise into the GLM.

**Minimal fix**: validate against a whitelist at the entry point (`linear`/`ols` can map to the same implementation; `tcca` should either be implemented or explicitly raise `NotImplementedError`); imports that map to an unsupported method should fail at compile time rather than pass silently at runtime.

**Key code (≤5 lines)**:
```python
if method == "linear":
    ...
cleaned_long[ch, :] = signal   # other methods are also written back unchanged
```

---

## 6. Medium: block averaging silently mixes or drops trials with out-of-bounds baseline/response windows

**Location**: `fnirs_flow/adapters/mne_nirs_analysis.py:72-89` (zscore branch `:83-86`)

**Trigger**: the first event is near the start of the recording and the default `baseline_window=(-5, 0)` makes `bl_start < 0`; the response window of a trailing event exceeds the recording; or `baseline_correction="zscore"` with a constant baseline (std=0).

**Impact**:

- Trials whose response window is out of bounds are silently skipped at line 72, with no rejected/overflow count;
- Trials whose response window is valid but whose baseline is out of bounds are still appended via `epochs.append(epoch)` and counted in `n_valid_trials`, only without baseline correction, so the same average mixes different baseline conventions;
- A zscore baseline with std 0 produces `inf/nan`; I measured a constant baseline giving `average=[nan, nan, ...]` with no exception raised.

**Minimal fix**: require the baseline window to fall entirely within the data, otherwise skip and add a rejected-reason count to the return value; or write baseline availability into the artifact; check `baseline_std > 0` before zscore; validate the window start/end order.

**Key code (≤5 lines)**:
```python
if bl_start >= 0 and bl_end <= data.shape[1]:
    ...
epochs.append(epoch)
n_valid_trials += 1
```

---

## 7. Medium: CBSI formula is wrong; the functional signal is placed on HbR/artifacts

**Location**: `fnirs_flow/adapters/mne_nirs_preprocessing.py:582-584`

**Trigger**: calling `MneNirsAdapter.apply_cbsi_correction` or calling `cbsi_motion_correction` directly (HbO/HbR paired input).

**Impact**: standard CBSI should exploit the negative correlation between HbO and HbR: `HbO'=(HbO-αHbR)/2`, `HbR'=-HbO'/α`. The current implementation instead takes the positive-correlation form for both terms. I verified with `hbo=f+a, hbr=-f/α+a` (α≈1.2): after correction, the correlation between HbO and the true functional component f is only 0.015 (should be close to 1), while HbR carries the functional signal instead; the result amounts to moving the functional response onto HbR/artifacts, so both the sign and the location of activation in the subsequent GLM will be wrong. The repository's own `scientific_handlers.py:332-334` also uses the `(hbo - alpha*hbr)/2` + `-out/alpha` form, which is inconsistent with this function.

**Minimal fix**: change to the standard form `corrected_hbo=(hbo-alpha*hbr)/2`, `corrected_hbr=-corrected_hbo/alpha`; also validate that the two input channel counts match and the channel ordering is paired consistently, and guard against α=0/NaN.

**Key code (≤5 lines)**:
```python
corrected_hbo[ch, :] = (hbo[ch, :] + alpha * hbr[ch, :]) / 2
corrected_hbr[ch, :] = (hbo[ch, :] - alpha * hbr[ch, :]) / 2
```

---

## 8. Medium-Low: `cbsi` is declared supported in the error message, but the actual branch fails immediately

**Location**: `fnirs_flow/adapters/mne_nirs_adapter.py:421-425`

**Trigger**: calling `apply_motion_correction(raw, method="cbsi")`; or importing Homer3/AnalyzIR's `hmrR_MotionCorrectCBSI` (imported as `operation="motion_correction"`, `method="cbsi"`).

**Impact**: `elif method == "cbsi"` immediately does `raise ValueError`, and the error message suggests using `apply_cbsi_correction()` instead, but the execution dispatcher has no path that calls the latter; at the same time the same error message's "Supported" list includes `cbsi` again. Thus CBSI is unavailable through `motion_correction`, and there is no entry point from that op into paired HbO/HbR correction either, so valid imported pipelines fail directly.

**Minimal fix**: in `apply_motion_correction`, split HbO/HbR for `cbsi` and call `apply_cbsi_correction`; or, at the registration layer, map the imported CBSI atom to a separate `cbsi` op (scientific handler), and remove the self-contradictory declaration from the supported list.

**Key code (≤5 lines)**:
```python
elif method == "cbsi":
    raise ValueError("CBSI requires separate HbO/HbR signals. Use apply_cbsi_correction() instead.")
...
f"Unknown motion correction method: {method}. Supported: tddr, wavelet, spline, ica, pca, cbsi"
```

---

## 9. Low: `_compute_raw_hash` only hashes the first and last 100 samples each; collisions are possible

**Location**: `fnirs_flow/adapters/mne_nirs_adapter.py:61-73`

**Trigger**: data length > 200 samples, and the middle section changes (e.g. channel interpolation, event-window correction, local artifact handling), while the first and last 100 samples stay the same.

**Impact**: the artifact's `sha256` field is identical, so different data cannot be distinguished. I constructed two 2×1000 arrays and changed only sample 500 to 999; both gave `2b330ff6fd0ad983`. In addition, the field keeps only 16 hex characters (64 bit), not a full SHA-256; any integrity/deduplication/reproduction check based on that field is broken.

**Minimal fix**: compute SHA-256 over the full `raw.get_data()` bytes (plus ch_names/times/shape) and store the full 64-character hex; if a short id is really needed, add a separate `content_hash_short` field and document the sampling strategy.

**Key code (≤5 lines)**:
```python
sample = np.concatenate([data[:, :100], data[:, -100:]]) if data.shape[1] > 200 else data
data_bytes = sample.tobytes()
```

---

## 10. Low: multi-recording SNIRF has no entry point in the Cedalion adapter

**Location**: `fnirs_flow/adapters/cedalion_adapter.py:186-188`; `fnirs_flow/adapters/cedalion_steps.py:51-56`

**Trigger**: the SNIRF file contains multiple recordings (Cedalion `read_snirf` returns a list; the lower level already explicitly supports `recording_index`).

**Impact**: `CedalionAdapter.read_run(filepath)` passes only the filepath, and `read_snirf` raises "SNIRF file contains N recordings; set recording_index explicitly" when `len(recordings) != 1`; but the adapter method has no `recording_index` parameter, and the execution layer `_execute_read_run` also passes only the filepath, so the user has no way to set it. A valid file is completely unreadable through the Cedalion backend, and the error message points to an unreachable parameter.

**Minimal fix**: add `recording_index: int | None = None` to `CedalionAdapter.read_run` and pass it through to `read_snirf`; also pass this parameter in `_execute_read_run`'s parameter dictionary. If it is not supported for now, change it to an explicit "multiple recordings are not supported, please split the file" rather than telling the user to set a parameter that does not exist.

**Key code (≤5 lines)**:
```python
recording = read_snirf(str(filepath))
...
if len(recordings) != 1:
    raise ValueError(... "set recording_index explicitly")
```

---

## Verification Record (Key Probes)

1. AR(1): the adapter's beta/t with `noise_model="ar1"` is exactly the same as OLS; the correct AR(1) gives beta 1.7089, t 5.259, rho=0.783.
2. SNR: fs=10/50/100 Hz give about 29.0/472.9/808.2 dB respectively; 10 minutes at fs=50 Hz gives `-inf`; reproducible in both the project `.venv` (SciPy 1.15.3) and `.venv-atoms` (SciPy 1.17.1).
3. QC sampling rate: for a signal at fs=50 Hz with CV=0.014, `detect_bad_channels` gives `bad_mask=[False]`, while `compute_snr` at the real fs gives `[-inf]`.
4. Metadata: after `mne.io.RawArray`, annotations go from 1 to 0 and the `_fnirs_flow_acquisition` attribute disappears; the TDDR path preserves them, showing the loss comes from `_copy_raw_with_data`.
5. Short channel: `linear` change magnitude 0.649, `tcca`/`ols` both 0.0; the caller still records the method and registers an artifact.
6. block averaging: constant baseline + zscore yields a `nan` average; trials earlier than the baseline window are still counted.
7. CBSI: after correcting the anti-correlated synthetic signal, HbO correlates 0.015 with the true functional component (target≈1).
8. Hash: two Raws differing in only one middle sample give the same `2b330ff6fd0ad983`.

## Safety and Boundaries

- Dynamic imports: `cedalion_capabilities._detect_supported_operations` and `operations.py` are both fixed module whitelists; no user-controllable `import_module` path was found.
- File paths: the adapter accepts SNIRF/scan file paths given by the caller, which is the tool's designed input; artifact file names directly concatenate the subject/session/task/run labels, and illegal characters cause a `FileNotFoundError`, but I could not construct a path that actually escapes `outdir` (missing directory), so it is not in the top 10. Whitelist validation of BIDS entities is still recommended.
- Cedalion is not installed; item 10 and the behavior of the Cedalion wrappers are static conclusions; pytest was not run; only a single read-only `git status` was executed, with no git changes or history operations.
