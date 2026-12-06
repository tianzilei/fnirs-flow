# fnirs-flow v1.3.0 `fnirs_flow/history/` read-only code audit

- Audit targets: `canonical.py`, `diff.py`, `errors.py`, `memory_store.py`, `migration.py`, `models.py`, `service.py`, `store.py`, `zip_json_store.py`, `__init__.py`
- Method: read every file end to end; ran minimal snippet verification with `.venv/bin/python` under `.tmp/home` and `.tmp/audit`; did not run pytest, did not access the network, did not modify repository source.
- Conclusion: 10 reproducible real defects were found, concentrated in migration semantics, content-addressed integrity, state persistence/concurrency, path handling, and the diff contract. Listed below in order of severity.

---

## 1. Snapshots in the current format are all skipped by migration, which still reports success

- Location: `fnirs_flow/history/migration.py:82-85`
- Trigger: create a snapshot with the current version of `ProjectStore`. Before writing to disk, `update_flow()` normalizes the flow into `flow_atoms` through `normalize_flow_payload()`; therefore `project.json["snapshots"][i]["flow"]` only has `flow_atoms` and no `nodes`.
- Impact: `not flow.get("nodes")` is true, every snapshot is counted into `snapshots_skipped`, `snapshots_imported=0`, and finally `report.success=True` is still reported. The API calls `_persist` on success and the UI shows the migration succeeded, but the `legacy/snapshots` branch does not exist at all, so the history data is silently lost. A legitimate empty design `{"nodes": [], "edges": []}` (or `flow_atoms: []`) is also treated as invalid because the empty list is falsy.
- Minimal fix: at the migration boundary call `normalize_flow_payload(flow)` first, then check `isinstance(flow.get("flow_atoms"), list)`; do not use "non-empty nodes" to decide validity, since an empty graph is a legitimate design. Compute the hash and the object from the normalized flow.
- Key code:
  ```python
  82:        flow = snap.get("flow")
  83:        if not flow or not isinstance(flow, dict) or not flow.get("nodes"):
  84:            report.snapshots_skipped += 1
  85:            report.warnings.append(f"Snapshot {snap.get('snapshot_id', '?')}: empty or invalid flow, skipped")
  ```
- Reproduction (real `ProjectStore`, end to end):
  - after `update_flow({"nodes":[...]})` + `create_snapshot()`, the snapshot flow is `['edges', 'flow_atoms', 'schema_version']`;
  - `migrate_snapshots_to_history()` returns `{'snapshots_imported': 0, 'snapshots_skipped': 1, ..., 'success': True}`, and branches contain only `['main']`.

## 2. Migration rewinds main/HEAD to the legacy tip, orphaning the current design commit; running migration again rewinds it once more

- Location: `fnirs_flow/history/migration.py:147-150, 180-185`
- Trigger: the caller runs `svc.initialize(current_flow)` before migrating (which is exactly what the API `ProjectStore.migrate_snapshots_to_history` does), and at least one importable legacy snapshot exists. At this point `state.head.commit_id` is the root just created from current_flow and `current_hash == head_commit.semantic_flow_hash`, so the `else` branch is inevitably taken.
- Impact: `state.refs.heads["main"]` and `state.head.commit_id` are changed to the tail of the legacy chain (the flow of an old snapshot); the root commit of the current design is unreachable from all refs; when the user returns to main they see the old design, and the current flow loses its commit record. On a second migration call, head already points at the previous result, the `else` branch is still taken, and main is rewound again (measured: main went from a 3-node flow to the 2-node legacy tip on the second run, and the report was still success). In addition, the code does not look at `state.head.branch`; if the user is on `dev` or a detached HEAD, migration forcibly switches HEAD away.
- Minimal fix: the comparison should be against the commit at the legacy tip (`svc.store.get_commit(parent_id)`) rather than the current HEAD; if `main` already contains the current flow, keep main/HEAD and do not rewind; create a new commit only when HEAD really is on main and main does not yet contain the current flow, and check the existing `legacy/snapshots` to guarantee idempotence.
- Key code:
  ```python
  149:            head_commit = svc.store.get_commit(state.head.commit_id)
  150:            if current_hash != head_commit.semantic_flow_hash:
  ...
  184:                state.refs.heads["main"] = parent_id
  185:                state.head.commit_id = parent_id
  ```
- Reproduction (MemoryHistoryStore simulating the API order): root `ddb8214745b2`; after migration main is `64da75527549`, the main flow is the legacy `{'nodes':[{'id':'n1'}]}`, and root is unreachable; after the second migration main rewinds from the 3-node flow to the 2-node legacy tip.

## 3. The content-addressed store validates no SHA-256 on read or write, so tampered or corrupted history is silently accepted

- Location: `fnirs_flow/history/zip_json_store.py:76-101`
- Trigger: directly modify `history/objects/...json` or `history/commits/...json` inside the bundle (the manifest checksum of `.fnirsflow` is also inside this zip and can be recomputed together with it); or a partial write leaves an empty/truncated file. `get_object`/`get_commit` return the result of `json.loads` + `model_validate` directly; `put_object`/`put_commit` `return` as soon as the file exists and never repair incorrect content.
- Impact: `compute_object_id`/`compute_commit_id` are only used to compute the file name before writing and are never recomputed on read; `errors.HistoryHashMismatch` is never used anywhere in the repository. A tampered flow can be returned through checkout/diff as a real design; an existing bad file means the correct object can never be written. The core contract of content addressing (the ID is the content fingerprint) is broken, and the bundle's "fail-closed corruption" is not implemented at the history layer.
- Minimal fix: on read, recompute objects with `compute_object_id` and commits with `compute_commit_id` over "the payload with commit_id removed", compare against the requested ID and the in-file `commit_id`, and raise `HistoryHashMismatch` on mismatch; perform the same check in `put_*` before the early return; also write a temporary file + `os.replace`.
- Key code:
  ```python
  84:        if path.is_file():
  85:            return  # content-addressed; identical content is idempotent
  86:        self._write_json(path, obj.model_dump())
  ...
  95:        return DesignCommit.model_validate(self._read_json(path))
  ```
- Reproduction: after changing `flow_atoms[0].id` in the object file to `EVIL`, `get_object(oid)` returns `EVIL` and `compute_object_id(loaded) != oid`; a subsequent `put_object` with the correct object still leaves the bad `{}` content in place.

## 4. Non-atomic state writes with no lock/CAS: can leave a corrupt state, or silently lose commits/branches

- Location: `fnirs_flow/history/zip_json_store.py:49-52, 73-74`; `fnirs_flow/history/service.py:113, 155-162`
- Trigger: two processes/threads commit / create_branch / checkout / initialize at the same time (API server + CLI, or two workers), or a crash/power loss while `state.json` is being written.
- Impact:
  1. `_write_json` calls `path.write_text` directly, so the target is truncated first and then written; when a half JSON document is read, `is_initialized()` is still True, a subsequent `get_state()` raises a native `JSONDecodeError`, the history is unreadable, and `initialize()` will not rebuild it because it is "already initialized".
  2. `HistoryService.commit` reads state on line 113 and overwrites it wholesale on line 162; there is no expected-head check at all. Both callers return success, the later writer overwrites refs, and the earlier writer's commit file still exists but is unreachable (measured: c1 `58127e37` was overwritten by c2 `3edefe6c`, only c2 remained in the main chain, and c1 was unreachable).
  3. `BranchHeadConflict` is defined in `errors.py`, but `HistoryService` never raises it; the expected-head check at the transaction layer is opt-in, and the commit/branch APIs do not use it.
- Minimal fix: `_write_json` should use a uniquely named temporary file in the same directory + `flush/fsync` + `os.replace`; `save_state` should take an expected head (or re-read + compare) and raise `BranchHeadConflict` on mismatch; or the whole project write path should hold a cross-process lock. `initialize` also needs the same lock/CAS.
- Key code:
  ```python
  50:    def _write_json(path: Path, data: dict[str, Any]) -> None:
  51:        path.parent.mkdir(parents=True, exist_ok=True)
  52:        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
  ...
  162:        self._store.save_state(state)
  ```
- Reproduction: two `ZipJsonHistoryStore` handles read the same state and then each commits; in the end main points only at the later writer, and the earlier writer's commit file exists but is unreachable; all service calls return success.

## 5. commit_id / object_id are concatenated into file paths without validation, allowing path traversal (arbitrary `.json` readable)

- Location: `fnirs_flow/history/zip_json_store.py:43-47, 55-56`; call entry points `fnirs_flow/history/service.py:270-273, 280-283`
- Trigger: HTTP `GET /history/commits/{commit_id}`, `GET /history/diff?from_commit=...`, and `POST /history/checkout {"target": ...}` pass the user string unchanged to `get_commit` / `has_commit`. If the ID starts with `..`, the constructor produces `history/commits/.. /<id[2:]>.json`; when `id[2:]` starts with `/`, `Path.__truediv__` treats the whole remainder as an absolute path and escapes the workspace completely.
- Impact: `_commit_path("../../../tmp/owned")` resolves to `/private/tmp/owned.json`; measured, `svc.get_commit("..<absolute path with .json removed>")` read a JSON file outside the workspace and returned its `message` field (cross-project history metadata leak / arbitrary parseable JSON read). Calling `put_object/put_commit` directly (HistoryStore is a public protocol) likewise allows writes outside the workspace. `HistoryService` performs no ID format validation at all.
- Minimal fix: uniformly validate `re.fullmatch(r"[0-9a-f]{64}", id)` inside `_object_path`/`_commit_path` and reject `/`, `\`, `..`; or after construction `resolve()` and confirm `is_relative_to(self._root.resolve())`.
- Key code:
  ```python
  44:        return self._root / _OBJECTS_DIR / object_id[:2] / f"{object_id[2:]}.json"
  47:        return self._root / _COMMITS_DIR / commit_id[:2] / f"{commit_id[2:]}.json"
  ```
- Reproduction: `s._commit_path("../../../tmp/owned")` → `/private/tmp/owned.json`; `svc.get_commit(".." + absolute_target_without_json)` returns the target file's `message`.

## 6. diff only looks at nodes/edges, returns empty changes when top-level flow fields change, and `flow_hash_changed` is never produced

- Location: `fnirs_flow/history/diff.py:21-23, 46-56`; `fnirs_flow/history/service.py:284-291`; `models.py:106-119`
- Trigger: two commits differ only in top-level fields, such as `settings`, `flow_id`, `schema_version`, or change only in fields excluded from the semantic hash such as `metadata`; or two commits have different `semantic_flow_hash` but identical normalized atoms/edges.
- Impact: `svc.commit()` accepts that change and creates a new commit (line 119 of `service.py` even compares the complete flow), but `svc.diff()` returns `changes=[]` while `DiffResult.from_flow_hash != to_flow_hash`. The UI diff panel shows "no changes", so audit/review cannot see the real difference; the `flow_hash_changed` kind reserved in `DiffChange.kind` never appears. Measured: `from/to hashes differ=True, changes=[]`.
- Minimal fix: `compute_flow_diff` should compare top-level fields in addition to atoms/edges (excluding `flow_atoms`/`edges`, which are handled separately), and when `from_flow_hash != to_flow_hash` at least append `DiffChange(kind="flow_hash_changed")` so that "hash changed ⇒ changes non-empty" holds; the hash should be recomputed from the object instead of trusting the commit field.
- Key code:
  ```python
  22:    from_nodes = {n.get("id", ""): n for n in from_flow.get("flow_atoms", [])}
  23:    to_nodes = {n.get("id", ""): n for n in to_flow.get("flow_atoms", [])}
  ...
  55:    from_edges = {_edge_key(e): e for e in from_flow.get("edges", [])}
  56:    to_edges = {_edge_key(e): e for e in to_flow.get("edges", [])}
  ```

## 7. semantic_flow_hash is computed over the un-normalized raw flow, and is inconsistent with dirty/commit semantics

- Location: `fnirs_flow/history/canonical.py:36-43`; `fnirs_flow/history/service.py:119, 229-234`
- Trigger: the same design exists both in the legacy `nodes`/`type` form and in the canonical `flow_atoms`/`atom_type` form (old snapshots imported by migration, the current flow after an old project.json is saved); or only `metadata` is modified (empty-marker normalization in `update_flow` reads `metadata.order_policy`, so it is not a purely non-semantic field).
- Impact:
  - `compute_semantic_flow_id` hashes the raw dict directly and does not call `normalize_flow_payload` (diff does call it). Measured: the same design gives a legacy hash of `f78ac531...` and a canonical hash of `dd161461...`; re-encoding alone produces a new commit, and `check_dirty` also falsely reports dirty.
  - `compute_semantic_flow_id` excludes `metadata/tags/notes/...`, whereas `commit`'s NoChanges also requires `flow == head_object.flow` and `check_dirty` only compares hashes. Thus when only metadata changes, `check_dirty=False` but `commit` still succeeds (measured); the two public contracts answer "is there a change" in opposite ways.
- Minimal fix: normalize uniformly (`normalize_flow_payload`) at the history boundary before computing the semantic hash; define explicitly which fields count as semantic fields; and make `commit`'s NoChanges and `check_dirty` use the same projection/comparison function; do not use full equality on one side and only the hash on the other.
- Key code:
  ```python
  36:def compute_semantic_flow_id(flow: dict[str, Any]) -> str:
  38:    filtered = {
  39:        key: value
  40:        for key, value in flow.items()
  41:        if key not in {"metadata", "created_at", "updated_at", "author", "tags", "notes"}
  42:    }
  43:    return hashlib.sha256(canonical_json_bytes(filtered)).hexdigest()
  ```

## 8. Corrupt history fails open: a corrupt state still counts as initialized, and a missing commit silently truncates the list

- Location: `fnirs_flow/history/zip_json_store.py:61-71, 114-134`; `fnirs_flow/history/memory_store.py:82-89`
- Trigger: `state.json` is empty/truncated/has wrong fields (possibly from the non-atomic write above); a reachable commit file is missing or corrupt; `list_commits` is passed a branch that does not exist.
- Impact:
  - `is_initialized()` only checks whether `state.json` exists; it still returns True when the content is broken, `get_state` raises `JSONDecodeError`/`ValidationError` (not `HistoryError`), the API turns into a 500, and `HistoryService.initialize()` returns immediately because it is "already initialized", so it cannot self-heal.
  - `list_commits` simply `break`s on `CommitNotFound` (the memory store uses `commit is None: break`), silently returning a truncated history; an unknown branch returns `[]` instead of `BranchNotFound`. Audit/UI are misled into believing the subsequent commits do not exist.
- Minimal fix: `is_initialized` should at least attempt to parse and validate `head`/`refs`, or wrap parse exceptions as `HistoryCorrupt`; `list_commits` should raise `HistoryCorrupt` for a reachable but missing commit (or return an explicit truncated marker), and raise `BranchNotFound` for an unknown branch; `initialize` should take an explicit repair/reject path when it encounters a corrupt state.
- Key code:
  ```python
  61:    def is_initialized(self) -> bool:
  62:        return self._state_path().is_file()
  ...
  71:        return HistoryState.model_validate(self._read_json(path))
  ...
  132:                commit = self.get_commit(cid)
  133:            except CommitNotFound:
  134:                break
  ```
- Reproduction: after writing the truncated `{"head": {"mode": "branch"`, `is_initialized=True` and `get_state` raises `JSONDecodeError`; when the parent commit is missing, `list_commits("main")` returns only the child.

## 9. schema_version is effectively inert, and unknown fields are silently dropped

- Location: `fnirs_flow/history/models.py:29-51, 75-80`; `fnirs_flow/history/zip_json_store.py:67-71, 76-80, 91-95`
- Trigger: reading history written by a future version (`schema_version` changes/fields renamed), or a history file with misspelled/missing fields. Pydantic defaults to `extra="ignore"`, and missing fields fall back to defaults.
- Impact: `schema_version` on `HistoryState/DesignObject/DesignCommit` is merely a stored field; the store never validates the supported version. Measured: `DesignCommit.model_validate({"schema_version":"2.0.0","parrents":[...]})` yields `parents=[]` and `design_object_id=""`, and `HistoryState` with `schema_version="9.9.9"` loads just the same. The result may be a truncated parent chain and lost object references while the reader considers the data valid; a subsequent save also writes the downgraded structure back, breaking backward compatibility.
- Minimal fix: validate on read that the `schema_version` of state/object/commit is in the supported set, and reject unknown versions with `HistoryCorrupt`; migrate known versions explicitly; at minimum make unknown fields trigger an error (`extra="forbid"` or schema validation) instead of silently filling in defaults.
- Key code:
  ```python
  29:    schema_version: str = "1.0.0"
  ...
  42:    schema_version: str = "1.0.0"
  ...
  78:    schema_version: str = "1.0.0"
  ```

## 10. Migration sorts by the created_at string: mixed time zones yield a wrong parent chain, and null/non-string values abort the migration

- Location: `fnirs_flow/history/migration.py:72-73, 108`
- Trigger: the `created_at` of legacy snapshots contains different time zone offsets (e.g. `+08:00` and `+00:00`), or is `null`/a number/missing. The snapshots in `project.json` come from external bundles, and historical data may contain such values.
- Impact: string ordering is not time ordering. Measured: `A=10:00+08:00` (actually 02:00Z, earlier) and `B=03:00Z` (later); after sorting B becomes the parent and A the tip, so the parent chain points the wrong way. If `created_at=None` does not take part in the sort comparison, it reaches `DesignCommit` validation and raises `ValidationError`; several mixed types raise `TypeError` in `sorted`. When the migration fails midway, the objects/commits of the preceding snapshots have already been written while state is not saved (see item 4), leaving a partial write.
- Minimal fix: parse `created_at` into an aware `datetime` (handling `Z`, falling back to input order or mtime when missing/null), and use `(parsed_datetime, original_index)` as the sort key; skip a single snapshot with a bad timestamp and record a warning instead of aborting the whole migration.
- Key code:
  ```python
  73:    sorted_snaps = sorted(snapshots, key=lambda s: s.get("created_at", ""))
  ...
  108:        created_at = snap.get("created_at", datetime.now(timezone.utc).isoformat())
  ```

---

## Reproduction summary (all with `.venv/bin/python`, no pytest run)

| # | Reproduction result |
|---|---|
| 1 | A current `ProjectStore` snapshot contains only `flow_atoms`; `migrate_snapshots_to_history` returns `imported=0, skipped=1, success=True`, with no `legacy/snapshots` |
| 2 | After the API-order migration, main changes from the current root to the legacy tip; on the second migration main falls back from the 3-node flow to 2 nodes |
| 3 | After tampering with the object, `get_object` returns the tampered content and the recomputed ID does not match; `put_object` does not repair the existing bad file |
| 4 | Two store handles commit concurrently: main keeps only the later writer, the earlier writer's commit is unreachable; both report success |
| 5 | `_commit_path("../../../tmp/owned")` → `/private/tmp/owned.json`; the service reads a JSON file outside the workspace |
| 6 | Only the top-level `settings` changes: `hashes differ=True, changes=[]` |
| 7 | legacy vs canonical for the same design produce different hashes; only metadata changes: `check_dirty=False`, `commit` succeeds |
| 8 | Truncated state: `is_initialized=True`, `get_state` raises `JSONDecodeError`; when the parent commit is missing the list is silently truncated |
| 9 | A v2/misspelled-field commit is parsed as `parents=[]`, `design_object_id=""`, and a future state version loads as usual |
| 10 | Mixed-time-zone sorting puts the earlier snapshot at the tip; `created_at=None` triggers `ValidationError` |

## Excluded items (checked but not reported as defects)

- ZIP decompression bomb/zip slip: the history layer does not decompress the zip directly; the bundle layer enforces a 10 MiB total, 8 MiB per file, a compression ratio, and path validation. The history layer's issue is the ID path concatenation above, not decompression itself.
- Node/edge alignment in `compute_flow_diff` uses id and a composite key, matching the documented behavior; crashes on duplicate/missing ids are corrupted input and have lower severity than the items above, so they are not listed separately.
- The BFS order of `list_commits` in `HistoryStore` is equivalent to reverse order on a linear chain without merges; merges are not currently supported, so it is not listed separately.
