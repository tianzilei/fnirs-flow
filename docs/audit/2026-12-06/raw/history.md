# fnirs-flow v1.3.0 `fnirs_flow/history/` 只读代码审计

- 审计对象：`canonical.py`, `diff.py`, `errors.py`, `memory_store.py`, `migration.py`, `models.py`, `service.py`, `store.py`, `zip_json_store.py`, `__init__.py`
- 方式：逐文件通读；用 `.venv/bin/python` 在 `.tmp/home`、`.tmp/audit` 下跑最小片段验证；未跑 pytest，未联网，未改仓库源码。
- 结论：发现 10 个可复现的真实缺陷，集中在迁移语义、内容寻址完整性、状态持久化/并发、路径处理、diff 契约。按严重度排列如下。

---

## 1. 当前格式的 snapshot 被迁移全部跳过，且仍报告 success

- 位置：`fnirs_flow/history/migration.py:82-85`
- 触发条件：用当前版本 `ProjectStore` 创建 snapshot。`update_flow()` 在落盘前会经 `normalize_flow_payload()` 把 flow 规范成 `flow_atoms`；因此 `project.json["snapshots"][i]["flow"]` 只有 `flow_atoms`，没有 `nodes`。
- 实际后果：`not flow.get("nodes")` 为真，每个 snapshot 都计入 `snapshots_skipped`，`snapshots_imported=0`，最后仍 `report.success=True`。API 在 success 时调用 `_persist`，UI 显示迁移成功，但 `legacy/snapshots` 分支根本不存在，历史数据静默丢失。合法的空设计 `{"nodes": [], "edges": []}`（或 `flow_atoms: []`）也会因空列表 falsy 被当成 invalid。
- 最小修复：迁移边界先 `normalize_flow_payload(flow)`，再判断 `isinstance(flow.get("flow_atoms"), list)`；不要用“非空 nodes”判断有效性，空图是合法设计。用规范化后的 flow 计算 hash 与 object。
- 关键代码：
  ```python
  82:        flow = snap.get("flow")
  83:        if not flow or not isinstance(flow, dict) or not flow.get("nodes"):
  84:            report.snapshots_skipped += 1
  85:            report.warnings.append(f"Snapshot {snap.get('snapshot_id', '?')}: empty or invalid flow, skipped")
  ```
- 复现（真实 `ProjectStore` 端到端）：
  - `update_flow({"nodes":[...]})` + `create_snapshot()` 后，snapshot flow 为 `['edges', 'flow_atoms', 'schema_version']`；
  - `migrate_snapshots_to_history()` 返回 `{'snapshots_imported': 0, 'snapshots_skipped': 1, ..., 'success': True}`，branches 只有 `['main']`。

## 2. 迁移把 main/HEAD 回退到 legacy tip，当前设计提交被孤儿化；重复迁移会再次回退

- 位置：`fnirs_flow/history/migration.py:147-150, 180-185`
- 触发条件：调用方先 `svc.initialize(current_flow)` 再迁移（API `ProjectStore.migrate_snapshots_to_history` 正是如此），且存在至少一个可导入的 legacy snapshot。此时 `state.head.commit_id` 是刚用 current_flow 建的 root，`current_hash == head_commit.semantic_flow_hash`，必然进入 `else`。
- 实际后果：`state.refs.heads["main"]` 与 `state.head.commit_id` 被改成 legacy 链尾（旧 snapshot 的 flow），当前设计的 root commit 从所有 ref 不可达；用户回到 main 会看到旧设计，当前 flow 丢失提交记录。第二次调用迁移时，head 已经指向上次结果，仍会走 `else`，把 main 再次回退（实测 3 节点 main 第二次变成 2 节点 legacy tip，report 仍 success）。此外代码不看 `state.head.branch`，若用户在 `dev` 或 detached HEAD，迁移会强行把 HEAD 切走。
- 最小修复：比较对象应是 legacy tip 的 commit（`svc.store.get_commit(parent_id)`）而不是当前 HEAD；如果 `main` 已存在当前流程，保留 main/HEAD，不要回退；仅在 HEAD 确实位于 main 且 main 尚未包含当前流程时创建新提交，并检查已有 `legacy/snapshots` 以保证幂等。
- 关键代码：
  ```python
  149:            head_commit = svc.store.get_commit(state.head.commit_id)
  150:            if current_hash != head_commit.semantic_flow_hash:
  ...
  184:                state.refs.heads["main"] = parent_id
  185:                state.head.commit_id = parent_id
  ```
- 复现（MemoryHistoryStore 模拟 API 顺序）：root `ddb8214745b2`，迁移后 main `64da75527549`，main flow 为 legacy `{'nodes':[{'id':'n1'}]}`，root 不可达；第二次迁移后 main 从 3 节点 flow 回退为 2 节点 legacy tip。

## 3. 内容寻址存储读/写都不校验 SHA-256，被篡改或损坏的历史会被静默接受

- 位置：`fnirs_flow/history/zip_json_store.py:76-101`
- 触发条件：直接修改 bundle 内 `history/objects/...json` 或 `history/commits/...json`（`.fnirsflow` 的 manifest 校验和也在这个 zip 内，可一并重算）；或部分写入留下空/半截文件。`get_object`/`get_commit` 直接 `json.loads` + `model_validate` 返回；`put_object`/`put_commit` 看到文件存在就 `return`，不会修复错误内容。
- 实际后果：`compute_object_id`/`compute_commit_id` 只用于写入前计算文件名，读取时从不重算；`errors.HistoryHashMismatch` 全仓库未被使用。篡改后的 flow 可通过 checkout/diff 被当作真实设计返回；已有坏文件使正确的对象永远写不进去。内容寻址的核心契约（ID 即内容指纹）失效，Bundle 的“fail-closed corruption”在 history 层没有落实。
- 最小修复：读取时对 object 用 `compute_object_id`、对 commit 用“去掉 commit_id 后的 payload”重算 `compute_commit_id`，与请求 ID 和文件内 `commit_id` 比对，不匹配抛 `HistoryHashMismatch`；`put_*` 在 early-return 前也做同样校验；同时写临时文件 + `os.replace`。
- 关键代码：
  ```python
  84:        if path.is_file():
  85:            return  # content-addressed; identical content is idempotent
  86:        self._write_json(path, obj.model_dump())
  ...
  95:        return DesignCommit.model_validate(self._read_json(path))
  ```
- 复现：把 object 文件中的 `flow_atoms[0].id` 改为 `EVIL` 后，`get_object(oid)` 返回 `EVIL`，`compute_object_id(loaded) != oid`；再 `put_object` 正确对象仍保留坏的 `{}` 内容。

## 4. 状态写入非原子 + 无锁/CAS：可留下坏 state，或静默丢失提交/分支

- 位置：`fnirs_flow/history/zip_json_store.py:49-52, 73-74`；`fnirs_flow/history/service.py:113, 155-162`
- 触发条件：两个进程/线程同时 commit / create_branch / checkout / initialize（API server + CLI，或双 worker），或写入 `state.json` 过程中崩溃/断电。
- 实际后果：
  1. `_write_json` 直接 `path.write_text`，目标先被 truncate 再写；读到半截 JSON 时 `is_initialized()` 仍为 True，后续 `get_state()` 抛原生 `JSONDecodeError`，历史不可读且 `initialize()` 因“已初始化”不会重建。
  2. `HistoryService.commit` 在 113 行读 state，162 行整体覆盖保存；没有任何 expected-head 检查。两个调用者都返回成功，后写者覆盖 refs，先写者的 commit 文件还在但不可达（实测 c1 `58127e37` 被 c2 `3edefe6c` 覆盖，main 链只剩 c2，c1 不可达）。
  3. `BranchHeadConflict` 在 `errors.py` 定义，但 `HistoryService` 从未抛出；事务层的 expected-head 检查是 opt-in，commit/branch API 未使用。
- 最小修复：`_write_json` 用同目录唯一临时文件 + `flush/fsync` + `os.replace`；`save_state` 增加 expected head（或 re-read + compare）并在不一致时抛 `BranchHeadConflict`；或整个项目写路径持有跨进程锁。`initialize` 也需同样的锁/CAS。
- 关键代码：
  ```python
  50:    def _write_json(path: Path, data: dict[str, Any]) -> None:
  51:        path.parent.mkdir(parents=True, exist_ok=True)
  52:        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
  ...
  162:        self._store.save_state(state)
  ```
- 复现：两个 `ZipJsonHistoryStore` 句柄读同一 state 后各自提交，最终 main 只指向后写者，先写者 commit 文件存在但不可达；服务调用均返回成功。

## 5. commit_id / object_id 未校验即拼入文件路径，存在路径穿越（可读任意 `.json`）

- 位置：`fnirs_flow/history/zip_json_store.py:43-47, 55-56`；调用入口 `fnirs_flow/history/service.py:270-273, 280-283`
- 触发条件：HTTP 的 `GET /history/commits/{commit_id}`、`GET /history/diff?from_commit=...`、`POST /history/checkout {"target": ...}` 把用户字符串原样传给 `get_commit` / `has_commit`。若 ID 以 `..` 开头，构造函数得到 `history/commits/.. /<id[2:]>.json`；当 `id[2:]` 以 `/` 开始时，`Path.__truediv__` 把整个剩余部分当绝对路径，直接逃出 workspace。
- 实际后果：`_commit_path("../../../tmp/owned")` 解析为 `/private/tmp/owned.json`；实测用 `svc.get_commit("..<绝对路径去 .json>")` 读到了 workspace 外的 JSON，并返回其 `message` 字段（跨项目历史元数据泄露 / 任意可解析 JSON 读取）。若直接调用 `put_object/put_commit`（HistoryStore 是公开协议），同样可写出 workspace 外。`HistoryService` 没有任何 ID 格式校验。
- 最小修复：在 `_object_path`/`_commit_path` 内统一校验 `re.fullmatch(r"[0-9a-f]{64}", id)`，拒绝 `/`、`\`、`..`；或构造后 `resolve()` 并确认 `is_relative_to(self._root.resolve())`。
- 关键代码：
  ```python
  44:        return self._root / _OBJECTS_DIR / object_id[:2] / f"{object_id[2:]}.json"
  47:        return self._root / _COMMITS_DIR / commit_id[:2] / f"{commit_id[2:]}.json"
  ```
- 复现：`s._commit_path("../../../tmp/owned")` → `/private/tmp/owned.json`；`svc.get_commit(".." + absolute_target_without_json)` 返回目标文件的 `message`。

## 6. diff 只看 nodes/edges，顶层 flow 字段变化时返回空 changes，`flow_hash_changed` 从未产生

- 位置：`fnirs_flow/history/diff.py:21-23, 46-56`；`fnirs_flow/history/service.py:284-291`；`models.py:106-119`
- 触发条件：两个 commit 只在顶层字段变化，例如 `settings`、`flow_id`、`schema_version`，或仅在 `metadata` 等被 semantic hash 排除的字段上变化；或两个 commit 的 `semantic_flow_hash` 不同但 normalized 的 atoms/edges 相同。
- 实际后果：`svc.commit()` 接受该变化并生成新 commit（`service.py:119` 还比较完整 flow），但 `svc.diff()` 返回 `changes=[]`，同时 `DiffResult.from_flow_hash != to_flow_hash`。UI 的 diff 面板会显示“无变化”，审计/评审无法看到真实差异；`DiffChange.kind` 中预留的 `flow_hash_changed` 永远不出现。实测：`from/to hashes differ=True, changes=[]`。
- 最小修复：`compute_flow_diff` 在比较 atoms/edges 之外比较顶层字段（排除已单独处理的 `flow_atoms`/`edges`），并在 `from_flow_hash != to_flow_hash` 时至少追加 `DiffChange(kind="flow_hash_changed")`，保证“hash 变了 ⇒ changes 非空”；hash 应由 object 重算而不是信任 commit 字段。
- 关键代码：
  ```python
  22:    from_nodes = {n.get("id", ""): n for n in from_flow.get("flow_atoms", [])}
  23:    to_nodes = {n.get("id", ""): n for n in to_flow.get("flow_atoms", [])}
  ...
  55:    from_edges = {_edge_key(e): e for e in from_flow.get("edges", [])}
  56:    to_edges = {_edge_key(e): e for e in to_flow.get("edges", [])}
  ```

## 7. semantic_flow_hash 对未规范化的原始 flow 计算，且与 dirty/commit 语义不一致

- 位置：`fnirs_flow/history/canonical.py:36-43`；`fnirs_flow/history/service.py:119, 229-234`
- 触发条件：同一设计以 legacy `nodes`/`type` 形式与 canonical `flow_atoms`/`atom_type` 形式存在（迁移导入的旧 snapshot、旧 project.json 保存后的当前 flow）；或只修改 `metadata`（`update_flow` 的 empty-marker 规范化会读 `metadata.order_policy`，并非纯非语义字段）。
- 实际后果：
  - `compute_semantic_flow_id` 直接哈希原始 dict，不调用 `normalize_flow_payload`（diff 却调用了）。实测同一设计 legacy hash `f78ac531...`、canonical hash `dd161461...`；仅重新编码就会产生新 commit，`check_dirty` 也会误报 dirty。
  - `compute_semantic_flow_id` 排除 `metadata/tags/notes/...`，而 `commit` 的 NoChanges 还要求 `flow == head_object.flow`，`check_dirty` 只比 hash。于是只改 metadata 时 `check_dirty=False`，但 `commit` 仍成功（实测），两个公开契约对“是否有变化”回答相反。
- 最小修复：在历史边界统一规范化（`normalize_flow_payload`）后再算语义 hash；明确哪些字段算语义字段，并让 `commit` 的 NoChanges 与 `check_dirty` 使用同一个投影/比较函数；不要一边用完整 equality、一边只用 hash。
- 关键代码：
  ```python
  36:def compute_semantic_flow_id(flow: dict[str, Any]) -> str:
  38:    filtered = {
  39:        key: value
  40:        for key, value in flow.items()
  41:        if key not in {"metadata", "created_at", "updated_at", "author", "tags", "notes"}
  42:    }
  43:    return hashlib.sha256(canonical_json_bytes(filtered)).hexdigest()
  ```

## 8. 损坏历史 fail-open：坏 state 仍算 initialized，缺失 commit 静默截断列表

- 位置：`fnirs_flow/history/zip_json_store.py:61-71, 114-134`；`fnirs_flow/history/memory_store.py:82-89`
- 触发条件：`state.json` 为空/半截/字段错误（可能来自上一条的非原子写）；某个可达 commit 文件缺失或损坏；`list_commits` 传入不存在的 branch。
- 实际后果：
  - `is_initialized()` 只看 `state.json` 是否存在；内容坏掉时仍返回 True，`get_state` 抛 `JSONDecodeError`/`ValidationError`（不是 `HistoryError`），API 变成 500，且 `HistoryService.initialize()` 会因“已初始化”直接返回，无法自愈。
  - `list_commits` 对 `CommitNotFound` 直接 `break`（memory store 是 `commit is None: break`），静默返回被截断的历史；未知 branch 返回 `[]` 而不是 `BranchNotFound`。审计/UI 会误以为后续 commit 不存在。
- 最小修复：`is_initialized` 至少尝试解析并校验 `head`/`refs`，或把解析异常包装成 `HistoryCorrupt`；`list_commits` 对可达但缺失的 commit 抛 `HistoryCorrupt`（或返回明确的 truncated 标记），未知 branch 抛 `BranchNotFound`；`initialize` 遇到坏 state 走显式修复/拒绝流程。
- 关键代码：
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
- 复现：写半截 `{"head": {"mode": "branch"` 后 `is_initialized=True`、`get_state` 抛 `JSONDecodeError`；父 commit 缺失时 `list_commits("main")` 只返回 child。

## 9. schema_version 形同虚设，未知字段被静默丢弃

- 位置：`fnirs_flow/history/models.py:29-51, 75-80`；`fnirs_flow/history/zip_json_store.py:67-71, 76-80, 91-95`
- 触发条件：读取由未来版本写出的历史（`schema_version` 变化/字段改名），或历史文件字段拼写错误/缺失。Pydantic 默认 `extra="ignore"`，缺失字段用默认值。
- 实际后果：`HistoryState/DesignObject/DesignCommit` 的 `schema_version` 只是存储字段，store 从不校验支持版本；实测 `DesignCommit.model_validate({"schema_version":"2.0.0","parrents":[...]})` 得到 `parents=[]`、`design_object_id=""`，`HistoryState` 的 `schema_version="9.9.9"` 也照常加载。结果可能是父链被截断、对象引用丢失，而读取方认为数据有效；之后保存还会把降级后的结构写回，破坏向后兼容。
- 最小修复：读取时校验 state/object/commit 的 `schema_version` 是否在支持集合内，未知版本拒绝并抛 `HistoryCorrupt`；对已知版本显式迁移；至少让 unknown fields 触发错误（`extra="forbid"` 或 schema 校验），不要静默补默认值。
- 关键代码：
  ```python
  29:    schema_version: str = "1.0.0"
  ...
  42:    schema_version: str = "1.0.0"
  ...
  78:    schema_version: str = "1.0.0"
  ```

## 10. 迁移按 created_at 字符串排序：时区混用会得到错误父链，null/非字符串会中断迁移

- 位置：`fnirs_flow/history/migration.py:72-73, 108`
- 触发条件：legacy snapshot 的 `created_at` 含不同时区偏移（如 `+08:00` 与 `+00:00`），或为 `null`/数字/缺失。`project.json` 的 snapshots 来自外部 bundle，历史数据可能存在这类值。
- 实际后果：字符串排序不等于时间排序。实测 `A=10:00+08:00`（实际 02:00Z，较早）与 `B=03:00Z`（较晚）排序后 B 成为 parent、A 成为 tip，父链方向错误。`created_at=None` 若不参与排序比较会走到 `DesignCommit` 校验抛 `ValidationError`；多个混合类型会在 `sorted` 抛 `TypeError`。迁移中途失败时，前面 snapshot 的 object/commit 已写入但 state 未保存（见第 4 条），留下部分写入。
- 最小修复：把 `created_at` 解析成 aware `datetime`（处理 `Z`、缺失/null 时回退到输入顺序或 mtime），排序键用 `(parsed_datetime, original_index)`；单个 snapshot 的坏时间戳跳过并记 warning，而不是中断整个迁移。
- 关键代码：
  ```python
  73:    sorted_snaps = sorted(snapshots, key=lambda s: s.get("created_at", ""))
  ...
  108:        created_at = snap.get("created_at", datetime.now(timezone.utc).isoformat())
  ```

---

## 复现摘要（均用 `.venv/bin/python`，未跑 pytest）

| # | 复现结果 |
|---|---|
| 1 | 当前 `ProjectStore` snapshot 只含 `flow_atoms`；`migrate_snapshots_to_history` 返回 `imported=0, skipped=1, success=True`，无 `legacy/snapshots` |
| 2 | API 顺序迁移后 main 从当前 root 变成 legacy tip；第二次迁移 main 由 3 节点 flow 退回 2 节点 |
| 3 | 篡改 object 后 `get_object` 返回篡改内容，重算 ID 不等；`put_object` 不修复已有坏文件 |
| 4 | 两 store 句柄并发提交：main 只保留后写者，先写者 commit 不可达；双方均成功 |
| 5 | `_commit_path("../../../tmp/owned")` → `/private/tmp/owned.json`；服务读取到 workspace 外 JSON |
| 6 | 仅顶层 `settings` 变化：`hashes differ=True, changes=[]` |
| 7 | legacy vs canonical 同设计 hash 不同；仅 metadata 变化：`check_dirty=False`，`commit` 成功 |
| 8 | 半截 state：`is_initialized=True`，`get_state` 抛 `JSONDecodeError`；缺父 commit 时列表静默截断 |
| 9 | v2/拼错字段 commit 被解析为 `parents=[]`、`design_object_id=""`，未来 state 版本照常加载 |
| 10 | 混时区排序把较早 snapshot 放到 tip；`created_at=None` 触发 `ValidationError` |

## 排除项（检查后未作为缺陷上报）

- ZIP 解压炸弹/zip slip：history 层不直接解 zip；bundle 层有 10 MiB 总量、8 MiB 单文件、压缩比和路径校验。history 层的问题是上面的 ID 路径拼接，而不是解压本身。
- `compute_flow_diff` 的节点/边对齐按 id 与 composite key，行为与文档一致；重复/缺失 id 的崩溃属于损坏输入，严重度低于上述条目，未单列。
- `HistoryStore` 的 `list_commits` BFS 顺序在无 merge 的线性链上等价于逆序；merge 目前不支持，未单列。
