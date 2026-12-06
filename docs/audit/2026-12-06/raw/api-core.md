# fnirs-flow v1.3.0 API Core Layer Read-Only Audit

- Scope: `fnirs_flow/api/` top-level `.py` (`app.py, middleware.py, jobs.py, exceptions.py, error_responses.py, models.py, concurrency.py, transaction.py, projects.py, project_use_cases.py, project_bundle.py, portability.py, uri.py, static.py, svg_sanitizer.py, router_dependencies.py, __init__.py`).
- Method: line-by-line reading + dependency-chain verification + small ASGI/thread probes under `.tmp/audit/` with `.venv/bin/python` (no pytest run, no network access, repository unmodified, no git operations).
- Conclusion: 10 genuine defects, ordered by severity. Except for the narrow window noted in item 2, every phenomenon was reproduced with an actual probe; inferences that could not be reproduced reliably are marked "suspected".

---

## 1. [High - Security] The "local-only key exemption" check is bypassable: `client=None` over UDS passes directly, and Host is not validated at all (DNS rebinding)

**Location**: `fnirs_flow/api/middleware.py:123-124`, `fnirs_flow/api/middleware.py:28-31`

**Trigger**:
1. By default `FNIRS_API_KEY=""`, and the server listens only on loopback;
2. When deployed with `uvicorn --uds` (or with a Unix socket behind a local reverse proxy), uvicorn's `get_remote_addr()` returns `None` for UDS (uvicorn 0.54 `protocols/utils.py:13-22`), `request.client` is `None`, and `is_loopback_host(None)` returns `True`;
3. A malicious browser page reaches the local port via DNS rebinding (`evil.com` → 127.0.0.1): the TCP peer is still 127.0.0.1, the `Host` is `evil.com:8000`, and the server has neither `TrustedHostMiddleware` nor any Host/Origin validation.

**Impact**: The LocalOnly middleware is not authentication but a peer-IP check. Under any of the conditions above, an attacker who is remote (via socket/proxy) or present in a web page can call every API without authentication: create projects, modify flows, compile/execute, import local bundles, read results and SSE progress. An ASGI probe with `client=None` got 200 from `/api/projects`; only after switching to `("203.0.113.10", 1234)` did it return 403.

**Minimal fix**: Determine the origin from `Host` (plus `Origin`/`Sec-Fetch-Site` if necessary) rather than the peer IP: configure `TrustedHostMiddleware(allowed_hosts=["127.0.0.1","localhost","[::1]", ...])`; always treat `request.client is None` as "remote"; force `FNIRS_API_KEY` whenever the Host is not loopback.

```python
host = request.client.host if request.client else None   # middleware.py:123
if not is_loopback_host(host):                          # 124
...
if not host:                                            # 30
    return True                                         # 31
```

---

## 2. [High - Data Integrity] API startup unconditionally deletes staging directories that other processes are using

**Location**: `fnirs_flow/api/app.py:59-62` (trigger point); root cause: `fnirs_flow/application/project_use_cases.py:281-300`, `fnirs_flow/infrastructure/transaction.py:33-51`

**Trigger**: A CLI (`compile/run/import...`) or another API process is inside a `ProjectTransaction` (`.staging/<project>-<tx>` exists, the project cross-process lock is already held) when this API starts — lifespan's `get_store()` constructs `ProjectStore` → `_recover_staging()` → `recover_staging_directories()`, which runs `shutil.rmtree` on each `.staging/*` entry without reading `.locks`. The reverse also holds: any CLI command that constructs `ProjectStore` likewise wipes the staging directories of a running API.

**Impact**: The active transaction receives `ProjectTransactionError("No staging directory to commit")` at commit time, and all output of a long-running compile/execute is lost; because the transaction rolls back, the canonical bundle usually keeps the old version, but the user is left with an inexplicable error. If the deletion lands after the zip has been fully written and `os.replace` has swapped the bundle but before `shutil.move(staging→workspace)` has completed, an inconsistent state may remain in which the bundle is newer than the workspace (**suspected**, narrow window). This directly conflicts with the cross-process lock design implemented specifically in the code.

**Evidence**: In the probe, a `ProjectTransaction` was first opened in a thread and data written into staging; a second `ProjectStore(base)` was then constructed, the log emitted `Recovered 1 stale staging directory(ies)`, and the first transaction subsequently failed to commit.

**Minimal fix**: Write the owner PID + heartbeat (or the project ID) into the staging directory; before cleanup, first try to acquire the project's cross-process lock, or skip directories whose "lock is held + mtime has not expired"; only clean directories that exceed the stale threshold and whose lock is free.

```python
for entry in sorted(staging_root.iterdir()):   # transaction.py:43
    ...
    shutil.rmtree(entry, ignore_errors=True)   # 47
```

---

## 3. [High - Correctness] Cancel/commit race: already-committed output is reported as cancelled / result=None

**Location**: `fnirs_flow/api/jobs.py:192-193`, `208-216`, `240-256`

**Trigger**: After `runner` returns, while `tx.commit()` is compressing the whole bundle (seconds for a large project), the client calls `POST /api/projects/{id}/attempts/{attempt}/cancel`. In `cancel()`, `future.cancel()` returns False (the task has already started), so only `cancel_event` and `cancelling` are set; `_run` has already committed successfully at line 192, yet at line 210 it still checks `cancel_event` and goes down the `_mark_cancelled` path.

**Impact**: The job's final state is `cancelled` with `result=None`, but the workspace/bundle already contains this execution's output (the probe confirmed `committed.txt` exists). A client that retries on "cancelled" re-executes and overwrites the output; `GET /attempts` contradicts the actual on-disk state.

**Minimal fix**: The commit phase is irreversible — make the last cancel decision before `tx.commit()`; once commit is entered, the final state may only be `completed` (optionally keeping `cancel_requested=True` with an explanatory note); or introduce a `committing` state in which cancel returns 409.

```python
tx.commit()                              # jobs.py:192
...
if cancel_event.is_set():                # 210
    self._mark_cancelled(job)            # 211
    return
```

**Evidence**: In the probe, cancel returned `cancelling`, the final state was `status=cancelled/result is None`, and the output files were already in the workspace.

---

## 4. [High - Availability/Deployment] With `FNIRS_API_KEY` set, the built-in WebUI cannot be opened at all

**Location**: `fnirs_flow/api/middleware.py:144-148` (together with `PUBLIC_PATHS`, line 19), `fnirs_flow/api/static.py:33-44`

**Trigger**: Start with `--host 0.0.0.0` + `FNIRS_API_KEY` as the CLI intends (`cli.py:994-997` forces a key for non-loopback binds), then open `http://host:8000/` in a browser.

**Impact**: `PUBLIC_PATHS` contains only `/api/health`, `/docs`, `/openapi.json`, `/redoc`, so `/`, `/index.html`, and `/assets/*.js` all return 401; the browser cannot attach `x-api-key` when loading static assets, and the `webui` axios never sends that header either (`webui/src/api/client.ts:9-13`), so even if the static pages were allowed through, all frontend API calls would still be 401. `/docs` does open, but `app.openapi()`'s `securitySchemes` is `None`, so Swagger "Try it out" cannot authenticate either. In other words, the "remote WebUI" mode advertised by the README/CLI is not actually usable.

**Additional defect**: Line 146 passes the header's `str` directly to `hmac.compare_digest`; `x-api-key: é` (non-ASCII after latin-1 decoding) raises `TypeError: comparing strings with non-ASCII characters is not supported`, so an unauthenticated request gets 500 instead of 401 (measured).

**Minimal fix**: Apply key validation only to the `/api` prefix (minus PUBLIC_PATHS) and let static files and the SPA through; register an `APIKeyHeader` security scheme in OpenAPI and add the dependency to routes; if a browser session is genuinely required, provide a cookie/session or inject a bootstrap token server-side; normalize with `.encode("latin-1")` before comparing and catch type errors.

```python
if not api_key or request.url.path in PUBLIC_PATHS:              # 144
    return await call_next(request)
if not hmac.compare_digest(request.headers.get("x-api-key", ""), api_key):  # 146
```

**Evidence**: With key=secret, `/` is 401, `/assets/app.js` is 401, `/docs` is 200, `/openapi.json` is 200, and `/api/projects` with the key is 200.

---

## 5. [Medium-High - Lifecycle] JobManager is never shut down: Ctrl+C hangs, and queued jobs still run after shutdown

**Location**: `fnirs_flow/api/app.py:68-69` (shutdown is empty), `fnirs_flow/api/jobs.py:258-259`

**Trigger**: Stop uvicorn normally while a job is running/queued, or exit a TestClient. `_job_manager` is a module global, created lazily only in the first request that uses `bind_router_context`; lifespan neither creates it nor closes it.

**Impact**: `executor.shutdown(wait=False, cancel_futures=False)` neither cancels queued jobs nor notifies running ones; `ThreadPoolExecutor` worker threads are non-daemon, and interpreter atexit joins them, so after Ctrl+C the process waits until every analysis job finishes (probe: a 3-second job added 3 seconds to exit; real fNIRS jobs can take minutes). All queued jobs still run after shutdown (probe: all 3 queued jobs completed). After the process exits, running jobs are not marked as interrupted, so the next startup's recovery re-runs them.

**Minimal fix**: In lifespan's `finally`, close the manager if it was created: first `set()` the cancel event on every non-terminal job and persist `cancelled` (or a new `interrupted`), then `executor.shutdown(wait=False, cancel_futures=True)`; `_load_persisted` must not automatically re-run `interrupted` jobs — require manual confirmation.

```python
yield
# Shutdown (nothing to do)                        # app.py:68-69
...
self._executor.shutdown(wait=wait, cancel_futures=False)  # jobs.py:259
```

---

## 6. [Medium - Correctness/Resources] Persistence failure turns a job into a "ghost" or causes duplicate execution; persistence also compresses the whole bundle inside the event loop

**Location**: `fnirs_flow/api/jobs.py:151-156`, `169-171`, `208-216`, `94-109`

**Trigger**: Disk full, permission error, temporary directory anomaly, or `store.commit_project()` raising `ProjectBundleError` (for example an absolute path/symlink appearing in the workspace).

**Impact**:
1. `create()` puts the job into `_jobs` before `_persist(job)`, and `_submit` runs after that; when `_persist` raises, the endpoint returns 500, but the job stays in memory for the lifetime of the process in state `queued`, with no Future, and never executes (measured and reproduced); `GET /attempts` keeps showing it, and it disappears after a process restart.
2. The `_persist` calls at lines 171 and 216 of `_run` are both outside the `try`; a failure makes the worker thread exit with an exception, the job stuck at `running` in memory/on disk, and after a restart recovery treats the already-committed attempt as unfinished and re-runs it, producing duplicate output.
3. `_persist` calls `store.commit_project()` while holding `self._lock`, zipping the entire project (105-109); `create()` is called directly by the async route (`routers/execution.py:89`), so it blocks the event loop synchronously and waits on the store's global lock, stalling SSE/health/other requests for the duration.
4. That recovery runs during manager construction (`bind_router_context` triggers `job_manager_provider()` on every project route); if `_persist` fails during recovery, manager construction fails, all project routes return 500, while `/api/health` still returns 200.

**Minimal fix**: Persist successfully first, then insert into the table and submit (on failure, roll back and do not return the job); wrap every `_persist` call in try and degrade to `failed/error`; move bundle commit outside the manager lock, preferably to background execution; commit the bundle only for terminal states, and put persistence/commit on `run_in_threadpool` or a queue.

```python
with self._lock:
    self._jobs[key] = job
    self._cancel_events[key] = threading.Event()
    self._persist(job)        # 154 throws -> ghost job
    self._submit(key)
```

---

## 7. [Medium - Security/Defense in Depth] The SVG blacklist sanitizer is bypassable; the API returns markup containing event handlers

**Location**: `fnirs_flow/api/svg_sanitizer.py:28-39` (the attribute regex requires a `\s+` prefix), `69-74` (replacement only)

**Trigger**: The result directory `outputs/derivatives/group/*.svg` contains forms that the HTML5 tokenizer accepts but the blacklist regex does not match, for example `<a/onmouseover="alert(1)">` (a `/` immediately adjacent to the attribute name is still parsed as an attribute) or an unclosed `<script>…</svg>`. `GET /api/projects/{id}/results/group` returns them verbatim.

**Impact**: `sanitize_svg()` documents an "inert inline SVG" guarantee, yet it returns the inputs above verbatim (three cases measured). The built-in WebUI sanitizes again on the client with DOMPurify (`webui/src/utils/sanitizeSvg.ts:78-82`), so the bundled UI is not easily exploited; but any API consumer that trusts this field and assigns it directly to `innerHTML` is exposed to XSS, and result plots usually come from imported bundles or project output, i.e. untrusted content.

**Minimal fix**: Do not use blacklist regexes; rebuild the tree with an XML/HTML parser (defusedxml/allowlist) keeping only `svg/g/path/...` and `d/fill/stroke/...`, and return an empty string on parse failure; at minimum add tests for `<tag/attr>`, attributes without whitespace, and unclosed tags.

```python
_EVENT_HANDLER_ATTR_RE = re.compile(r"\s+on[a-zA-Z]+\s*=...")   # 28: requires whitespace
...
sanitized = _EVENT_HANDLER_ATTR_RE.sub("", sanitized)          # 71
```

**Evidence**: `sanitize_svg('<svg><a/onmouseover="alert(1)">x</a></svg>')` returns verbatim; `'<svg><image/onerror="alert(1)" href="#x"/></svg>'` returns verbatim; `'<svg><script>alert(1)</svg>'` returns verbatim.

---

## 8. [Medium - Resources] Unbounded growth of job/Future state, with no retention or pagination

**Location**: `fnirs_flow/api/jobs.py:85-88`, `158-159`, `233-238`

**Trigger**: Long-running operation with repeated executions (every execute adds an attempt and a `job.json`).

**Impact**: `_jobs`, `_cancel_events`, and `_futures` hold one entry per attempt and are never cleaned up; `_futures[key]` keeps completed Futures forever; `_jobs` keeps the full `ExecuteResult` (all artifacts). `GET /attempts` deep-copies the project's entire history and calls `is_file()` synchronously for every artifact, so the response grows linearly with history; `_load_persisted()` scans the attempts of all projects and reads each `job.json` when the manager is first constructed (triggered by any project route), slowing down the first request; `outputs/attempts/*/job.json` accumulates forever with no retention.

**Minimal fix**: Add a done callback to Futures and remove them from `_futures`; set a retention cap for terminal jobs (for example the most recent N per project); add `limit/cursor` to `GET /attempts`; bring attempts/job.json under retention; avoid full deep copies in `list()`.

```python
self._jobs: dict[tuple[str, str], ExecutionJobRead] = {}       # 85
...
self._futures[key] = self._executor.submit(self._run, key)     # 159
```

---

## 9. [Medium - Contract] Two mutually incompatible error envelopes; OpenAPI declares no error model at all

**Location**: `fnirs_flow/api/error_responses.py:19-25`, `50-63` (the handler returns top-level `code/message`), `28-47` (`api_error` is wrapped by FastAPI as `{"detail": {...}}`), `108-114`

**Trigger**: A project revision conflict (through the registered handler) returns `{"code":"PROJECT_REVISION_CONFLICT",...}`; a flow version conflict on the same save path is top-level as well; while execute/compile/export etc. go through `api_error()` and return `{"detail":{"code":...}}`.

**Impact**: Clients need two parsing paths; the tests have already split (`tests/test_flow_versions.py:29` asserts a top-level `code`, `tests/test_api.py:644` asserts `detail.code`). The OpenAPI responses declare no 409/408/500 and no envelope, so generated clients cannot handle them; the handler hardcodes `stage` to `"save"` (lock/busy/transaction also occur during compile/execute), `ProjectLockTimeoutError` maps to 408 (semantically "request wait timeout", not a lock timeout), and 500 transaction errors are marked `recoverable: True` — all of which can mislead retries.

**Minimal fix**: Unify the envelope (preferably have the handler also return `{"detail": {...}}`, or convert everything to an explicit `response_model`); pass `stage` in from the raise site; define a shared error model for 409/408/500 and declare it in the routes' `responses`.

```python
return JSONResponse(status_code=409, content={"code": ..., "message": ...})  # handler:21
...
return HTTPException(status_code=..., detail={...})                        # api_error:38-47
```

**Evidence**: On the same app, the handler response's top-level keys are `code,current_revision,...,suggested_action`, whereas `api_error` after FastAPI has only `detail` at the top level.

---

## 10. [Medium-Low - Contract] The SPA catch-all returns 200 HTML for unknown `/api/*` and pollutes OpenAPI

**Location**: `fnirs_flow/api/static.py:33-44` (registered last at `app.py:186`)

**Trigger**: `GET /api/does-not-exist`, a misspelled API path, or a client requesting a deleted endpoint.

**Impact**: Returns `200 text/html` with `index.html`, disguising a 404 failure as success; JSON clients such as axios fail to parse it; OpenAPI genuinely contains `GET /{full_path}` (declaring 200 JSON, 422), completely at odds with the actual HTML/403/503, so generated clients gain an extra operation that swallows every unknown path. Measured: `/api/does-not-exist` → 200 `text/html`; `app.openapi()["paths"]` contains `/{full_path}`.

**Minimal fix**: `@router.get(..., include_in_schema=False)`; inside the catch-all, return 404 JSON for `full_path == "api"` or `full_path.startswith("api/")`; fall back to `index.html` only for GETs that are non-API and have no extension.

```python
@router.get("/{full_path:path}")            # 33, missing include_in_schema=False
...
index = dist_dir.joinpath("index.html")
if index.is_file():
    return Response(content=index.read_bytes(), media_type="text/html")   # 42-44
```

---

## Appendix: Probe Scripts

All under `.tmp/audit/`: `asgi_harness.py`, `asgi_harness2.py`, `nonascii_probe.py`, `staging_probe.py`, `cancel_race_probe.py`, `ghost_probe.py`, `exit_probe.py`, `job_probe.py`. All temporary stores are under `.tmp/audit/`, with `HOME` pointing at `.tmp/home`.
