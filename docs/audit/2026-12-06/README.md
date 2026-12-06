# fnirs-flow Python Main Package Audit Report

- Date: 2026-12-06
- Scope: `fnirs_flow/` (271 Python files, 57,985 lines) and its tests, packaging, and API contracts
- Branch: `audit/python-package` (based on `feat/per-record-windows-channel-identity`), fast-forward merged to `main` on 2026-12-06 (`27da2be`)
- Conclusion: 47 entries were fixed in the first two rounds (13 first-round and 34 second-round), including five security/data-loss findings. A post-audit cleanup added six follow-up fixes, and a final resolution pass closed every remaining §3 item. Static checks and the full test suite pass; see §3 for the resolution table and §6 for explicit scientific boundaries.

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
| pytest (full suite, no deselect) | **1938 passed, 8 skipped** |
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

## 3. Residual Findings and Resolution Status

Every finding from the original first-round list is now resolved or converted
into explicit, tested fail-closed behavior. Detailed reproductions remain in
`raw/<subsystem>.md` and are historical records.

| Area | Original finding | Resolution |
|---|---|---|
| Infrastructure | Staging cleanup deleted another process's active transaction | Lock-aware recovery skips fresh live locks; stale staging is reclaimed only after the lock ages out (`recover_staging_directories`, regression tests). |
| Infrastructure | Cross-process lock TOCTOU and unconditional release | Stale takeover is atomic; release only unlinks a lock whose holder ID still matches and treats an unreadable lock as not owned. |
| Infrastructure | Malformed `project.json`/manifest fields crashed `ProjectStore` | Bundle headers now validate manifest/project object types, string fields, and non-negative integer revisions; corrupt projects are listed with `integrity_status="failed"` instead of crashing startup. |
| Infrastructure | History migration, content hashes, and state CAS were incomplete | Fixed in the second round and retained: legacy/canonical hash normalization, read/write hash checks, CAS state saves, and `main/HEAD` preservation. |
| Infrastructure | Bundle 1.0 saves silently dropped files allowed by 1.0 | Saves now fail closed with the list of files the 1.1 format cannot preserve, before writing a replacement bundle. No silent data loss. |
| Infrastructure | URI bindings and data roots were written non-atomically and cleared silently | Both stores use same-directory temporary files plus `os.replace`; corrupt or non-object files are logged and ignored instead of silently wiping state. |
| API | Lifespan startup deleted live staging | Covered by lock-aware staging recovery. |
| API | Job cancellation/commit race and job-manager shutdown | Late cancellation cannot relabel committed output; shutdown cancels queued jobs and waits for workers; failed job persistence no longer leaves an orphan queued job. |
| API | Ordinary history, discovery, admission, and fork states returned 500 | History now maps 404/409/422; discovery distinguishes missing folders, missing frozen inputs, and invalid paths; admission rejects non-boolean flags with 422; fork validates source/compiled plan and rolls back failed forks. |
| API | Keyless loopback/UDS deployment was vulnerable to DNS rebinding | Keyless middleware validates both peer address and `Host` header; `client=None` is treated as remote; DNS-rebinding host headers return 403. |
| Execution | `continue_on_failure=False`, process cancellation, and project-scope atoms | Process pool submits incrementally, stops new submissions after the first failure, shares a cancellation event with workers, and executes `package_export`/`project_report` once at project scope. Unsupported project operations fail instead of being skipped. |
| Execution | Group-scope atoms rejected by the whitelist; group failures swallowed | `combat_harmonization`, `linear_mixed_effects_glm`, and `site_covariate_glm` dispatch through registered handlers with explicit inputs; failed group atoms are surfaced; deferred group summary/GLM markers are explicit. |
| Execution | processed-Hb window-branch failure removed records from the main GLM | The window/metadata branch is isolated; a failed window branch records an exclusion but does not change first-level model eligibility. |
| Execution | Manifest paths allowed absolute/`..` paths and basename fallback bound the wrong file | Artifact resolution is constrained to the compiled/data roots; basename fallback is limited and tested. |
| Execution | Artifact writer wrote nested NaN and left partial artifacts | Nested values are validated as finite JSON; artifacts are written atomically and only registered after success. |
| Execution | Reusing an output directory registered previous group artifacts | Each attempt clears attempt-owned group outputs before execution; stale files are not registered. |
| Execution | Placeholder scientific handlers reported completed results | `alff_falff`, `block_average`, `artifact_detection`, MARA, mixed/two-way/repeated-measures ANOVA, cluster permutation, and Games-Howell were removed from the executable catalog and now raise `NotImplementedError` with actionable guidance. |
| Adapters | MNE `noise_model="ar1"` was recorded but OLS was fitted | AR(1)/Prais-Winsten fitting is applied and unknown noise models fail. |
| Adapters | Homer3 parameter names/positional `.cfg` arguments and AnalyzIR scientific notation were lost | Homer3 export maps canonical names and reports unmapped parameters; `.cfg` positional arguments are parsed; AnalyzIR parses full numeric tokens including exponents. |
| Adapters | processed-Hb MNE bridge allocated a `count x n` matrix | Replaced by `np.searchsorted` neighbour lookup with bounded memory and explicit monotonicity/tolerance checks; the deviation result matches the old implementation. |
| Adapters | CBSI sign error and `detect_bad_channels` hardcoded fs=10 | CBSI uses the standard anti-correlated projection; `detect_bad_channels` receives the real sampling rate. |
| Adapters | Localization output collisions, non-finite vendor HbT, unescaped R values, weak signal hash | Collisions are disambiguated or fail; non-finite HbT fails; R literals are escaped; provenance hashes cover the full signal. |
| Adapters | Multi-recording SNIRF could not pass `recording_index` | `CedalionAdapter.read_run`, `cedalion_steps.read_snirf`, and the built-in `read_run` handler accept and validate `recording_index`; unsupported adapters fail explicitly. |
| Export/Registry | Manifest-declared size policy could raise local limits | Imports and verification cap each field at local defaults unless the caller explicitly opts in with `allow_large_package=True`; trusted exporter self-checks keep declared limits. CLI and API expose the opt-in. |
| Export/Registry | Quarantine/export/verification path and atomicity gaps | All package indexes are quarantined; archives are written to a temporary file and atomically replaced; file count, compression ratio, duplicate paths, and member checks are enforced. |
| Registry | Scenario vocabulary/template-ID matching produced false positives; only 2/6 scenarios generated | Requirements match `atom_type`, `template_id`, `operation`, and explicit aliases; all six advertised scenarios generate and pass their own validation. |
| Registry | ComBat preflight echoed covariates/site and counted runs | Every run requires a non-empty site; counts are distinct subjects; declared covariates must be present; typed error codes/severities are emitted. |
| Registry | Evidence preset IDs fell back silently; `combat_harmonization` template had the wrong atom type | Preset/device IDs resolve consistently and unknown IDs fail; the template atom type is `multi_site_harmonization`. |
| Registry | Local atoms could crash startup, vanish on merge, or silently return an empty library | Bad local atoms are isolated, user/imported IDs are not merged away, stale IDs are purged, and a missing required `method_atoms.csv` fails closed. |
| Registry | ML leakage check never triggered | Detection covers real ML atom types/templates/operations and prohibits random/trial/window splits. |
| Reporting | Inclusion counts and evidence event-log reads were wrong/slow | Exact missing counts and cached, hash-checked event reads are retained. |

## 4. Test and Engineering Changes

New regression tests added in the first two rounds (33 files, all passing; the final pass added further suites noted in §8):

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

## 6. Remaining Boundaries and Validation Coverage

The remaining boundaries are explicit, tested, and no longer silent fallbacks:

- Optional backends were installed and exercised outside the locked main test
  environment: PyTorch 2.15.0 and trimesh 4.12.2 in `.venv-optional` (791 MB),
  and Cedalion 26.5.1 with MNE 1.9.0 / mne-nirs 0.7.3 / NumPy 2.2.6 in
  `.venv-cedalion` (1.2 GB). The real-Cedalion suite passes 14 tests, and the
  PyTorch/trimesh suites pass 45 tests with one optional skip. The main
  `.venv-atoms` environment remains unchanged so its dependency profile stays
  reproducible.
- `snirf2bids` is the one Cedalion extra that could not be fully validated:
  Cedalion's pinned GitHub `v0.8.8` fetch timed out, and PyPI `0.8.7` depends on
  `pysnirf2 0.7.3`, which uses `np.string_` removed in NumPy 2. Cedalion core,
  SNIRF reading, and the adapter suite work; the `snirf2bids` conversion module
  should be installed from `v0.8.8` or a NumPy 1.x environment when needed.
- A bounded fuzz suite now covers project URIs, project-relative paths, channel
  identities, SVG sanitization, and zip manifest parsing
  (`tests/test_fuzz_smoke.py`). It is a seeded smoke suite, not an exhaustive
  fuzzing campaign.
- A synthetic execution benchmark was run and recorded in
  `docs/validation/execution-benchmark-20261206.md`: serial, 2 runs × 8 channels
  × 64 samples, 20 permutations, compute time 0.561 s, status `completed`.
  Peak-memory reporting in that harness still needs platform-unit calibration;
  it is not used as a capacity-planning claim.
- Scientific boundaries that remain explicit:
  - `linear_mixed_effects_glm` now fits `statsmodels.MixedLM` with a required
    group label per observation; callers without groups receive an actionable
    error rather than a fixed-effects substitution.
  - `combat_harmonization` uses the full empirical-Bayes `neuroCombat` path when
    the `scientific` extra is installed. Minimal installs keep the deterministic
    location/scale fallback; the method parameter can request
    `method="deterministic"` explicitly.
  - Schema 1.0 bundles are migrated losslessly with
    `ProjectStore.migrate_legacy_bundle` or
    `python cli.py migrate-legacy-bundle PROJECT_ID --store-dir ...`. Files that
    the 1.1 portable namespace cannot represent, and text files containing
    machine-local paths, are preserved under `legacy/` with a migration report;
    they are never dropped automatically.
  - `nirsspm_projection` now reuses the same source-aware output disambiguation
    as localization: identical sources are idempotent, different sources get a
    content-derived stem, and a conflicting existing artifact fails closed.
- The original per-subsystem records in `raw/` are historical: they describe
  the defects as found, including items later fixed. Use §2, §3, and §5 as the
  current resolution status.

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

Final validation: pytest **1,938 passed / 8 skipped**, Ruff lint and format
checks clean, mypy clean across 271 package files, 37 WebUI unit tests passing,
and the production WebUI build succeeding.

## 8. Final Resolution Pass (2026-12-06)

The final pass closed the remaining §3 items and added regression coverage:

- Infrastructure: malformed bundle headers no longer crash startup; 1.0 saves
  fail closed instead of dropping files; URI bindings and data roots write
  atomically and report corrupt files.
- API: keyless deployments validate both peer and `Host` (DNS rebinding);
  history/discovery/admission/fork errors map to 404/409/422; failed job
  creation leaves no orphan job.
- Execution: incremental process-pool scheduling, shared cancellation,
  project-scope `package_export`/`project_report`, group-scope dispatch,
  attempt-owned group output reset, and fail-closed placeholders.
- Adapters: Homer3 canonical parameter mapping and positional `.cfg` parsing,
  AnalyzIR exponent parsing, bounded processed-Hb alignment, real sampling rate
  for bad-channel detection, output collision handling, R escaping, non-finite
  HbT rejection, and `recording_index` pass-through.
- Export/registry: trusted-size-policy opt-in for large packages, all six
  scenarios generating and validating, ComBat site/covariate checks, evidence
  preset fail-closed loading, local-atom isolation/identity preservation, and
  real ML leakage detection.

A further §6 pass added: grouped `statsmodels.MixedLM` for
`linear_mixed_effects_glm`; full empirical-Bayes `neuroCombat` when the
`scientific` extra is installed; lossless schema-1.0 bundle migration with a
`migrate-legacy-bundle` CLI; source-aware NIRS-SPM projection output
disambiguation; seeded fuzz checks for untrusted parsers; and a recorded
synthetic execution benchmark. Optional environments now validate Cedalion
26.5.1 (14 tests), PyTorch 2.15.0/trimesh 4.12.2 (45 tests), and the full
ComBat path (1 test).

Validation: pytest **1,938 passed / 8 skipped**, Ruff lint and format clean,
mypy clean, 37 WebUI unit tests passing, production build succeeding, and the
public-release dry run passing its English-only and generic-naming gates.
