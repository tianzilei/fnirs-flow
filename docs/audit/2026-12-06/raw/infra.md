# fnirs-flow v1.3.0 infrastructure/security layer read-only audit report

- Audit scope (read line by line): `infrastructure/project_bundle.py`, `concurrency.py`, `transaction.py`, `portability.py`, `uri.py`, `filesystem.py`, `project_data_roots.py`, `security/models.py`, `security/validation.py`, `fnirs_flow/filesystem.py`, `settings.py`
- Method: static review + minimal reproductions constructed inside `.tmp/audit/` with `.venv/bin/python` (pytest not run, repository unmodified, no network access)
- Conclusion: 10 real defects. 2 P0, 7 P1, 1 P2. No real defects were found in `settings.py` or in this layer's `filesystem.py` compatibility exports; `infrastructure/filesystem.py` has only one low-risk symlink robustness issue, which did not make the top 10.

---

## P0-1 `project_id` is not path-validated and can escape the project root directory (risk of arbitrary directory copy/delete)

**Location**
- `project_bundle.py:60-64` (`bundle_path`/`workspace_path` concatenate the id directly)
- `project_bundle.py:469` (staging = `.x{project_id}`), `483-485` (rmtree the workspace first, then replace)
- `project_bundle.py:614-617` (`save_from_staging` performs `rmtree` on `workspace_path(project_id)`)
- `transaction.py:118-120` (staging path), `149` (copytree source)
- `concurrency.py:233` (lock file = `lock_dir/f"{project_id}.lock"`)

**Key code**
```python
def bundle_path(self, project_id: str) -> Path:
    return self.base_dir / f"{project_id}{BUNDLE_SUFFIX}"
def workspace_path(self, project_id: str) -> Path:
    return self.workspace_root / project_id
...
workspace = self.workspace_path(project_id)
if workspace.exists():
    shutil.rmtree(workspace, ignore_errors=True)
```

**Trigger**
Any call that passes external input as `project_id` into these three places. The current repository already has one unvalidated entry point: `POST /api/dependencies/resolve?project_id=...` (`fnirs_flow/api/routers/dependencies.py:22-27`; `project_id` is a **query parameter**, and there is no `store.get`/`ensure_project_loaded` check before `with ProjectTransaction(...)`). By default, when `FNIRS_API_KEY` is unset, local requests are unauthenticated (`api/middleware.py:116-137`), so a local web page can issue a cross-site POST.
Measured with `project_id="../../outside"`: staging was created outside `.staging`, the lock file was created outside `.locks`, and a directory outside the store was successfully `copytree`'d wholesale into staging (`staged secret: True`).
With `project_id=".."`, `workspace_path()` resolves to the project store root; `"../.."` resolves to the store's parent.

**Impact**
1. Any readable directory is copied into a server-writable directory (disk exhaustion; if the target directory contains staging itself, e.g. `project_id="../.."`, the `copytree` dst is inside src, so it recursively copies itself → path explosion/disk exhaustion, **suspected**, verification method below).
2. Lock files/staging/temp directories are created outside the store; for `project_id=".."`, when taking the commit path through `save_from_staging`, lines 615-617 `rmtree` the entire project store (bundle, workspace, versions all deleted). Committing requires `project.json` to exist in staging, so end-to-end triggering is **suspected**; verification method: in a temporary base, manually construct `base/.staging/x/project.json` and then call `ProjectBundleManager(base).save_from_staging("..", staging)`, and observe base being deleted (do not do this in a production directory).
3. Lines 483-485 of `_extract_bundle` have the same rmtree semantics.

**Minimal fix**
- Uniformly validate the id at the entry points of `ProjectBundleManager`, `ProjectLockRegistry`, and `ProjectTransaction`: `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` and ≠ "."/".."; or enforce `resolved.is_relative_to(base_dir.resolve())` before doing mkdir/rmtree/replace.
- `ProjectTransaction.__enter__` should require `ensure_project_loaded(project_id) is True` before allowing staging to be created.
- Encode/hash the id for the lock path (e.g. sha256(id)).

---

## P0-2 `save()` treats the "disposable workspace" as the sole data source; when the workspace is missing/stale, outputs are silently lost

**Location**
- `project_bundle.py:206-211` (only checks that `workspace/project.json` exists)
- `project_bundle.py:245-274` (repackages the whole workspace)
- Caller `application/project_use_cases.py:302-313` (`_persist` first creates the workspace directory and writes project.json, then calls `save`, never calling `ensure_project_loaded` along the way)

**Key code**
```python
workspace = self.workspace_path(project_id)
metadata_path = workspace / "project.json"
if not metadata_path.is_file():
    raise ProjectBundleError(...)
...
for source in self._iter_bundle_files(workspace):
```

**Trigger**
`ProjectStore` lazily loads by default (`project_use_cases.py:266-299`), `.workspaces/<id>` is explicitly described as "disposable working copies", and the tests directly `shutil.rmtree(tmp_path/".workspaces")`. In this state, any save path that writes only metadata will go through `save()`:
- `POST /api/projects/{id}/ai/draft-flow` → `save_draft()` → `_persist()`;
- `confirm-draft` / `discard-draft`, `update_state()` (e.g. the relink API), `commit_project()`.
These calls only require `store.get(project_id) is not None` (which only verifies the bundle, without unpacking).

**Impact (reproduced)**
First write `outputs/derivatives/result.csv` into the project and commit, yielding a bundle with 3 members and revision=2; then clear `.workspaces`, create a new `ProjectStore` (simulating a restart), and call `save_draft()`:
```
before: ['bundle_manifest.json', 'outputs/derivatives/result.csv', 'project.json']
save_draft -> True
after:  ['bundle_manifest.json', 'project.json']
rev: 2 -> 3   # the API returned successfully
```
The outputs were silently removed from the canonical bundle and only remained in `.versions/revision-00000002.fnirsflow` (subject to retention limits; prunable after roughly 5 saves). A second scenario from the same root cause: another process has already committed new outputs, and this process calls `save()` again with a stale workspace, rolling back all the new files.

**Minimal fix**
- On unpack, write `.workspace_revision` (the revision of the canonical manifest + a content digest); `save()`/`save_from_staging()` reject workspaces whose revision does not match.
- `_persist()` calls `ensure_project_loaded()` before writing project.json, and acquires the cross-process write lock.
- Or compare against the previous manifest and force a failure rather than silently repackaging when the number of deleted files exceeds N / `outputs/**` is lost.

---

## P1-3 Stale takeover of the cross-process lock has a TOCTOU; release deletes the successor holder's lock

**Location**: `concurrency.py:149-155` (unlink directly after the stale check), `157-163` (release unlinks unconditionally), `180-194` (the heartbeat thread exits on any OSError; 30s heartbeat vs 300s stale)

**Key code**
```python
except FileExistsError:
    if self._is_stale():
        try:
            self._lock_path.unlink()
        except FileNotFoundError:
            pass
...
def release(self) -> None:
    self._stop_heartbeat()
    try:
        self._lock_path.unlink(missing_ok=True)
```

**Trigger**
- While A holds the lock, its process is suspended/hibernated for >300s (the heartbeat thread does not run), or `os.utime` fails and the heartbeat thread breaks; B deems it stale and takes over; after A resumes, `release()` deletes B's lock file; C immediately obtains an "exclusive" lock → two processes write simultaneously.
- Or A and B both deem the old lock stale; after A unlinks, B then unlinks the new lock A just created (there is no identity check between `stat` and `unlink`).

**Impact**
Mutual exclusion breaks down; two `save_from_staging` calls execute `rmtree(workspace)` + `shutil.move` + `os.replace` at the same time: one side's outputs/metadata are lost, the workspace and bundle become inconsistent — this is silent data corruption.

**Minimal fix**
- Write a `holder_id` into the lock file; before release, re-read it and unlink only when `holder_id` matches.
- For stale takeover, use `os.rename(old, f"{path}.stale-{uuid}")` for atomic preemption and verify the content/mtime after the rename.
- Preferably use a kernel lock such as `fcntl.flock`/`msvcrt.locking`, with the heartbeat only as an auxiliary mechanism.

---

## P1-4 At startup, `recover_staging_directories` unconditionally clears all staging, deleting another process's in-flight transaction

**Location**: `transaction.py:33-51`; call site `project_use_cases.py:293-299` (executed on every `ProjectStore.__init__`)

**Key code**
```python
for entry in sorted(staging_root.iterdir()):
    if not entry.is_dir():
        continue
    try:
        shutil.rmtree(entry, ignore_errors=True)
        count += 1
    except OSError as exc:
```

**Trigger**
Process A is in the middle of a `ProjectTransaction` (compile/execute/flow_saved); process B (a second serve instance, a benchmark, a script, a test) constructs `ProjectStore` → the startup cleanup deletes A's entire `.staging/<project>-<txid>`.

**Impact**
A's `tx.commit()` reports "Staging directory has no project.json", or `save_from_staging` hits `FileNotFoundError` in the middle of packaging (`_iter_bundle_files` has already materialized the path list, and the files are gone by the time they are opened), so uncommitted analysis/compilation results are simply lost. `ignore_errors=True` also makes `except OSError` dead code and inflates the returned count.

**Minimal fix**
- Include an owner in the staging directory name (pid + startup identifier), and at startup delete only directories whose `pid` is dead or which exceed a threshold (e.g. 24h); or check whether the cross-process lock of the corresponding project is held before deleting.
- Remove `ignore_errors=True`; on failure log a warning and correct the count.

---

## P1-5 The bundle's manifest/header is only JSON-parsed and not type-validated; a malformed bundle crashes the whole project store with an uncaught exception

**Location**: `project_bundle.py:139-151` (header reads project.json), `349-360` (`files`/`revision`), `731-791` (history state), `397` (only a fixed set of exception types is caught)

**Key code**
```python
manifest: dict[str, Any] = json.loads(archive.read(manifest_info))
...
if "project.json" in names:
    project_metadata = json.loads(archive.read(project_info))
    manifest["project_metadata"] = project_metadata
...
declared = manifest.get("files", {})
actual = {name for name in names if name != BUNDLE_MANIFEST}
if actual != set(declared):
```

**Trigger**
A bundle that is JSON-valid but structurally wrong, due to disk corruption/sync truncation/external tool modification, or mistakenly written by a future version:
- `project.json` is `[]`, manifest `files` is a list, `revision` is `"x"`, `history/state.json`'s `head.commit_id` is an int.

**Impact (reproduced)**
- `read_bundle_header` → `AttributeError: 'list' object has no attribute 'get'`; `load_all` (`project_use_cases.py:290-291`) only catches `ProjectBundleError/JSONDecodeError/OSError` → **`ProjectStore.__init__` raises directly and the whole API cannot start**, instead of marking the single project as corrupt.
- `verify()` → `TypeError: unhashable type: 'dict'` (files is a list); an int commit_id in `history/state.json` → `TypeError 'int' object is not subscriptable`.
- In the lazy list stage, `revision: "x"` → `list_all()` throws `ValueError: invalid literal for int()` (`int(manifest.get(...))` in `_project_read`).

**Minimal fix**
- Validate field types individually in `read_bundle_header`/`verify` (manifest/project_metadata are dict, `files` is `dict[str, dict]`, `revision` is int, refs/head are dict) and uniformly convert to `ProjectBundleError`.
- Add `(TypeError, AttributeError, ValueError)` to the catch tuples of `load_all` and `_project_read` (note that `ProjectBundleError` is a subclass of ValueError; an explicit wrapper layer is recommended first).

---

## P1-6 The portability scan treats "undecodable/invalid JSON" as an absolute-path hit, causing normal files to block save/open; and the scan happens before the size limit

**Location**: `portability.py:113-129` (returns `["<not-valid-utf8>"]` / `["<invalid-json>"]`), `project_bundle.py:695-699` (raises on any finding), `project_bundle.py:700-707` (scans first, then checks 8MiB)

**Key code**
```python
try:
    text = content.decode("utf-8")
except (UnicodeDecodeError, ValueError):
    return ["<not-valid-utf8>"]
...
except json.JSONDecodeError:
    return ["<invalid-json>"]
```

**Trigger**
Any `.json/.jsonl/.csv/.txt` under `outputs/` or `history/` that is not strictly UTF-8 / not strictly JSON (user-exported files, BOM, NDJSON, truncated json), or a `.csv/.txt` over 8MiB.

**Impact (reproduced)**
- `commit_project` / `save` throws `ProjectBundleError: Machine-local absolute path in outputs/derivatives/bad.json: <invalid-json>` — the error message is misleading, and the user cannot save the project (all analysis results get stuck at transaction commit).
- An existing project is judged corrupt by `verify()` (`380-391`) because of the same file, and cannot be opened/restored.
- `find_absolute_path_records` calls `read_text()` on the whole file before checking `member_size`; large CSV/TXT files are loaded entirely into memory first (OOM/hang) and only afterwards rejected for being >8MiB.

**Minimal fix**
- Split "unreadable/unparseable" and "contains a machine-local absolute path" into different results (warning or skip), rather than treating them as a fatal path finding; at minimum the error messages must be distinguished.
- Check size/suffix with `stat` first, then scan; truncate scans at a byte cap and evaluate in a streaming manner.
- Bad lines in `.jsonl` should likewise be downgraded to warnings.

---

## P1-7 Security validation trusts the client-reported `execution_trust_level`: a custom atom can masquerade as builtin and skip manifest/quarantine checks

**Location**: `security/validation.py:16-18`; `flow/atoms.py:271` (default value); `validation/state.py:452-453` (returns directly for builtin)

**Key code**
```python
for atom in flow.flow_atoms:
    risks.extend(validate_custom_node_safety(atom))
...
# validation/state.py
if node.execution_trust_level == ExecutableTrustLevel.BUILTIN_MANAGED:
    return risks
```

**Trigger**
An executable atom in a flow declares `"execution_trust_level": "builtin_managed"` (or omits the field — `FlowAtom` defaults to `BUILTIN_MANAGED`), even though its `origin=user_created` and its `atom_type/operation` is a custom implementation.

**Impact (reproduced)**
The same atom (`origin=user_created`, `capability_manifest{network:true, shell:true}`):
```
builtin_managed -> []                                   # zero risks
project_custom  -> fatal: safety-operation/network/shell
```
That is, the missing manifest, network/shell, exfiltration paths, and the imported_custom quarantine checks can all be bypassed by a single client field. Whether custom code is actually executed depends on whether the operation resolves in the local registry (**suspected**; verification method: place an atom in the local `~/.fnirsflow/atoms` and submit a flow that way, then after compile check whether the plan's `execution_trust_level` is builtin_managed, then execute and observe the logs). The remaining gates (`security_status`, the package importer's quarantine metadata) also come from writable flow/package content and do not constitute an independent chain of trust.

**Minimal fix**
- The server re-derives the trust level: if the operation is not in the builtin registry → always validate as `project_custom/imported_custom`, ignoring the flow-reported value; likewise for `origin`.
- Any non-builtin atom without a declared manifest is fatal directly, independent of the trust field.

---

## P1-8 The URI bindings / project data roots config files are written non-atomically and malformed structures are not caught; after corruption they are silently cleared

**Location**: `uri.py:127-140`; `project_data_roots.py:18-33` (isomorphic defect)

**Key code**
```python
data = json.loads(self._bindings_file.read_text(encoding="utf-8"))
bindings = data.get("bindings", {})     # AttributeError when data is a list, not caught
...
self._bindings_file.write_text(          # non-atomic: writes directly after truncation
    json.dumps({"version": "1.0.0", "bindings": self._bindings}, indent=2),
```

**Trigger**
- `uri_bindings.json` / `project_data_roots.json` is valid JSON but the top level is not an object (`[]`, `"x"`), or
- the process crashes/loses power in the middle of `write_text`, or two processes (two serve instances) `bind/set` at the same time.

**Impact (reproduced)**
- With a top level of `[]`, `ProjectStore.__init__` throws `AttributeError: 'list' object has no attribute 'get'` — the service cannot start.
- When an interrupted write produces truncated JSON, `_load` catches `JSONDecodeError` and then blanks `self._bindings/self._roots` without warning; the next `bind()/set()` writes back only the new entries, so **all other dataset bindings / project data roots are permanently lost**; with two concurrent processes the latter overwrites the former.

**Minimal fix**
- Change writes to same-directory `tmp + os.replace + fsync` (can reuse the transaction pattern).
- `_load` first validates `isinstance(data, dict)` and that `bindings/roots` are dicts; on parse failure do not silently reset — keep the original file and report an error, or save a `.bak` and go read-only.
- Serialize cross-process reads/writes consistently with the project lock.

---

## P1-9 Bundles with schema 1.0.0 can be read, but saving unconditionally packs according to 1.1.0 rules, so migration silently drops files and can permanently prevent saving

**Location**: `project_bundle.py:34` (supports 1.0.0), `351-363` + `380-391` (1.0 skips trackable and absolute-path validation), `275-282`/`562-573` (always writes 1.1.0), `692-694` (saving unconditionally filters according to 1.1)

**Key code**
```python
if schema_version == BUNDLE_SCHEMA_VERSION and not is_trackable_bundle_path(PurePosixPath(name)):
    raise ProjectBundleError(...)
...
if not is_trackable_bundle_path(relative_posix):
    continue
```

**Trigger**
Restoring/opening a 1.0.0 bundle that contains paths not included in 1.1.0 (e.g. `outputs/work/*.json`, `outputs/export/*`, other files at the root), or text files containing absolute paths; then performing any `save()`.

**Impact (reproduced)**
A 1.0.0 bundle containing `outputs/work/intermediate.json`: it loads successfully, but after the first `save()` the new bundle contains only `project.json` + manifest (`schema_version` becomes 1.1.0), and the file is silently dropped.
A 1.0 project containing absolute paths: `save()` throws `ProjectBundleError` directly in `_iter_bundle_files`, and there is no migration/cleanup entry point, so the project can never be saved again (the bundle can only be fixed by hand).

**Minimal fix**
- Do an explicit one-time migration for 1.0.0: either keep all old files and mark legacy paths in the new manifest, or provide an actionable migration error when opening (listing the incompatible files); do not "read in, cannot write out / quietly lose".
- Or make 1.0 read-only (disable save, prompt to export/create a new project).

---

## P2-10 `CapabilityManifest.checksum` exists in the JSON schema but the Pydantic model has no such field, so it is silently dropped during parsing

**Location**: `security/models.py:7` (re-export), `flow/atoms.py:175-183` (the model has no checksum), `schemas/capability_manifest.schema.json` and `schemas/fnirs_flow.schema.json` both declare `checksum`

**Key code**
```python
class CapabilityManifest(BaseModel):
    allowed_operations: list[str] = Field(default_factory=list)
    file_access: list[str] = Field(default_factory=list)
    network: bool = False
    shell: bool = False
    dependencies: list[str] = Field(default_factory=list)
```

**Trigger**
A flow / executable atom's `capability_manifest` carries a schema-valid `checksum` ("SHA256 of the executable code") that participates in parsing, writing back, or bundling.

**Impact (reproduced)**
For `CapabilityManifest(allowed_operations=["run"], checksum="sha256:...")`, `model_dump()` keeps only 5 fields and `hasattr(..., "checksum")` is False; after `FlowGraph.model_validate` the field disappears. That is, the code-integrity hash advertised by the schema is silently truncated in the model round-trip, security validation never consumes it either, and executable code integrity has no actual constraint (contract inconsistency + silent data loss).

**Minimal fix**
- Add `checksum: str = Field(default="", pattern=r"^(sha256:[0-9a-f]{64})?$")` to `CapabilityManifest`, and validate the digest when importing/trusting a custom atom; if implementing this is not intended, remove the field from both schemas to avoid misleading users.

---

## Appendix: reproduction records (all writes confined to `.tmp/audit/`)
- File loss from workspace loss: after `save_draft` the bundle goes from `outputs/derivatives/result.csv` to only `project.json`, revision 2→3.
- Malformed bundle: `verify` → `TypeError`, `load_all` → `AttributeError`, `list_all` → `ValueError`.
- `find_absolute_path_records`: `bad.json` → `<invalid-json>`, non-UTF-8 `notes.txt` → `<not-valid-utf8>`, both treated as fatal errors by `commit_project`.
- `uri_bindings.json=[]`, `project_data_roots.json=[]` → `ProjectStore.__init__` AttributeError.
- 1.0.0 bundle migration: `outputs/work/intermediate.json` disappears after save.
- `validate_security`: the same atom `builtin_managed` zero risks vs `project_custom` 3 fatal.
- Path traversal: `ProjectTransaction(store, "../../outside")` copies a directory outside the store into staging, and the lock file lands outside `.locks`.
- `CapabilityManifest(checksum=...)` field is dropped.
