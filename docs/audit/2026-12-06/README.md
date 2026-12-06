# fnirs-flow Python Main Package Audit Report

- Date: 2026-12-06
- Scope: `fnirs_flow/` (271 Python files, 57,985 lines) and its tests, packaging, and API contracts
- Branch: `audit/python-package` (based on `feat/per-record-windows-channel-identity`), fast-forward merged to `main` on 2026-12-06 (`27da2be`)
- Conclusion: 47 entries were fixed in two rounds (13 first-round and 34 second-round), including five security/data-loss findings. A post-audit cleanup added six follow-up fixes and restored the English-only release gates (see §7). Static checks and the full test suite pass. Remaining review items are tracked in §3, and most require product decisions or larger refactoring.

## 1. Method and Verification Baseline

The audit ran in three parallel tracks:

1. **Machine baseline**: ruff, mypy, vulture, bandit, and the full pytest suite, first establishing "what is actually broken right now".
2. **Line-by-line manual audit**: split into 14 audit units by subsystem and read the source completely, requiring every finding to provide `file:line`, trigger, impact, minimal fix, and reproduction evidence.
3. **Review and fix**: for each high-severity finding, return to the source to verify it, reproduce it with a minimal script, then write a regression test and commit; items not reviewed are marked "pending review" and are not mixed with confirmed items.

The verification environment uses the existing development environment on the external drive (Python 3.12.14, MNE 1.12.1, mne-nirs 0.7.3, NumPy 1.26.4, FastAPI 0.148.0); no reinstallation is required:

```bash
HOME=$PWD/.tmp/home MPLCONFIGDIR=$PWD/.tmp/mpl \
  <DEV_VENV>/bin/python -m pytest -q
```

Final results:

| Check | Result |
|---|---|
| pytest (full suite, no deselect) | **1784 passed, 6 skipped** |
| `ruff check fnirs_flow` | **0 errors** after the 2026-12-06 cleanup |
| `mypy fnirs_flow` | **0 errors, 271 files** |
| vulture (80% confidence) | Only false positives such as the `__exit__` parameter remain |
| bandit | No high/medium-risk code issues; subprocess calls all use fixed arguments |

Discovery test cases now use a local BIDS-NIRS-Tapping sample:
`BIDS-NIRS-Tapping-master` under `FNIRS_SAMPLE_DATA_ROOT`. They are skipped when
the variable is unset or the sample is missing, so the suite no longer depends on
MNE dataset downloads or a developer-specific absolute path (`22af59b`). The
current full test run has no deselect when the sample is available.

## 2. Fixed Defects

All fixes have regression tests. One existing assertion was corrected for a
documented semantic bug; see §4 for the exception and its rationale.

| # | Severity | Location | Problem | Fix commit |
|---|---|---|---|---|
| 1 | **P0 Security** | `dependencies/environment_manager.py`, `api/routers/dependencies.py` | `DELETE /api/dependency-environments/{id}` concatenates the caller-supplied profile/revision directly into a path; `..%2F..%2F<dir>` can `rmtree` any directory outside the cache root | `60a7afd` |
| 2 | **P0 Security** | `history/zip_json_store.py` | object/commit IDs are concatenated directly into paths, so `../state` can read and write outside the history directory; state writes are non-atomic | `a064aaa` |
| 3 | **P0 Security** | `execution/processed_hb_outputs.py` | When `record_id`/`model_id` in an imported package manifest contain `../`, derived artifacts are written outside derivatives, and the returned relative path still appears valid | `a35f511` |
| 4 | **P0 Security** | `infrastructure/project_bundle.py`, `infrastructure/transaction.py`, `api/routers/dependencies.py` | `POST /api/dependencies/resolve?project_id=../../outside` creates a transaction before the existence check, so staging/lock/workspace paths escape the project repository | `e3d0560` |
| 5 | **P1 Functionality** | `execution/scientific_handlers.py` | PCA/ICA return component scores rather than back-projected signals (the shape changes when `n_components<channels`); the eta² formula is unrelated to groups and yields NaN for constant input; BF₁₀ is always `n^-0.5`; RLS/Kalman use `np.empty_like` and do not validate reference length; bootstrap resets `default_rng(0)` every time, resulting in zero-width CIs; `power_analysis` reuses this fake CI | `3c2e60b` |
| 6 | **P1 Statistics** | `execution/result_outputs.py` | When between-subject variance is 0, `ttest_1samp` produces `p=0.0` and a zero-width CI, and the zero-variance group is written into the group summary as the "most significant" result | `3c2e60b` |
| 7 | **P1 Security/Deployment** | `api/middleware.py`, `api/routers/progress.py` | After `FNIRS_API_KEY` is set, all static WebUI resources return 401 (browsers cannot attach custom headers); non-ASCII API key headers trigger a `TypeError` 500; SSE uses a list index as the cursor and permanently stops pushing after buffer truncation | `3d4473a` |
| 8 | **P1 Packaging** | `exporters/package_verifier.py` | Required files are checked only in the manifest, not among zip members: when the manifest declares `plan.json` but the archive lacks it, `valid=True` | `fab34bb` |
| 9 | **P1 Numerical** | `adapters/mne_nirs_preprocessing.py` | SNR uses `(b, a)` + `filtfilt`; at fs≥25 Hz the computation becomes numerically unstable, SNR reaches hundreds of dB or `-inf`, and bad-channel detection fails | `dc40e76` |
| 10 | **P1 Dependencies** | `dependencies/resolver.py` | `==1.9.*` fails to parse with `int("*")` and fails closed, so all dependencies in the Cedalion profile are always `INCOMPATIBLE_VERSION` | `7ce7d37` |
| 11 | **P0 Data Loss** | `application/project_use_cases.py` | After restart, the project loads only the 7-field header; `save_draft`/`update_state`/`confirm_draft`/`discard_draft` write the header back to `project.json`, and the Flow/snapshots/state are permanently lost | `e1d7631` |
| 12 | **P1 Functionality** | `registry/node_templates.py` | `ALL_NODE_TEMPLATES` reconstruction collects only module-level objects, so the 10 v1.3.0 templates in `PROCESSED_HB_V130_TEMPLATES` are dropped entirely: they are invisible in the UI and any reference to them fails | `0971cf0` |
| 13 | Quality | `acquisition/signals.py`, `cli.py`, etc. | 2 ruff issues and 5 mypy issues; the development-only CLI command statically imports a nonexistent module, causing mypy errors | `176881f`, `30a157d` |

### Key Reproduction Points

- All three path traversal items were reproduced with real API/storage calls: the target directory was created/deleted outside the workspace, and the endpoint returned 200.
- scientific handlers were reproduced with NumPy snippets: with 6×60 data and `n_components=2`, the old implementation returned `(2,60)`; BF₁₀ for `[-1,1,-1,1]` and `[5,5.5,6,6.5]` was 0.5 and 0.5 respectively (the old implementation was independent of the data).
- SSE: after pushing 5 events with buffer limit=3, the old cursor was `last_idx=len=3`, and pushing a 6th event still returned empty.
- Package verification: for a zip that contains only `manifest.json` and whose manifest declares `plan.json`, the old `verify_package` returned `valid=True`.

## 3. Unfixed List (Original First-Round List)

The following items were located during the first round and are annotated by
review status. Items fixed in the second round are listed in §5, which
supersedes the first-round status here. Detailed reproductions and code
references are in `raw/<subsystem>.md`.

Status labels in this section: **fixed** means the change is in the tree;
**verified** means the defect was confirmed but was still open at the first-round
cutoff (check §5 for a later fix); **pending review** means the finding was not
independently reproduced.

### Infrastructure / Persistence (`raw/infra.md`, `raw/history.md`)

- **P0 Data loss (fixed)**: `save()` now uses a `.workspace_state.json` marker to determine whether the workspace is complete; when the marker is missing, it first restores members from the existing bundle and then writes back the new metadata (`dc6f358`).
- **P0 Data loss (verified)**: `_recover_staging` in `ProjectStore.__init__` unconditionally deletes `.staging/*`, and a second process starting deletes the staging of an active transaction (when the API and CLI run concurrently).
- **P1 Concurrency (verified)**: There is a TOCTOU between the cross-process lock's stale check and unlink, and release unlinks unconditionally, potentially deleting a successor holder's lock.
- **P1 Robustness (verified)**: Malformed manifests such as `project.json` being `[]`, `files` being a list, or `revision="x"` crash the `ProjectStore` constructor with `AttributeError/TypeError`.
- **P1 (verified, partially fixed)**: The `flow_atoms` support and `main/HEAD` fallback in history migration have been fixed (`5ddce4d`); object/commit hashes are now verified on both put and get (`d79cd3b`, `14543a1`); `state.json` now uses CAS (`a507b20`); legacy and canonical semantic hashes are uniformly normalized before computation (`e94caa6`).
- **P1 (pending review)**: The bundle 1.0 schema migration silently drops files allowed by 1.0 on the first save.
- **P2 (verified)**: URI bindings/data roots writes are non-atomic, and `_load` silently clears them when corrupted.

### API (`raw/api-core.md`, `raw/api-routers.md`)

- **P0 Fixed**: dependency environment deletion traversal (see above).
- **P1 (verified)**: `lifespan` startup triggers staging cleanup, which deletes active transactions when concurrent with the CLI (same as infra).
- **P1 (verified)**: When a job cancel falls in the `tx.commit()` window, output has already been committed but the status is marked `cancelled`; `ExecutionJobManager` never shuts down, and its threads are non-daemon.
- **P1 (fixed)**: `import_package` now completes extraction/linking/quarantine/metadata in a hidden staging directory, atomically replaces (or merges into) the target directory only after success, and cleans up staging on failure (`4a5c9b1`); together with the earlier JSON pre-validation, the half-imported directory problem is eliminated.
- **P1 (fixed)**: AI provider calls have been moved into a thread pool, unknown projects are rejected with 404 before the provider call, and the timeout is limited to 1–120s (`f59aff3`); externally generated results are written via `save_ai_draft` under optimistic revision validation, and conflicts return 409 while preserving the draft (`aab6303`).
- **P2 (verified)**: Several regular error paths return 500 (history not initialized/deleting the current branch, non-scalar admission values, incorrect status codes for discover path errors, forking a nonexistent project).
- **P2 (fixed)**: The `static` catch-all returns JSON 404 for unknown `/api/*` (`66ef56a`); the SVG sanitizer handles slash-prefixed event handlers, unclosed tags, and dangerous URLs (`dc10879`).
- **P2 (pending review)**: When there is no API key, `client=None` (e.g. `--uds`) is treated as local, and without Host validation, there is a DNS rebinding risk.

### Execution Engine (`raw/exec-core.md`, `raw/exec-handlers.md`)

- **P1 (verified)**: `--no-continue-on-failure` does not stop subsequent runs; process pool cancellation does not terminate running workers; `project` scope atoms (e.g. `package_export`) are silently skipped.
- **P1 (verified)**: The `group_executor` whitelist rejects registered group atoms such as `combat_harmonization`; group design/GLM failures are swallowed, and the CLI still returns 0.
- **P1 (verified)**: When a window/channel-mapping auxiliary branch in `processed_hb_pipeline` fails, `continue` excludes the entire record from the main GLM, contrary to its comment "do not alter model eligibility".
- **P1 (verified)**: Manifest path resolution allows absolute paths and `..`, and the basename fallback silently binds a missing file to another file.
- **P1 (verified)**: `artifact_writer` checks only top-level `float` NaN, nested NaN writes invalid JSON, and a failed run leaves partial artifacts.
- **P2 (verified)**: Legacy/empty DAGs trigger `RecursionError`; a group parameter `TypeError` can abort the entire execution; reusing outdir registers the previous attempt's group artifacts as artifacts of the current round.
- **P2 (verified)**: `alff_falff` is actually `detrend`; `block_average`/`artifact_detection` are placeholder implementations but marked completed.

### Adapters (`raw/adapters-io.md`, `raw/adapters-mne.md`)

- **P1 (verified)**: The MNE adapter's `noise_model="ar1"` is only recorded and does not take effect, always using OLS (on AR(1) data, t is inflated from 5.26 to 12.26).
- **P1 (verified)**: Homer3 export parameter names are not mapped (`h_freq` is not read by Homer3); the `.cfg` positional parameter block is lost entirely; the AnalyzIR numeric regex truncates scientific notation (`1e-3`→1.0).
- **P1 (verified)**: `processed_hb_mne_bridge` uses a `count×n` broadcast matrix to compute nearest time points, with a peak of about 2.3 GB for 20 min@10 Hz.
- **P1 (verified)**: The CBSI formula has a sign error, placing the functional signal in HbR; `detect_bad_channels` hardcodes fs=10 internally.
- **P2 (verified)**: Localization projection outputs with the same name overwrite each other; non-finite vendor HbT values bypass QC; the R script is not escaped; the Haemoglobin hash uses only the first and last 100 samples.
- **P2 (pending review)**: `recording_index` for multi-recording SNIRF cannot be passed to the Cedalion adapter.

### Export / Registry / Dependencies

- **P1 (verified)**: A manifest's self-reported `size_policy` can raise the 10 MiB default limit to 8 GiB; the `plan.json` and `./plan.json` aliases can bypass duplicate detection.
- **P1 (verified)**: Import quarantine is derived only from `plan.json`, and custom atoms in `execution_dag.json`/`flow.json` are not quarantined.
- **P1 (verified)**: `package_exporter` does not validate `MAX_PACKAGE_FILES`/compression ratio, and directly truncates the old package with `ZipFile(path,"w")`, leaving a half package on failure.
- **P1 (verified)**: `scenarios.py` uses `required_node_types` as `atom_type`, generating 7 false positives for a valid draft; only 2 of 6 scenarios can be generated.
- **P2 (verified)**: `combat_diagnostics` only echoes covariates/site without validating them; missing site is counted as an `unknown` site and passes readiness; the `evidence_config` default preset ID is inconsistent with the JSON key, causing a silent fallback; the method atom `combat_harmonization` template's `atom_type` is mistakenly written as `short_channel_regression`.
- **P1 (verified)**: A local `.py` atom syntax error or non-mapping `metadata` makes `refresh_method_atom_templates` throw, causing API lifespan startup failure.
- **P1 (verified)**: Scenario validation compares template IDs against `atom_type`, producing 7 high-severity false positives for a valid task draft; the ML leakage check `atom_type == "ml_model"` never triggers.
- **P2 (verified)**: A single bad local atom discards all local atoms and retains the old cache; when a local atom has the same operation as a built-in, it is merged and the ID disappears; when `method_atoms.csv` is missing from a package, an empty library is silently returned.
- **P2 (fixed)**: The `inclusion_audit` missing count (`fd40af3`) and the repeated parse/hash of the evidence event log (`6ebc530`) have both been addressed.

## 4. Test and Engineering Changes

New regression tests (33 files, all passing):

| File | Coverage |
|---|---|
| `tests/test_dependency_environment_paths.py` | profile/revision traversal, API 400 |
| `tests/test_history_store_paths.py` | object/commit ID traversal, atomic write |
| `tests/test_processed_hb_output_paths.py` | record/model ID traversal |
| `tests/test_project_id_validation.py` | project_id validation, resolve 422/404 |
| `tests/test_api_key_middleware.py` | static resources need no key, API requires key, non-ASCII key |
| `tests/test_progress_cursor.py` | SSE cursor after buffer truncation |
| `tests/test_scientific_correctness.py` | PCA/ICA, eta², BF, RLS, bootstrap, zero variance |
| `tests/test_package_verifier_members.py` | declared in manifest but missing from archive |
| `tests/test_mne_preprocessing_snr.py` | SNR numerical stability at high sampling rates |
| `tests/test_dependency_version_specifiers.py` | `==1.9.*` and other wildcards |
| `tests/test_project_lazy_persistence.py` | draft/state do not lose Flow after restart |
| `tests/test_node_template_registry.py` | v1.3.0 templates not lost, unique IDs |
| `tests/test_project_persistence_hardening.py` | staging live-lock protection, restore rollback, branch persistence |
| `tests/test_execution_continue_on_failure.py` | no-continue stops scheduling, run_id validation, group recursion |
| `tests/test_processed_hb_artifact_resolution.py` | manifest path constraints and basename fallback scope |
| `tests/test_artifact_writer_finite.py` | nested NaN, NumPy scalars, atomic writes |
| `tests/test_mne_provenance_and_cbsi.py` | full hash, acquisition preservation, CBSI sign |
| `tests/test_local_atom_discovery.py` | bad local atom quarantine, successful subset retained |
| `tests/test_history_api_errors.py` | history 409/404 mapping |
| `tests/test_mne_glm_noise_model.py` | AR(1) takes effect, unknown noise model errors |
| `tests/test_job_cancellation.py` | shutdown cancellation, cancellation after commit does not change status |
| `tests/test_package_import_quarantine.py` | full-index quarantine, bad JSON pre-validation |
| `tests/test_inclusion_and_hash_regressions.py` | exact missing count, tampered object reuse rejected |
| `tests/test_cross_process_lock_identity.py` | holder identity verified before release |
| `tests/test_workspace_state_marker.py` | save restores outputs/draft after workspace is cleared |
| `tests/test_diff_and_spa_regressions.py` | top-level diff, unknown API route 404 |
| `tests/test_ai_provider_timeout.py` | provider timeout lower and upper bounds |
| `tests/test_flow_revision_guard.py` | AI draft application rejected on concurrent modification |
| `tests/test_history_state_cas.py` | concurrent state save CAS |
| `tests/test_history_dirty_state.py` | dirty and commit decisions consistent |
| `tests/test_evidence_store_cache.py` | event log caching and invalidation |
| `tests/test_evidence_lineage_pagination.py` | lineage limit/offset |
| `tests/test_svg_sanitizer_hardening.py` | slash-prefixed event handlers/unclosed tags/dangerous URLs |

Except for one verified semantic correction, no existing test assertions were modified: `tests/test_processed_hb_windows.py` previously asserted that records with invalid window sets did not enter the GLM (`successful_record_pairs == 1`), which contradicts the design that "window branches must not change model eligibility"; it now asserts that both records produce GLM estimates and only valid-window records produce window features (see §5 #20). `.venv-atoms` is the existing environment on the external drive; no new dependencies were installed on the internal disk.

## 5. Second-Round Fixes (continued same day)

High-priority items not changed in the first round were addressed. The second
round added 34 findings (entries 13–46) across the fix commits below:

| # | Location | Problem | commit |
|---|---|---|---|
| 13 | `infrastructure/transaction.py`, `application/project_use_cases.py` | At startup, `recover_staging_directories` unconditionally deletes `.staging/*`, deleting active transactions of other processes; `_persist` uses a fixed temporary filename, causing concurrency conflicts; after `restore_bundle_revision` fails to commit, memory has already been switched to the old version; design branch creation/deletion is not persisted to the bundle | `1dade0b` |
| 14 | `execution/engine.py`, `orchestrator_impl.py`, `group_executor.py` | `continue_on_failure=False` still executes subsequent runs; manifest subject/session can compose a `../` run directory; a group parameter parsing exception escapes and aborts the entire execution; the legacy DAG host hook recurses infinitely | `cebb4ef` |
| 15 | `execution/processed_hb_pipeline.py`, `artifact_writer.py` | A missing frozen input falls back to the basename in the compiled directory, silently binding the wrong file; the artifact writer checks only top-level float NaN, nested NaN writes invalid JSON, and a failure leaves a partial set of files | `100a54c` |
| 16 | `exporters/package_exporter.py` | Export directly truncates the target package, leaving a half package on failure; file count and compression ratio are not validated | `d9d58b2` |
| 17 | `adapters/mne_nirs_*.py` | Raw reconstruction loses annotations/acquisition, so subsequent MBLL falls back to the default DPF; the signal hash uses only the first and last 100 samples; the CBSI sign error places the functional component in HbR | `8fd6f88` |
| 18 | `registry/local_atoms.py`, `atom_templates.py` | A local `.py` syntax error/non-mapping metadata crashes API startup; a single bad file causes all local atoms to be discarded while the old cache is retained | `6ef94b9` |
| 19 | `api/routers/history.py` | Uninitialized history/deleting the current branch returns 500 instead of 409 | `c00b7e4` |
| 20 | `execution/processed_hb_pipeline.py` | When window/channel-mapping/artifact mask fails, `continue` excludes the record entirely from the main GLM, contradicting the comment "do not alter model eligibility" | `9eecb9c` |
| 21 | `adapters/mne_nirs_analysis.py` | `noise_model="ar1"` (the default) is only written to results, fitting always uses OLS, and t values on AR(1) data are inflated by about 2.3× | `1700707` |
| 22 | `history/migration.py` | Migration rolls `main/HEAD` back to the legacy snapshot chain (after initialize, current flow necessarily equals HEAD); v0.4 `flow_atoms` snapshots are skipped as empty flows; mixed time zones sorted as strings reverse the parent chain | `5ddce4d` |
| 23 | `execution/group_executor.py`, `orchestrator_impl.py` | When group design/GLM is blocked, only `*_validation.json` is written and the function returns; the attempt still succeeds and the CLI exit code is 0 | `124d86f` |
| 24 | `api/jobs.py`, `api/app.py` | Cancellation falling in the `tx.commit()` window results in committed output marked `cancelled`; shutdown does not cancel queued tasks, and the process waits for long tasks on exit | `124d86f` |
| 25 | `exporters/package_importer.py` | Quarantine only looks at `plan.json`; custom atoms unique to `flow.json`/`execution_dag.json`/`method_atom_manifest.json` are not quarantined | `c042985` |
| 26 | `exporters/package_importer.py` | JSON is parsed after extraction, so bad `plan/flow/dag` leaves a half-imported directory | `c042985` |
| 27 | `exporters/inclusion_audit.py` | The missing-field subject count is truncated with `int((1-completeness)*n)`, so 1/10 missing is reported as 0/10 | `fd40af3` |
| 28 | `history/zip_json_store.py` | `put_object` reuses a file as soon as it exists, so a tampered object can be retained long-term; `HistoryHashMismatch` is never used | `d79cd3b` |
| 29 | `history/zip_json_store.py` | `get_object`/`get_commit` do not recompute hashes when reading, so directly modifying a file lets the caller receive forged content | `14543a1` |
| 30 | `infrastructure/concurrency.py` | `release()` unconditionally unlinks the lock file, so an old holder that has lost ownership deletes a successor's lock | `da3f2a6` |
| 31 | `infrastructure/concurrency.py` | There is a TOCTOU between the stale check and unlink; a heartbeat that happens to land in this interval deletes a live lock | `77adc00` |
| 32 | `infrastructure/project_bundle.py` | `save()` packages the current workspace state: after the workspace is cleared, it writes a stub with only `project.json` as the new bundle, and `outputs/` is silently lost | `dc6f358` |
| 33 | `application/project_use_cases.py` | After restart, `get_draft()` does not materialize, so a pending draft appears to disappear | `dc6f358` |
| 34 | `history/diff.py` | diff compares only atoms/edges; when top-level `settings` change, the hash differs but changes remains empty | `66ef56a` |
| 35 | `api/static.py` | The SPA catch-all returns 200 HTML for unknown `/api/*`, so JSON clients mistake it for success | `66ef56a` |
| 36 | `exporters/package_importer.py` | Import writes directly into the target directory, and failure at any of extraction/linking/quarantine/metadata leaves a half-imported read-only project | `4a5c9b1` |
| 37 | `api/routers/ai.py`, `ai/openai_compatible.py` | Synchronous `urlopen` blocks the event loop in an async handler; an unknown project also costs one provider request first; `timeout_seconds` has no upper bound | `f59aff3` |
| 38 | `api/svg_sanitizer.py` | The attribute regex requires leading whitespace, so `<a/onmouseover=…>`, `<image/onerror=…>`, and an unclosed `<script>` can bypass it | `dc10879` |
| 39 | `application/project_use_cases.py`, `api/routers/ai.py` | The AI draft directly overwrites the current Flow, and concurrent edits during the provider call are silently discarded | `aab6303` |
| 40 | `history/models.py`, `history/*_store.py` | `state.json` has no CAS, so after concurrent commits, later writes overwrite earlier writes | `a507b20` |
| 41 | `history/service.py` | `check_dirty` compares only the semantic hash (ignoring metadata), which is inconsistent with `commit()`: metadata-only changes appear clean but can be committed | `e96d127` |
| 42 | `history/canonical.py` | Legacy `nodes` and canonical `flow_atoms` represent the same design but produce different semantic hashes | `e94caa6` |
| 43 | `evidence/store.py` | Every evidence API read reparses events.jsonl and recomputes SHA-256 for each event | `6ebc530` |
| 44 | `flow/atoms.py` | The JSON schema declares `capability_manifest.checksum`, but the pydantic model drops it on round-trip | `4861a2a` |
| 45 | `api/routers/evidence_automation.py` | `/lineage` returns all events at once, with no pagination | `543c741` |
| 46 | `tests/conftest.py`, etc. | Discovery test cases depend on MNE dataset downloads or a private directory within the repository, so default pytest runs hang | `22af59b` |

Final verification: pytest **1784 passed / 6 skipped** (no deselect), and both ruff and mypy are clean.

## 6. Limitations and Follow-up Recommendations

- Cedalion, PyTorch, and trimesh are not installed; conclusions for the related adapters are based mainly on static review (marked "suspected" in the report).
- No full fuzz testing or performance benchmarking was performed; separate optimization is recommended for the O(N²) time alignment in `processed_hb` and full reads of evidence.
- Open items still marked verified or pending review in §3 need triage before
  the corresponding workflows are treated as production-ready. The highest-value
  gaps are Host/Origin validation for keyless loopback and UDS deployments
  (DNS rebinding), group-scope dispatch for registered atoms such as
  `combat_harmonization`, placeholder scientific handlers (`alff_falff`,
  `block_average`, `artifact_detection`), Homer3 parameter mapping, and scenario
  vocabulary / ML leakage validation.
- Lower-priority hardening items in §3 include the manifest-declared package
  size policy, bundle 1.0 migration, non-atomic URI metadata writes, and
  multi-recording SNIRF support in the Cedalion adapter.
- The original audit records are retained in `raw/`, including unreviewed leads and reproduction script notes; before citing them, use the review status in this report as the authority.

## 7. Post-Audit Cleanup (2026-12-06)

After the two audit rounds, a repository-wide style and documentation pass fixed
six additional confirmed defects and restored the release gates:

1. **Imported read-only mutation bypass**: `ProjectStore` now rejects Flow,
   draft, design-history, and bundle-restore mutations for read-only imported
   projects. The import bootstrap uses an explicit `allow_read_only=True`
   exception, and the API maps the error to a 409 `PROJECT_READ_ONLY` envelope.
2. **Cross-process lock release**: an unreadable or partially written lock no
   longer gets unlinked by a former holder that cannot prove ownership. Stale
   takeover remains responsible for reclaiming abandoned locks.
3. **Missing contrast matrix**: the processed-Hb runner uses `None` instead of
   `Path('.')` as the "no table" sentinel, so default contrasts are generated
   rather than every record being excluded by `IsADirectoryError`.
4. **Preset model lists**: absent `models` keys no longer raise `KeyError`, and
   subsets of the three supported estimands now report the correct per-record
   success count and manifest keys.
5. **Frozen input integrity**: the processed-Hb runner recomputes and verifies
   the frozen event and contrast SHA-256 values before analysis.
6. **Information boundary**: a positive `relative_step` is rejected for every
   feature kind, not only `signal`/`qc`/`vas`, closing a future-window leakage
   path for default-kind features.

The same pass replaced the remaining Chinese literals in tests and the
processed-Hb channel contract, removed the developer-specific sample-data path
from test defaults, and standardized all Python files with the Ruff formatter.
The public-release dry run now passes both the English-only and generic-naming
gates.

Post-cleanup validation: pytest **1,784 passed / 6 skipped**, Ruff lint and
format checks clean, mypy clean across 271 package files, 37 WebUI unit tests
passing, and the production WebUI build succeeding.
