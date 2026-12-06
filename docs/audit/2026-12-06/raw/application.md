# fnirs-flow v1.3.0 Application Use-Case Layer Read-Only Audit

Scope (all read line by line): `fnirs_flow/application/project_use_cases.py` (1815 lines), `models.py`, `project_service.py`, `errors.py`, `execution_use_cases.py`, `flow_use_cases.py`, `data_use_cases.py`, `package_use_cases.py`, `history_use_cases.py`, `ports/*.py`.

Method: static audit +, to verify the key conclusions, minimal snippets were run under `.tmp/audit` with `<DEV_VENV>/bin/python` (`HOME=$PWD/.tmp/home`); pytest was not run, no network access was used, and no repository files were changed; the store directories used for reproduction were cleaned up.

10 items total, sorted by severity.

---

## 1. [P0] A project that is not materialized has its `project.json` overwritten by `_persist()` with the lazy header, so Flow/snapshots/state permanently disappear from the bundle

**Location**: `project_use_cases.py:302-320` (writes at 307-313, 320), trigger points `:600-606`, `:608-618`.

**Trigger**: After a process restart, `ProjectStore.__init__` takes the `_load_all(lazy=True)` path, so `_projects[pid]` holds only the 7 header fields (no flow/snapshots/state) and `_materialized_projects` is empty. If `save_draft()` is then executed (the API `POST /api/projects/{id}/ai/draft-flow` only calls `store.get()` and does not materialize) or `update_state()` (API `POST /relink-data`) → `_persist` writes `self._projects[pid]` as-is into workspace/project.json and then calls `bundles.save`.

**Impact**: The bundle's `project.json` is replaced by the header (+ the new draft/state), and Flow, snapshots, and recommendation_decisions are all lost; at the end of `_persist` the pid is also added to `_materialized_projects`, so for the rest of this process `get_flow` returns `{}`, `get_flow_state` returns `({}, "legacy")`, and compilation/execution operate on an empty Flow.

**Reproduction**: After `create → update_flow({"flow_id":"f1"}) → new ProjectStore(base) → save_draft(pid, {"flow_id":"draft"})`, reading the bundle shows that the `project.json` keys no longer include `flow` and that `get_flow_state` returns `({}, 'legacy')`.

**Minimal fix**: At the start of `_persist`, `if not self.ensure_project_loaded(project_id): raise ...`; and make `save_draft`/`update_state`/`confirm_draft`/`save_recommendation_decision` ensure first, forbidding the lazy header from being written to disk.

**Key code**
```python
311 temporary.write_text(json.dumps(self._projects[project_id], indent=2), encoding="utf-8")
312 temporary.replace(meta_file)
313 manifest = self._bundles.save(project_id, reason=reason)
320 self._materialized_projects.add(project_id)
```

---

## 2. [P1] Imported-project read-only/isolation markers fail open: missing or corrupt JSON in `get_import_metadata` always returns `{}`, and it is called before materialize

**Location**: `project_use_cases.py:151-164`, `:219-237`; for the call order see `fnirs_flow/api/routers/projects.py:155,188` (`assert_project_editable` first, and only `save_flow_versioned` / compile materialize afterwards).

**Trigger**: Only the `.fnirsflow` bundle is copied to a new machine (without `.workspaces`), `.workspaces` is cleaned, or `outputs/import_metadata.json` is truncated/corrupted; `PUT /flow` and `POST /compile` first call `assert_project_editable`, which cannot read metadata → `read_only=False` and the request is allowed through. Only afterwards does `ProjectTransaction.__enter__` call `ensure_project_loaded` (the bundle actually says `read_only=true`), but there is no re-check.

**Impact**: An imported read-only project can be edited/compiled, bypassing the integrity boundary of "must fork"; `_assert_compiled_plan_current` returns directly for read-only (`:229-231`), and the quarantine list is also treated as empty when metadata is corrupted. Measured: the bundle's `outputs/import_metadata.json` is `{"read_only": true, ...}`, and after clearing `.workspaces`, `assert_project_editable` does not raise.

**Minimal fix**: Call `ensure_project_loaded` before reading; fail closed when missing/unreadable (raise `ProjectBundleError` or treat as read-only); and push the validation down into `update_flow`/`confirm_draft`/`restore_bundle_revision`, so it does not rely solely on the routing layer.

**Key code**
```python
153 if not metadata_path.exists():
154     return {}
155 try:
156     result: dict[str, Any] = json.loads(metadata_path.read_text(encoding="utf-8"))
157     return result
158 except (json.JSONDecodeError, OSError):
159     return {}
```

---

## 3. [P1] `restore_bundle_revision` replaces the in-memory metadata before the transaction commits; a failed commit has no rollback, and a later write to disk commits the old Flow as a new version

**Location**: `project_use_cases.py:716-732`.

**Trigger**: `tx.commit()` raises (bundle exceeds 10 MiB, disk full/permissions, `save_from_staging` fails, etc.).

**Impact**: The in-memory `_projects[pid]` has already been replaced with the old metadata of the restored revision (old flow, new flow_version), while the canonical bundle is still at the current version. Any subsequent `_persist` (the next validate/update_state/design commit, etc.) then writes the old Flow to disk as a new revision, silently rolling back the current Flow; during that window `get_flow` and `get_flow_state` return mutually contradictory data. Measured (with `save_from_staging` monkeypatched to raise): after the exception the in-memory flow is `{}` at revision 1, while the bundle flow is still `F2`.

**Minimal fix**: Save `previous = self._projects[project_id]` before entering the transaction and restore it in `except` (compare `save_flow_versioned:589-597`); or commit first and replace the in-memory state only after success.

**Key code**
```python
727 if meta_path.exists():
728     self._projects[project_id] = json.loads(meta_path.read_text(encoding="utf-8"))
729     self._projects[project_id]["flow_version"] = uuid.uuid4().hex
730 tx.commit()
```

---

## 4. [P1] Design history branch creation/deletion is not persisted, so it is lost on restart or workspace rebuild; it also bypasses the project transaction and the write lock

**Location**: `project_use_cases.py:868-877` (compare `commit_design:861-866`, which has `_persist`).

**Trigger**: After `POST /history/branches` or `DELETE .../branches/{name}` succeeds, no other write that would `_persist` occurs; afterwards a restart happens, or `extract_verified` in `ensure_project_loaded` replaces the workspace with the bundle, or the workspace swap of a concurrent `ProjectTransaction` happens before the branch write.

**Impact**: The branch ref exists only in `<workspace>/.history`; the API has already returned success, but it disappears after a restart/rebuild. Measured: after `initialize → create_design_branch("feature-x")`, deleting `.workspaces` and creating a new store, `list_design_branches` returns only `["main"]`.

**Minimal fix**: Wrap branch operations in a `ProjectTransaction` (with `expected_head_commit_id`), or at least call `_persist(project_id, reason="design_branch_created/deleted")` after success while holding the lock.

**Key code**
```python
870 svc = self._history_service(project_id)
871 branch = svc.create_branch(name, from_commit_id)
872 return branch.model_dump()
```

---

## 5. [P1] Write paths are not uniformly locked: `_persist` uses a fixed temp file and `bundles.save` does read-modify-write, so concurrent requests get 500 and lose revisions/updates

**Location**: `project_use_cases.py:302-320` (310-313 fixed `.project.json.tmp`); public methods that call `_persist` without holding `self._lock`: `:850`, `:865`, `:893`, `:943`.

**Trigger**: Two concurrent requests (e.g. `POST /history/commits` executing the synchronous store method directly in the event loop, together with `PUT /validate`, `/relink-data` in the thread pool) enter `_persist` at the same time; or operation across workers (the comment at `:569-570` and `CrossProcessLock` already assume multiple workers/processes).

**Impact**: Two threads write the same `.project.json.tmp` simultaneously; after one `replace` the other `replace` raises `FileNotFoundError` (500). Both `bundles.save` calls "read the current revision, then write revision+1", so they overwrite each other under concurrency, and design commits/validation state silently disappear from the bundle. Measured with 8 threads × 15 `_persist` calls: 7 `FileNotFoundError`s, and the bundle revision only reached 17 (for 120 writes total). In addition, while a transaction is active `_persist` returns directly at `:304-306`, so another request can get a 200 while its write remains only in memory and is lost when the transaction rolls back.

**Minimal fix**: `with self._lock` inside `_persist`; make the temp file name unique with `mkstemp`; re-read the revision inside the cross-process write lock when writing the bundle; switch the design history methods to `ProjectTransaction`.

**Key code**
```python
310 temporary = proj_dir / ".project.json.tmp"
311 temporary.write_text(json.dumps(self._projects[project_id], indent=2), encoding="utf-8")
312 temporary.replace(meta_file)
313 manifest = self._bundles.save(project_id, reason=reason)
```

---

## 6. [P2] `get_output_dir` exposes the transaction's staging to all requests; export/status/dry-run read and even write uncommitted state

**Location**: `project_use_cases.py:750-754`; export uses `:1714`, `:1800-1803`; status `:1646`.

**Trigger**: An execution task holds a `ProjectTransaction` that can run for minutes (`api/jobs.py` wraps the runner in a transaction) while another request concurrently calls `GET /status`, `POST /export-package`, or `POST /dry-run`.

**Impact**: `get_output_dir` looks up `_active_transactions` by `project_id` only, so any thread can obtain the staging; readers treat the uncommitted plan/manifest as committed (status briefly shows compiled); export writes the zip into `staging/outputs/export` and returns the path, and if the execution transaction is cancelled/fails and rolls back, the `package_path` already returned with a 200 is deleted (dangling); if the transaction commits, the export artifacts are unexpectedly folded into the bundle.

**Minimal fix**: `get_output_dir` should return only the committed workspace; callers inside a transaction should explicitly use `tx.output_dir` (or a thread-local/ContextVar tx); read-only use cases must not read staging.

**Key code**
```python
750 def get_output_dir(self, project_id: str) -> Path:
751     tx = self._active_transactions.get(project_id)
752     if tx is not None:
753         return tx.output_dir
754     return self._bundles.workspace_path(project_id) / "outputs"
```

---

## 7. [P2] Read-only use cases query workspace outputs without materializing, so artifacts present in the bundle return None → false 409/404

**Location**: `project_use_cases.py:1029-1037` (compile), `:1199-1206` (discover), `:1710-1717` (export).

**Trigger**: After a restart, `.workspaces` does not exist/is cleaned (e.g. only the `.fnirsflow` bundle was copied to a new environment) and the client directly calls `GET /compile`, `GET /discover-data`, or `POST /export-package` without first calling `GET /flow` to trigger loading.

**Impact**: Although the artifacts are plainly in the bundle (`outputs/compiled/plan.json`, etc.), the endpoints return 409 `PLAN_NOT_COMPILED` / `DATA_NOT_DISCOVERED`, contradicting `/status` (whose internal `get_flow` has already materialized and reports `compiled=true`). Measured: with a new store that has not loaded, `load_project_compile_result → None` and `export_project_package → None`; after `ensure_project_loaded` the same function returns `flow_id='f1'`.

**Minimal fix**: Start these functions with `store.ensure_project_loaded(project_id)` (or enumerate from the bundle manifest instead of relying on the workspace).

**Key code**
```python
1036 if not plan_path.exists() or not dag_path.exists():
1037     return None
```

---

## 8. [P2] `_recover_staging` deletes all directories under `.staging` at startup, including transactions still running in other processes

**Location**: `project_use_cases.py:293-300`; for the implementation see `infrastructure/transaction.py:recover_staging_directories`.

**Trigger**: When multiple instances, or the CLI and the service, coexist, one of the processes starts `ProjectStore` while another process is in the middle of a compile/import/restore transaction.

**Impact**: The staging of the live transaction is deleted; that transaction's `tx.commit()` reports "No staging directory to commit" (500) and all the work of that compile/import/restore is lost; if the deletion happens between the read and the write of the commit, the failure point depends on timing.

**Minimal fix**: Put pid/owner information in the staging directory name; on recovery, skip directories held by the cross-process lock or with a very recent mtime, and clean up only when it is confirmed that no lock is held.

**Key code**
```python
297 staging_root = self._base_dir / ".staging"
298 count = recover_staging_directories(staging_root)
```

---

## 9. [P2, race condition] `create_snapshot` computes revision/snapshot_id outside the lock, producing duplicate IDs / wrong revisions under concurrency

**Location**: `project_use_cases.py:762-777`.

**Trigger**: Two execution tasks for the same project run concurrently (`job_workers=2`), or execution runs concurrently with a manual `POST /snapshots`; the two threads read the same revision and snapshots length before taking the lock.

**Impact**: The two snapshots get the same `snapshot_id` (e.g. `snap-3-1`); export selects by snapshot_id and hits the wrong snapshot; the revision recorded in a snapshot may already be stale; the exception rollback branch (`:781-783`) may pop a snapshot that another thread just appended.

**Minimal fix**: Read the revision, generate the ID (uuid/monotonic counter), and append inside `with self._lock`; deep-copy `flow` first.

**Key code**
```python
762 revision = int(self._projects[project_id].get("revision", 0))
763 snapshot_id = f"snap-{revision}-{len(self._projects[project_id]['snapshots']) + 1}"
776 with self._lock:
777     self._projects[project_id]["snapshots"].append(snapshot.model_dump())
```

---

## 10. [P3] Port contracts drift from the implementation

**Location**: `ports/project_repository.py:10` vs `project_use_cases.py:509-511`; `ports/history_repository.py:9` vs `project_use_cases.py:734`; `project_service.py:22` (`store: Any`); `ports/bundle_repository.py:10` and `ports/execution_gateway.py:9` have no implementation in the repository (only the Memory implementations in `tests/test_application_ports.py`).

**Trigger/impact**: An adapter written against the protocol that uses `get()` as a dict (`repo.get(pid)["name"]`) will raise `TypeError`; `HistoryRepository.list_history` does not match the implementation method `get_version_history`, so it cannot be substituted/test-doubled; `ProjectApplicationService` uses `Any`, letting this inconsistency escape type checking; `application/__init__.py` still exports these ports, giving a false expectation of substitutability.

**Minimal fix**: Align the protocol return types/method names with the real store (or add a mapping adapter); annotate `ProjectApplicationService.store` as `ProjectRepository`; delete the ports that have no implementation or add an adapter layer.

**Key code**
```python
10 def get(self, project_id: str) -> dict[str, Any] | None: ...   # ports/project_repository.py
509 def get(self, project_id: str) -> ProjectRead | None:        # project_use_cases.py
```

---

### Notes
- Items 1, 2, 3, 4, 5, and 7 each have an executable reproduction; items 6, 8, 9, and 10 are code-level inferences (item 9 is a narrow race window, and is marked as such).
- No purely stylistic issues reported; no repository files modified.
