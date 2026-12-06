# fnirs-flow v1.3.0 — API routers read-only audit report

Audit target: all 14 files under `fnirs_flow/api/routers/` (ai, dependencies, diagnostics, discovery,
evidence_automation, execution, history, packages, progress, projects, recommendations,
registry, results, __init__), with call chains cross-checked against `api/app.py`, `api/router_dependencies.py`,
`application/project_use_cases.py`, `exporters/package_importer.py`,
`dependencies/environment_manager.py`, and `evidence/*`.

Constraints honored: no non-`.tmp/` files in the repository were modified; no git operations were performed; no network access; pytest was not run.
Static reading plus minimal dynamic verification with `.venv/bin/python` (`HOME=$PWD/.tmp/home`):
`ProjectStore` temporary-directory experiment, `httpx2.ASGITransport` direct connection to `fnirs_flow.api.app`,
`ProgressBuffer` behavior simulation, `EnvironmentManager` deletion experiment.

Ordered by severity, at most 10 findings. Each finding provides: location, trigger, impact, minimal fix, key code (≤5 lines).

---

## 1. [Critical] `DELETE /api/dependency-environments/{id}` path traversal can delete arbitrary directories

**Location**: `fnirs_flow/api/routers/dependencies.py:134-141` (downstream
`fnirs_flow/dependencies/environment_manager.py:176-178`, `303-320`)

```python
@router.delete("/api/dependency-environments/{environment_id:path}")
parts = environment_id.split("/", 1)
if get_installation_orchestrator().remove_environment(parts[0], parts[1]):
```

**Trigger**: the client sends
`DELETE /api/dependency-environments/..%2F..%2F<any existing directory>`. `{environment_id:path}`
uses a `.*` regex and accepts decoded `/`; the handler only requires that one `/` exists, then treats `..` as
`profile_id` and `../<dir>` as `environment_revision`, passing them to
`EnvironmentManager.remove_environment`. The default deployment only listens on loopback, but any local process,
DNS-rebinding page, or remote client holding `FNIRS_API_KEY` satisfies this condition.

**Impact**: `get_environment_path` simply joins `cache_root / profile_id / revision` and then calls
`shutil.rmtree(path)`, so it can delete any existing directory outside the cache root (user data loss),
while returning 200 `{"status":"removed"}`. Dynamically verified:
- `httpx2` call to this route (`..%2F..%2Fvictim%2Fdata`) → 200, handler receives
  `('..', '../victim/data')`;
- `EnvironmentManager(cache_root=tmp).remove_environment("..", "../victim")` →
  the entire `victim` directory is deleted, and the log shows
  `Removed environment: .../backend-envs/../../victim`.

**Minimal fix**: whitelist-validate `profile_id`/`environment_revision` (e.g.
`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`, rejecting `.` and `..`); inside
`EnvironmentManager.get_environment_path`, after `resolve()` require
`is_relative_to(self._cache_root.resolve())`, otherwise return 422; `remove_environment` should only
run `rmtree` on paths that pass validation.

---

## 2. [High] SSE progress stream permanently stops pushing after ring-buffer truncation, and wrongly emits `stream_closed`

**Location**: `fnirs_flow/api/routers/progress.py:69-93` (buffer truncation at `34-48`)

```python
74  last_idx = len(initial_events)
80  events = buffer.events.get(project_id, [])
81  new_events = events[last_idx:]
82  last_idx = len(events)
92  yield f"data: {json.dumps({'type': 'stream_closed', 'reason': 'idle_timeout'})}\n\n"
```

**Trigger**: after a project has pushed more than `settings.progress_buffer_limit` (default 1000) progress events,
`ProgressBuffer.push` truncates the list with `events[-limit:]`; any connected or newly connected SSE client
then has cursor `last_idx` equal to the current length (= limit). On every subsequent push the list length remains limit,
so `events[last_idx:]` is forever empty. Progress events are spread across 15 `_emit_progress` call sites on every
run/atom, and the buffer accumulates per project and is not reset across attempts, so long projects easily reach 1000.

**Impact**: execution is still running, but `/progress` no longer sends any new events; after 600 idle ticks (about
300 s) it sends `stream_closed: idle_timeout` and disconnects, and the frontend shows the unfinished task as stalled/finished.
Reproduced with a buffer of capacity 3: at connection time `len=3`, then after 5 pushes `new_events` stays 0.

**Minimal fix**: do not use list length as a cursor. Use the already-injected `sequence` field (making it a global monotonic
count if necessary) to record the last sequence sent per attempt, and filter by `(attempt_id, sequence) > last_seen`;
or detect `len(events) == limit` at truncation time and switch to deduplicated delivery by event id. Remove/reduce the
automatic close at `idle_ticks >= 600`, or close only when there is explicitly no running task.

---

## 3. [Medium-High] `import-package` writes non-transactionally, leaving a half-imported/read-only project after failure

**Location**: `fnirs_flow/api/routers/packages.py:115-144`

```python
122 resolved_package_path = _resolve_package_path(package_path, project_id)
125 result = do_import(resolved_package_path, str(outdir), relink_data=..., ...)
127 imported_flow = load_flow_from_compiled_package(outdir / "compiled")
134 store.update_flow(project_id, imported_flow)
```

**Trigger**: the zip passes `_validate_zip_for_import` (which only validates paths/sizes/symlinks/manifest) but lacks
`compiled/flow.json` or `compiled/plan.json`, or the JSON inside is invalid. `do_import` first extracts files directly into
the **real** workspace's `outputs/` and writes `import_metadata.json` (`read_only: true`);
only afterwards does `load_flow_from_compiled_package` raise `FileNotFoundError`/`JSONDecodeError`.

**Impact**: the endpoint returns 500 (OSError branch) or 400, but the project has been half written: the old `compiled/`
is overwritten/mixed, `import_metadata.json` still marks `read_only`, and there is no rollback; the project can then be neither edited
normally (read-only) nor guaranteed to execute (flow not updated or inconsistent with compiled). If a concurrent transaction is active during this window,
`update_flow`'s `_persist` is also skipped because of `_active_transactions`, leaving files and flow metadata inconsistent.

**Minimal fix**: extract to a temporary directory first; after validation and successful loading of the Flow/metadata, atomically
replace `outputs/` via `ProjectTransaction` (discarding the temporary directory on failure); no failure path may modify
the existing project.

---

## 4. [Medium-High] `/api/ai/draft-flow` makes a synchronous external provider call inside an async handler, with no timeout cap

**Location**: `fnirs_flow/api/routers/ai.py:97-111` (call site `58-62`; timeout source `31-34`)

```python
58  generated = generate_openai_compatible_flow(...)   # urllib.request.urlopen(...)
98  async def generate_ai_draft_endpoint(body: GenerateAIDraftRequest) -> dict[str, Any]:
101     draft_inputs = _draft_generation_inputs(payload, ai_settings)
```

**Trigger**: the request has `ai_settings.mode="openai-compatible"` and the server has
`OPENAI_API_KEY` configured; `_sanitize_ai_settings` accepts the client's `timeout_seconds` as-is, and
`_provider_config` only applies `max(int(...), 1)` with no upper bound; the provider is slow or the client supplies a huge timeout.

**Impact**: `generate_openai_compatible_flow` internally uses a blocking `urlopen` (default 60 s, which the
client can increase) and runs on the single event loop (`cli.py` uses `uvicorn.run(app, ...)` in a single process),
so all API/SSE/health checks are blocked during that time, forming a cheap DoS. The project variant also
makes a paid external call before checking whether the project exists (`ai.py:109` calls, `115` only 404s).

**Minimal fix**: change to `await run_in_threadpool(_draft_generation_inputs, ...)`; clamp
`timeout_seconds` to 1–120 s (server-side upper bound); validate that `project_id` exists before calling the provider.

---

## 5. [Medium] `fork` returns 500 for nonexistent/uncompiled projects and leaves behind empty projects

**Location**: `fnirs_flow/api/routers/packages.py:147-167`

```python
152 source_dir = store.get_output_dir(project_id)
154 proj = store.create(fork_name or f"{project_id}_fork", ...)
156 result = fork_package(str(source_dir), str(fork_dir), unfork=True)
157 store.update_flow(proj.id, load_flow_from_compiled_package(fork_dir / "compiled"))
```

**Trigger**: `POST /api/projects/<nonexistent>/fork`, or forking an existing project that has no `compiled/`.
`store.get_output_dir` does not raise (it returns a nonexistent path), `store.create` creates the new project first,
and then `shutil.copytree` or `load_flow_from_compiled_package` raises `FileNotFoundError`.

**Impact**: the OSError branch returns 500 "File system error during fork" (should be 404/422);
each failure also leaves a new project behind (visible in `list_all`, `flow={}`), and repeated retries accumulate garbage projects without bound.
Verified with a temporary `ProjectStore`: after a failed fork the new project still exists, with `FileNotFoundError` as the exception.

**Minimal fix**: first validate that the source project exists and `compiled/plan.json` loads (404/409), fork into a temporary directory,
and create/commit the new project only after success; delete the created project on failure.

---

## 6. [Medium] FlowVCS history endpoints map ordinary states / nonexistent resources to 500

**Location**: `fnirs_flow/api/routers/history.py:43-47` (see also `21-27`, `50-57`,
`119-127`, `130-138`)

```python
43 @router.get("/api/projects/{project_id}/history/commits", ...)
47     return _store().list_design_commits(project_id, branch, limit=limit, offset=offset)
24     commit_id = _store().initialize_design_history(project_id)
124    _store().delete_design_branch(project_id, name)
```

**Trigger** (all ordinary client operations):
- project exists but design history is not initialized → `list_commits`/`diff`/`checkout` raise
  `HistoryNotInitialized`; `initialize`/`commit` raise `KeyError` for nonexistent projects;
- deleting the current branch → `delete_branch` raises `ValueError` (not `BranchNotFound`);
- `get_commit` also raises `HistoryNotInitialized` for uninitialized history.

**Impact**: HTTP 500, so clients cannot distinguish "not initialized (409/recoverable)", "project not found (404)",
and "invalid branch (409/422)". Verified via ASGI requests: uninitialized `GET commits` → 500;
`POST initialize`/`POST commits` for a nonexistent project → 500; deleting the current branch → 500; only after initialization does
fetching commits return 200.

**Minimal fix**: all `/history/*` entry points should first check existence with `store.get(project_id)` → 404; catch
`HistoryNotInitialized` → 409 (or 200 + empty history); catch `ValueError` (deleting the current branch) → 409;
`CommitNotFound`/`BranchNotFound` → 404.

---

## 7. [Medium] Evidence admission raises TypeError for unhashable JSON values, and block reasons are never persisted

**Location**: `fnirs_flow/api/routers/evidence_automation.py:309-353`

```python
326 if payload.get("admitted") in {True, "true", "1"}:
327     if payload.get("source_valid") is not True and payload.get("source_valid") not in {"true", "1"}:
342 if payload.get("withdrawn_or_corrected") in {True, "true", "1"}:
345     raise HTTPException(status_code=422, detail={"reason_code": "admission_blocked", ...})
```

**Trigger**: the `payload` of `POST /api/evidence/{id}/admission` is arbitrary JSON
(`EvidenceObjectWriteRequest.payload: dict[str, Any]`); when it contains
list/dict values such as `{"admitted": []}`, `{"source_valid": []}`, or `{"withdrawn_or_corrected": {}}`,
`x in {True, "true", "1"}` triggers `TypeError: unhashable type`.

**Impact**: client input causes 500 instead of 422 (HTTP verification showed all three payloads return 500).
Also, `blocking` is non-empty only when entering the branch where `admitted` is true, which then raises immediately, so
`payload["admission_reason_codes"] = ...` at `350-353` is dead code: a blocked admission
never writes reason codes, contradicting the comment "persist the reason on every admission, to support the repair queue".

**Minimal fix**: use a safe boolean normalization function (compare only `is True` or after `isinstance(str)`,
treating everything else as invalid) to avoid set membership tests on arbitrary JSON; either persist the block reason first as an
`admitted=false` record before returning 422, or delete the dead code and explicitly not persist it.

---

## 8. [Medium] `discover-data` reports missing local directories as 500 and mislabels path-validation errors as 404

**Location**: `fnirs_flow/api/routers/discovery.py:144-161`

```python
144 except ValueError as exc:
145     raise api_error(404, "DATASET_NOT_FOUND", str(exc), ...)
153 except (OSError, KeyError, RuntimeError) as exc:
154     raise api_error(500, "DATA_DISCOVERY_FAILED", str(exc), ...)
```

**Trigger**:
- the project has a data root configured, but the directory was deleted/renamed, or `data_path` points to a nonexistent subdirectory →
  `resolve_project_data_path` raises `FileNotFoundError` (an `OSError`) → 500;
- `data_path` is an absolute path, contains `..`, or the project has no data folder configured → raises `ValueError` →
  404 `DATASET_NOT_FOUND` (actually a request validation error, 422).

**Impact**: missing local resources are reported as server failures; path-validation/configuration errors are misreported as "dataset does not exist",
so the frontend cannot give correct guidance ("select a registered dataset" vs "check the path/configuration"). The vendor processed-Hb
branch also falls into 404 when 4 input files are missing (`ValueError` from `discover_project_data`).

**Minimal fix**: catch `FileNotFoundError` separately → 404/422 (e.g. `DATA_FOLDER_NOT_FOUND`);
map path errors from `normalize_project_relative_path` to 422 `INVALID_DATA_PATH`; reserve 404 only for
a genuinely unknown dataset.

---

## 9. [Medium] AI draft rewrites the project Flow directly, bypassing ETag/If-Match and write transactions

**Location**: `fnirs_flow/api/routers/ai.py:105-123` (key lines `114-119`)

```python
114 store = _store()
115 if store.get(project_id) is None: raise HTTPException(404, ...)
117 store.save_draft(project_id, flow)
119 store.update_flow(project_id, flow)   # external mode writes directly, no version condition
```

**Trigger**: `ai_settings.mode="openai-compatible"` generation succeeds (`external=True`),
or another client concurrently issues `PUT /flow` on the same project (that endpoint is versioned + `ProjectTransaction`).

**Impact**: `update_flow` overwrites the canonical flow directly, without checking `If-Match`/`base_revision`
and without acquiring the cross-process write lock; on concurrent saves the later writer silently overwrites the earlier one (lost update), and no 409 is returned.
If another `ProjectTransaction` is active at that moment, `update_flow`'s in-memory changes are skipped by `_persist`
(`project_use_cases.py:304-306`), yet may be written together when an unrelated transaction commits, producing an unexpected
Flow version. The response also claims `imported_to_flow: true`, conflicting with the "needs confirmation" semantics.

**Minimal fix**: reuse the same `save_flow_versioned` + `If-Match`/`428`/`409`
path as `PUT /flow`; or in external mode write only `pending_draft`, leave the canonical flow untouched, and use versioned save after confirmation.

---

## 10. [Low-Medium] Evidence read endpoints run full `materialize()`/hash-chain recomputation per request, and `lineage` has no pagination

**Location**: `fnirs_flow/api/routers/evidence_automation.py:240-254`,
`584-593`, `654-665`; downstream `fnirs_flow/evidence/store.py:213-230`, `322-339`

```python
247 items = [item for item in _store().materialize() if item["object_type"] == ...]
657 events = [event for event in _store().events() if event.object_type.value == object_type ...]
```

**Trigger**: after events.jsonl keeps growing, any call to `/api/evidence/sources`,
`/claims/queue`, `/clusters`, `/syntheses`, `/{id}/admission`, `/{id}/appraisal`,
`/claims/{id}`, or `/lineage/...`. Every `materialize()`/`events()` call rereads the entire
JSONL and recomputes the SHA-256 chain for every event, then filters/paginates in Python.

**Impact**: `limit`/`offset` cannot reduce I/O and CPU (O(total events) per request), and the append-only
log makes this monotonically worse; `/lineage` returns all events for the object with no limit, so response size and memory grow with versions.
Concurrent/repeated reads amplify CPU usage.

**Minimal fix**: maintain a per-object latest-version index or an append-only in-memory cache in `VersionedEvidenceStore`
(updated on write), and have GETs go through the index; add `limit`/`offset` or a tail cap to `/lineage`;
verify the hash chain only at snapshot/publish time, not on the read path.

---

## Supplementary observations (not counted among the 10 findings)

- **Suspected**: the `release_metrics` path of `POST /api/evidence/snapshots/build` requires
  `gate_attestation_sha256` and requires that `<store>/automated_evidence/gate_attestations/<sha>.json`
  exists (`evidence_automation.py:72-100`), but there is no code/endpoint in the repository that writes that file;
  a snapshot built without `release_metrics` has `release_gate_passed=False`. Given that
  `SnapshotController.activate` requires gate passed (`evidence/snapshots.py:246-250`),
  `activate` is always 422 in a pure API flow. If the attestation is placed manually by an external release pipeline, please add documentation.
- **Suspected**: `GET /api/local-folders` (`projects.py:78-102`) accepts arbitrary absolute paths and lists directories,
  without applying the allowed roots from `app.py:_resolve_allowed_local_file`; reasonable as a local folder picker,
  but when exposed remotely with `FNIRS_API_KEY` it constitutes a server filesystem enumeration surface; restricting it to project/configuration roots is recommended.

## Items checked but not reported (to avoid false positives)

- There are no `UploadFile`/`File(...)`/`Form(...)` endpoints anywhere in this repository's routers; zip import has
  `package_policy.py` limits on package/member/compression ratio/file count + `_validate_zip_path` + symlink rejection,
  and `package_path` is validated against the allowed roots of `_resolve_allowed_local_file`.
- `PUT /flow` ETag/If-Match: missing → 428, version conflict → 409 (`FlowVersionConflictError`
  global handler), write transactions have a cross-process lock.
- `snapshot_id` is validated by `_SNAPSHOT_ID_RE` in `_snapshot_path`; `lineage`'s object_type
  is used only for equality filtering, with no path concatenation.
- Evidence write endpoints' idempotency reserve/complete can detect the same key with a different payload (422) and a concurrent
  in-progress request (409); `start_run` also compares payload/provenance.
- Default binding is loopback + `FNIRS_API_KEY` middleware; CORS only allows local origins.
