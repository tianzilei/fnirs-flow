# fnirs-flow execution core read-only audit

- Repository: `<REPO_ROOT>` (v1.3.0, Python 3.10.22)
- Scope (all read line by line): `engine.py`, `orchestrator.py`, `orchestrator_impl.py`, `service.py`, `run_executor.py`, `run_worker.py`, `dag_scheduler.py`, `batch.py`, `batch_adapter.py`, `concurrency.py`, `group_executor.py`, `plan_loader.py`, `errors.py`, `__init__.py`
- Method: static review plus reproduction with minimal snippets in `.venv` (`HOME=$PWD/.tmp/home`). pytest was not run, no network was used, and the repository was not modified; experiment directories were created only under `.tmp/audit/` and cleaned up afterwards.
- Conclusion: 10 findings (4 high / 5 medium / 1 medium-low).

---

## 1. [High] `continue_on_failure=False` only stops the atoms of the current run, not subsequent runs

**Location**: `fnirs_flow/execution/orchestrator_impl.py:170-229` (process pool submits everything at once at 186-189; serial loop at 212-229)

**Trigger**: CLI `fnirs-flow run ... --no-continue-on-failure` (the help text explicitly says “stop on first failure”, `fnirs_flow/cli.py:1171-1175`) or the API passing `continue_on_failure=False`; the first run in a batch fails.

**Impact**: The flag is only passed to `RunExecutor._execute_dag`, where it stops the remaining atoms within that run after a failure; the outer run loop has no `break`, and the process pool has already submitted every run before cancellation. Subsequent runs keep consuming compute and writing outputs, contrary to the user's “stop on first failure” contract. Reproduction: the atoms of both runs fail, yet under `continue_on_failure=False` the result is still `[('sub-01','failed'), ('sub-02','failed')]`, showing that the second run really did execute.

**Minimal fix**: In the serial loop, `break` when `run_result.status == "failed"` and `not request.continue_on_failure`; for the process pool, switch to incremental submission, or after the first failure cancel the futures that have not started and stop submitting further ones, while making clear that “already started runs cannot be interrupted”.

**Key code**:
```python
for run_ctx in runs:                                   # L214
    self._check_cancelled()
    run_result = self.run_executor.execute(            # L217
        ..., continue_on_failure=request.continue_on_failure)  # L222
    run_results.append(run_result)                     # L224  -> no break
```

---

## 2. [High] group-scope atoms accepted at compile time are judged unsupported outright by GroupExecutor at execution time

**Location**: `fnirs_flow/execution/group_executor.py:411-412`; registration and scope are in `fnirs_flow/execution/operations.py:348-381`, `:448-454`; compile-time acceptance is in `fnirs_flow/compiler/compiler.py:32-45`, `:265-266`

**Trigger**: The compiled DAG contains group-scope atoms such as `combat_harmonization`, `linear_mixed_effects_glm`, `site_covariate_glm`, `group_summary`, and `participant_metadata_join` (these operations all have handlers, and `validate_execution(..., scope="group", require_handler=True)` returns no errors, so they pass compilation).

**Impact**: The if/elif whitelist of `GroupExecutor._execute_group_scope_atoms` does not include the operations above, so they fall into the `else` branch and raise `ValueError("Unsupported group operation: ...")`, which is caught by itself and recorded as failed. Any plan using these legitimate MethodAtoms therefore necessarily produces a group failure (`failed_runs` +1 overall), and multi-site/group-level analysis cannot run. Reproduction: `execute_atoms` processing a single `combat_harmonization` group atom returns `failed / Unsupported group operation: combat_harmonization`.

**Minimal fix**: Call the registered group handlers through `OperationDispatcher` in GroupExecutor (or implement a real group aggregation entry point for these group atoms); before that is implemented, remove group operations without an executor from the compile whitelist and raise a compilation error.

**Key code**:
```python
else:
    raise ValueError(f"Unsupported group operation: {operation}")  # L411-412
```

---

## 3. [High] group design matrix/GLM failures are written to blocked files and then swallowed, while execution still reports success

**Location**: `fnirs_flow/execution/group_executor.py:601-618` (design) and `:650-673` (GLM); the success determination is in `fnirs_flow/execution/orchestrator_impl.py:306-308`, `:324-336`

**Trigger**: The group-level metadata causes `build_group_design_matrix` / `fit_group_glm` to raise `ValueError` (e.g. rank-deficient independent variables, too few groups, illegal `design_type`), and `participant_table` is non-empty.

**Impact**: `_write_group_design_outputs` only writes `group_design_validation.json`/`group_glm_validation.json` and then `return`s, raising no exception; the handlers of the `group_design_matrix`/`group_level_glm`/`group_contrast` atoms are `deferred_to_group_summary`, so their status is recorded as `completed`; `failed_runs` therefore remains 0, and the CLI exit code is 0 / the API job is treated as complete. The user only sees blocked in a JSON that is not registered in the manifest, while the actual group-level statistics were never computed. Reproduction: `_write_group_design_outputs(..., {"design_type":"bogus"})` writes `{"status":"blocked",...}` with no exception whatsoever.

**Minimal fix**: Back-fill the blocked status as `failed` on the corresponding group atom (with error_code), or raise directly so that `_execute_impl` records it; also register the validation JSON as an artifact.

**Key code**:
```python
except ValueError as exc:                                      # L613
    (group_dir / "group_design_validation.json").write_text(   # L614
        json.dumps({"status": "blocked", "error": str(exc)}), ...)
    return                                                     # L618 (success path continues)
```

---

## 4. [High] Process-pool cancellation does not terminate running workers; after cancellation the scientific computation keeps executing and writing to disk

**Location**: `fnirs_flow/execution/orchestrator_impl.py:197-201`; `fnirs_flow/execution/run_worker.py:37`

**Trigger**: `FNIRS_PARALLEL_BACKEND=process`, and during run execution the API/CLI's `cancel_check()` becomes true (the WebUI cancel button goes through `api/jobs.py`).

**Impact**: `future.cancel()` only cancels queued tasks; `pool.shutdown(wait=False, cancel_futures=True)` returns immediately and **does not terminate already running child processes**, and `execute_run_worker` creates the service with `cancel_check=None`, so the worker itself never sees the cancellation. The main flow then raises `ExecutionCancelledError`, and the API's `ProjectTransaction` rolls back / deletes staging; meanwhile the old worker is still running and keeps calling mkdir and writing files under the deleted staging path, potentially leaving staging behind, and on retry it writes concurrently with the new attempt into the same outdir (run-level outputs have no attempt-directory isolation). Reproduced with the standard library: `shutdown(wait=False, cancel_futures=True)` returns in 0.0s, and 1.8s later the worker still writes a marker file.

**Minimal fix**: Pass a `multiprocessing.Event` (or a shared cancel flag) into `RunWorkerRequest` and have the worker's `cancel_check` read it; after cancellation, terminate/kill the worker processes (or at least wait for in-flight workers to exit completely and confirm they no longer write to disk) before returning, and do not release the project lock/staging while workers are still alive.

**Key code**:
```python
except ExecutionCancelledError:                     # L197
    for future in futures:
        future.cancel()
    pool.shutdown(wait=False, cancel_futures=True)  # L200 returns immediately
    raise
```

---

## 5. [Medium] project-scope atoms are silently skipped: `package_export` and others never execute and never report an error

**Location**: `fnirs_flow/execution/orchestrator_impl.py:608-623` (keeps only run atoms), `:710-712`; `fnirs_flow/execution/group_executor.py:45-52` (accepts only group atoms)

**Trigger**: Any legitimate plan that contains project-scope atoms. All three skeleton chains given in the official `ai_flow_generation_guide.md:148/176/204` end with `package_export`; the `package_export` template has `default_execution_scope="project"` and already has a registered `DelegatedOperationHandler` (hint: “must be executed by its project-scope executor”), so it passes compilation.

**Impact**: The layers in `_execute_dag` keep only run atoms; `GroupExecutor` filters only group atoms; and no project-scope executor exists in the codebase. The `package_export` atom gets neither an atom_result nor a failure record, the run result may still be completed, and the user believes the package was exported. Reproduction: a DAG containing only a `package_export` project atom plus one skipped run yields `failed_runs=0`, `run_results` containing only `sub-01`, **no package files at all**, and no execution record for that atom.

**Minimal fix**: Execute project-scope atoms after run/group (at minimum implement the delegated handlers for `package_export`/`project_report`), or explicitly reject project-scope atoms at compile time / at the execution entry point with “unsupported execution scope”; silently skipping must be forbidden.

**Key code**:
```python
layers = [[atom_id for atom_id in layer if atom_id in run_atom_id_set] ...]  # L616
...
if execution_scope != "run":
    continue                                        # L711-712 (project atoms never enter the loop)
```

---

## 6. [Medium] BIDS entities from an untrusted data_manifest are concatenated directly into run_id, causing path-traversal writes outside outdir

**Location**: `fnirs_flow/execution/engine.py:80-99`; `fnirs_flow/execution/plan_loader.py:64-78`; `fnirs_flow/execution/orchestrator_impl.py:573-574`; `fnirs_flow/execution/artifact_writer.py:62-66`

**Trigger**: Executing an externally imported compiled plan (`data_manifest.json` is plain JSON; `resolve_runs` reads it with `json.loads` and performs no pydantic/regex validation) whose `subject`/`session`/`task`/`run` contain `/` and `..`, e.g. `"subject": "x/../../../ESC"`; and at the same time providing an existing `path` so the run is not skipped.

**Impact**: `run_id = "sub-x/../../../ESC"`, and `run_outdir = outdir / run_id` creates a directory outside `outdir`; the `stem = f"{run_id}_{kind}_results"` later used by `write_run_result_tables`, the atom output directories for acquisition, and so on likewise carry that run_id. Reproduction (real `ExecutionService.execute`, only the backend replaced to avoid MNE): execution creates the directory `.tmp/audit/ESC` outside `.tmp/audit/out`, and `run_results[0].status == "completed"`. An untrusted plan package thereby gains arbitrary directory creation / restricted filename write capability.

**Minimal fix**: Validate against the BIDS label whitelist before building run_id (forbid `/`, `\`, `..`, and empty segments), and assert run_outdir in `_execute_dag` with `resolve()` + `is_relative_to(outdir)`; have `resolve_runs` use `SubjectSessionRun.model_validate` and verify that `relative_path`/`path` are inside data_root.

**Key code**:
```python
parts.append(f"sub-{sr['subject']}")                 # engine.py:88
run_id = "_".join(parts)                             # engine.py:97
run_outdir = outdir / run_ctx.run_id                 # orchestrator_impl.py:573
run_outdir.mkdir(parents=True, exist_ok=True)        # L574
```

---

## 7. [Medium] When outdir is reused, group-derived files from the previous attempt are registered as artifacts of the current attempt

**Location**: `fnirs_flow/execution/orchestrator_impl.py:356`, `:373-383`; `fnirs_flow/execution/artifact_writer.py:87-121`; the early-return/blocked paths are in `fnirs_flow/execution/group_executor.py:490-492`, `:613-618`

**Trigger**: The same outdir already contains the previous attempt's `derivatives/group/group_summary.csv` (or `group_glm_results.csv`, `contrast_results.csv`, etc.); this attempt has no ROI results (e.g. all runs skipped) or the group design is blocked (finding 3), causing `_generate_group_summary` to return early and the old files to remain unoverwritten.

**Impact**: `collect_group_result_artifacts` collects only by fixed filename via `exists()`, clearing no directory and distinguishing no attempt; thus this attempt's `ExecutionResult.artifacts` and `logs/artifact_manifest.json` register the previous attempt's statistical results as products of this attempt (with the old checksums and old values), and package export/audit copies the wrong results. Reproduction: skip the runs and pre-place `group_summary.csv` in the group directory; after execution `result.artifacts == ['derivatives/group/group_summary.csv']` and `artifact_manifest.json` contains 1 entry, even though no group computation took place in this attempt.

**Minimal fix**: Clean up/isolate `derivatives/group` at the start of an attempt, or record the set of paths actually written in this attempt and collect from that; when blocked, explicitly delete or mark the old group results as unavailable.

**Key code**:
```python
group_artifacts = self._collect_group_result_artifacts(outdir)  # L356
...
for artifact in group_artifacts:                               # L373
    artifact_store.register(ArtifactRecord(...))               # L374-383
```

---

## 8. [Medium] A non-canonical (legacy `nodes`/empty) DAG triggers infinite recursion in GroupExecutor

**Location**: `fnirs_flow/execution/group_executor.py:920-926`; `fnirs_flow/execution/orchestrator_impl.py:412-414`; legacy support is in `fnirs_flow/execution/dag_payload.py:16-22`

**Trigger**: `execution_dag.json` has no `atoms`/`flow_atoms` key (e.g. the still-supported legacy `{"nodes": [...]}`, or `{}` / a third-party placeholder DAG), and the host is the real `ExecutionService`.

**Impact**: The fallback branch of `GroupExecutor.execute_atoms` calls `self.host._execute_group_scope_atoms`, and `ExecutionService._execute_group_scope_atoms` in turn calls `self.group_executor.execute_atoms`, forming infinite recursion. `_execute_impl` hits `RecursionError` directly at `group_atom_results = ...` (orchestrator_impl.py:168), before any run, producing no summary/failure record. End-to-end reproduction: real `ExecutionService.execute` + legacy `nodes` DAG → `RecursionError: maximum recursion depth exceeded`; `{"execution_layers": []}` reproduces it as well.

**Minimal fix**: Remove the self-referential compatibility wrapper on the real host, or detect `self.host is service` in `execute_atoms` and call `_execute_group_scope_atoms` directly; legacy input should first pass through `normalize_execution_dag_payload`, and the presence of atoms should be determined from the normalized payload.

**Key code**:
```python
if "atoms" not in dag and "flow_atoms" not in dag and hasattr(self.host, "_execute_group_scope_atoms"):
    return self.host._execute_group_scope_atoms(dag, outdir)  # L924-925
# ExecutionService._execute_group_scope_atoms -> self.group_executor.execute_atoms  # L414
```

---

## 9. [Medium] Exception containment in GroupExecutor is too narrow; a single bad group atom can abort the entire execution

**Location**: `fnirs_flow/execution/group_executor.py:83-93` (parameter conversion outside the try), `:414-417` (catches only `OSError/ValueError/TypeError`); the call site is in `fnirs_flow/execution/orchestrator_impl.py:168`

**Trigger**: The `parameters` of a group atom in an untrusted/corrupted plan is not a mapping (e.g. a list), or an optional dependency used by the group is missing (`ImportError`), or the handler raises `KeyError`/`AttributeError`, etc.

**Impact**: `params = dict(atom.get("parameters", {}))` is outside the try, so a list parameter raises `TypeError` directly; `ImportError/KeyError` are not in the catch list either. The exception escapes from `execute_atoms` up to `_execute_impl` and aborts the entire attempt before the run loop: no run results, no `execution_summary.json`/failure manifest (these are written only after the runs), leaving only partial group outputs. Reproduction: a single group atom with parameters `[1,2]` → `TypeError` escapes.

**Minimal fix**: Move parameter parsing inside the try; catch `Exception` the same way `RunExecutor` does (except `ExecutionCancelledError`) and record it as a failed atom, so that a group failure does not terminate run execution.

**Key code**:
```python
params = dict(atom.get("parameters", {}))          # L86 (outside the try)
...
except (OSError, ValueError, TypeError) as exc:    # L414
```

---

## 10. [Medium-low] `FNIRS_MEMORY_BUDGET_MB` silently stops working when psutil is not installed (psutil is not a declared dependency)

**Location**: `fnirs_flow/execution/concurrency.py:45-51`, `:102-110`; the `memory_budget_mb` setting in `fnirs_flow/settings.py`

**Trigger**: A default installation (`pyproject.toml` dependencies are only pydantic/jsonschema and do not declare psutil; this machine's `.venv` does not have it installed either), with `FNIRS_MEMORY_BUDGET_MB` set and the process backend in use.

**Impact**: `_available_memory_mb()` catches `ImportError` and returns `None`, so the memory branch of `resolve_concurrency` is skipped entirely; `run_workers` is not reduced, and both `fallback_reason` and `warning` are empty, yet the returned `EffectiveConcurrency.memory_budget_mb` still shows the budget value, so callers/logs mistakenly believe it took effect. Reproduction: `Settings(memory_budget_mb=256, run_workers=8, parallel_backend="process")` with 8 runs → `run_workers=8`, `available_memory_mb=None`, `fallback_reason=''`, no warning. The multi-run process pool may therefore OOM.

**Minimal fix**: Declare psutil as an optional dependency and emit an explicit `fallback_reason`/warning when it is missing (or fall back conservatively to a CPU-based cap); do not silently claim that the budget is in effect.

**Key code**:
```python
def _available_memory_mb():
    try:
        import psutil
        return int(psutil.virtual_memory().available / 1024**2)
    except ImportError:
        return None                                  # L45-51
if settings.memory_budget_mb is not None and available_memory is not None:  # L102
```

---

## Appendix: main reproduction records (all wrote only to `.tmp/audit/`; the experiment directories have been cleaned up)

1. **continue_on_failure**: real `ExecutionService.execute`, 2 runs, one unregistered atom per run, `continue_on_failure=False` → `[('sub-01','failed'), ('sub-02','failed')]`; the second run was still executed.
2. **group atoms rejected**: `create_default_registry().validate_execution("combat_harmonization", scope="group", require_handler=True) == []`, but `GroupExecutor.execute_atoms` returns `failed / Unsupported group operation`.
3. **blocked swallowed**: `_write_group_design_outputs(..., {"design_type":"bogus"})` writes `group_design_validation.json` and returns normally, with no exception.
4. **cancellation leak**: `ProcessPoolExecutor(max_workers=1)` submits a 1.5s task; `shutdown(wait=False, cancel_futures=True)` returns in 0.0s; 1.8s later the worker still writes the marker, proving the running task was not terminated.
5. **path traversal**: manifest `subject="x/../../../ESC"`; the real `execute` creates `.tmp/audit/ESC` outside outdir, and the run status is completed.
6. **stale artifact**: no ROI and runs skipped, but outdir is pre-seeded with the previous attempt's `derivatives/group/group_summary.csv`; after execution that file is listed in this attempt's `result.artifacts` and `logs/artifact_manifest.json`.
7. **recursion**: a legacy `{"nodes":[...]}` DAG triggers `RecursionError` end to end.
8. **group exception escape**: group atom `parameters=[1,2]` → `TypeError` escapes from `execute_atoms`.
9. **memory budget**: without psutil, 8 runs under a 256MB budget still keep `run_workers=8`, with no warning/fallback reason.

## Not found / verified normal (to avoid false positives)

- Cyclic dependencies: `DAGScheduler.normalize_layers` always raises `ValueError` on a cycle, and at runtime `_execute_dag` converts it into a run failure; no silent pass was found.
- Process-pool result aggregation order: `futures` and `runs` correspond by index, and no misalignment was found in the `strict=True` zip.
- Cancellation exception in `RunExecutor`: explicitly re-raised, not translated into a failed run; the logic is correct (the problem is on the process-pool worker side, see finding 4).
- Empty data manifest / no matching runs: `resolve_runs` explicitly raises `ValueError`; it is not a silent success.
