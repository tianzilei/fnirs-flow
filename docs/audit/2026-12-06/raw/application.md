# fnirs-flow v1.3.0 应用用例层只读审计

范围（全部逐行阅读）：`fnirs_flow/application/project_use_cases.py`（1815 行）、`models.py`、`project_service.py`、`errors.py`、`execution_use_cases.py`、`flow_use_cases.py`、`data_use_cases.py`、`package_use_cases.py`、`history_use_cases.py`、`ports/*.py`。

方法：静态审计 + 为验证关键结论，在 `.tmp/audit` 下用 `/Volumes/新加卷/fnirs-flow-dev/.venv-atoms/bin/python`（`HOME=$PWD/.tmp/home`）运行最小片段；未运行 pytest、未联网、未改动仓库文件；复现用 store 目录已清理。

共 10 条，按严重度排序。

---

## 1. [P0] 未 materialize 的项目被 `_persist()` 用 lazy header 覆盖 `project.json`，Flow/快照/state 从 bundle 中永久消失

**位置**：`project_use_cases.py:302-320`（写入 307-313、320），触发点 `:600-606`、`:608-618`。

**触发条件**：进程重启后 `ProjectStore.__init__` 走 `_load_all(lazy=True)`，`_projects[pid]` 只有 7 个 header 字段（无 flow/snapshots/state），`_materialized_projects` 为空。此时执行 `save_draft()`（API `POST /api/projects/{id}/ai/draft-flow` 只调用 `store.get()`，不会 materialize）或 `update_state()`（API `POST /relink-data`）→ `_persist` 把 `self._projects[pid]` 原样写入 workspace/project.json，再 `bundles.save`。

**实际后果**：bundle 的 `project.json` 被替换为 header（+ 新草稿/state），Flow、snapshots、recommendation_decisions 全部丢失；`_persist` 末尾还把 pid 加入 `_materialized_projects`，本进程此后 `get_flow` 返回 `{}`，`get_flow_state` 返回 `({}, "legacy")`，编译/执行按空 Flow 处理。

**复现**：`create → update_flow({"flow_id":"f1"}) → 新 ProjectStore(base) → save_draft(pid, {"flow_id":"draft"})` 后读取 bundle：`project.json` 键中已无 `flow`，`get_flow_state` 返回 `({}, 'legacy')`。

**最小修复**：`_persist` 开头 `if not self.ensure_project_loaded(project_id): raise ...`；并让 `save_draft`/`update_state`/`confirm_draft`/`save_recommendation_decision` 先 ensure，禁止把 lazy header 落盘。

**关键代码**
```python
311 temporary.write_text(json.dumps(self._projects[project_id], indent=2), encoding="utf-8")
312 temporary.replace(meta_file)
313 manifest = self._bundles.save(project_id, reason=reason)
320 self._materialized_projects.add(project_id)
```

---

## 2. [P1] 导入项目只读/隔离标记 fail-open：`get_import_metadata` 缺失或坏 JSON 一律返回 `{}`，且在 materialize 之前被调用

**位置**：`project_use_cases.py:151-164`、`:219-237`；调用顺序见 `fnirs_flow/api/routers/projects.py:155,188`（先 `assert_project_editable`，后 `save_flow_versioned` / compile 才 materialize）。

**触发条件**：只把 `.fnirsflow` bundle 复制到新机器（不含 `.workspaces`）、`.workspaces` 被清理，或 `outputs/import_metadata.json` 被截断/损坏；`PUT /flow`、`POST /compile` 先调用 `assert_project_editable`，读取不到 metadata → `read_only=False` 放行。随后 `ProjectTransaction.__enter__` 才 `ensure_project_loaded`（bundle 内实际 `read_only=true`），但不再复查。

**实际后果**：导入的只读项目可被编辑/编译，绕过“必须 fork”的完整性边界；`_assert_compiled_plan_current` 对 read-only 直接 return（`:229-231`），quarantine 列表在 metadata 损坏时也被当作空。实测：bundle 内 `outputs/import_metadata.json` 为 `{"read_only": true, ...}`，清空 `.workspaces` 后 `assert_project_editable` 不抛异常。

**最小修复**：读取前 `ensure_project_loaded`；缺失/不可读时 fail closed（抛 `ProjectBundleError` 或按只读处理）；并把校验下沉到 `update_flow`/`confirm_draft`/`restore_bundle_revision`，避免只能靠路由层。

**关键代码**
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

## 3. [P1] `restore_bundle_revision` 在事务提交前替换内存 metadata，提交失败无回滚，后续写盘把旧 Flow 当新版本提交

**位置**：`project_use_cases.py:716-732`。

**触发条件**：`tx.commit()` 抛异常（bundle 超过 10 MiB、磁盘满/权限、`save_from_staging` 失败等）。

**实际后果**：内存中的 `_projects[pid]` 已被替换为被恢复 revision 的旧 metadata（旧 flow、新 flow_version），而 canonical bundle 仍是当前版本。之后任意一次 `_persist`（下一次 validate/update_state/设计提交等）会把旧 Flow 作为新 revision 落盘，当前 Flow 静默回滚；期间 `get_flow` 与 `get_flow_state` 给出互相矛盾的数据。实测（monkeypatch `save_from_staging` 抛错）：异常后内存 flow 为 revision 1 的 `{}`，bundle flow 仍是 `F2`。

**最小修复**：进入事务前保存 `previous = self._projects[project_id]`，`except` 中恢复（对照 `save_flow_versioned:589-597`）；或先提交、成功后再替换内存。

**关键代码**
```python
727 if meta_path.exists():
728     self._projects[project_id] = json.loads(meta_path.read_text(encoding="utf-8"))
729     self._projects[project_id]["flow_version"] = uuid.uuid4().hex
730 tx.commit()
```

---

## 4. [P1] 设计历史分支创建/删除不持久化，重启或 workspace 重建即丢失；且绕过项目事务与写锁

**位置**：`project_use_cases.py:868-877`（对照 `commit_design:861-866` 有 `_persist`）。

**触发条件**：`POST /history/branches` 或 `DELETE .../branches/{name}` 成功后，未发生其它会 `_persist` 的写；随后重启、或 `ensure_project_loaded` 的 `extract_verified` 用 bundle 替换 workspace；或并发 `ProjectTransaction` 的 workspace swap 发生在 branch 写入之前。

**实际后果**：分支 ref 只存在于 `<workspace>/.history`，API 已返回成功，但重启/重建后消失。实测：`initialize → create_design_branch("feature-x")` 后删除 `.workspaces` 并新建 store，`list_design_branches` 只剩 `["main"]`。

**最小修复**：分支操作包进 `ProjectTransaction`（带 `expected_head_commit_id`），或至少成功后 `_persist(project_id, reason="design_branch_created/deleted")` 并持锁。

**关键代码**
```python
870 svc = self._history_service(project_id)
871 branch = svc.create_branch(name, from_commit_id)
872 return branch.model_dump()
```

---

## 5. [P1] 写路径未统一加锁：`_persist` 固定临时文件 + `bundles.save` 读改写，并发请求 500 且丢 revision/更新

**位置**：`project_use_cases.py:302-320`（310-313 固定 `.project.json.tmp`）；未持 `self._lock` 就调用 `_persist` 的公开方法：`:850`、`:865`、`:893`、`:943`。

**触发条件**：两个并发请求（如 `POST /history/commits` 直接在事件循环执行同步 store 方法，配合线程池中的 `PUT /validate`、`/relink-data`）同时进入 `_persist`；或跨 worker（`:569-570` 注释与 `CrossProcessLock` 已假定多 worker/多进程）。

**实际后果**：两个线程同时写同一个 `.project.json.tmp`，一个 `replace` 后另一个 `replace` 报 `FileNotFoundError`（500）；`bundles.save` 都是“先读当前 revision 再写 revision+1”，并发时互相覆盖，设计提交/验证 state 在 bundle 中静默丢失。实测 8 线程 × 15 次 `_persist`：7 次 `FileNotFoundError`，bundle revision 只到 17（共 120 次写）。另外事务活跃时 `_persist` 在 `:304-306` 直接 return，另一请求可拿到 200 但写入只留在内存，事务回滚即丢。

**最小修复**：`_persist` 内部 `with self._lock`；临时文件名用 `mkstemp` 唯一化；bundle 写入在跨进程写锁内重新读取 revision；设计历史方法改用 `ProjectTransaction`。

**关键代码**
```python
310 temporary = proj_dir / ".project.json.tmp"
311 temporary.write_text(json.dumps(self._projects[project_id], indent=2), encoding="utf-8")
312 temporary.replace(meta_file)
313 manifest = self._bundles.save(project_id, reason=reason)
```

---

## 6. [P2] `get_output_dir` 把事务中的 staging 暴露给所有请求，export/status/dry-run 读甚至写未提交状态

**位置**：`project_use_cases.py:750-754`；export 使用 `:1714`、`:1800-1803`；status `:1646`。

**触发条件**：执行任务持有一个可运行数分钟的 `ProjectTransaction`（`api/jobs.py` 用事务包裹 runner），另一个请求并发 `GET /status`、`POST /export-package`、`POST /dry-run`。

**实际后果**：`get_output_dir` 只按 `project_id` 查找 `_active_transactions`，任何线程都能拿到 staging；读取方把未提交的 plan/manifest 当作已提交（status 短暂显示 compiled）；export 把 zip 写进 `staging/outputs/export` 并返回路径，若执行事务取消/失败回滚，API 已 200 的 `package_path` 被删除（悬空）；若事务提交，export 产物又被意外纳入 bundle。

**最小修复**：`get_output_dir` 只返回 committed workspace；事务内调用者显式使用 `tx.output_dir`（或 thread-local/ContextVar 的 tx）；读取型用例不读 staging。

**关键代码**
```python
750 def get_output_dir(self, project_id: str) -> Path:
751     tx = self._active_transactions.get(project_id)
752     if tx is not None:
753         return tx.output_dir
754     return self._bundles.workspace_path(project_id) / "outputs"
```

---

## 7. [P2] 读取型用例未 materialize 就查 workspace 输出，bundle 里有产物却返回 None → 假 409/404

**位置**：`project_use_cases.py:1029-1037`（compile）、`:1199-1206`（discover）、`:1710-1717`（export）。

**触发条件**：重启后 `.workspaces` 不存在/被清理（例如只复制 `.fnirsflow` bundle 到新环境），客户端直接 `GET /compile`、`GET /discover-data`、`POST /export-package`，没有先 `GET /flow` 触发加载。

**实际后果**：产物明明在 bundle（`outputs/compiled/plan.json` 等），接口却返回 409 `PLAN_NOT_COMPILED` / `DATA_NOT_DISCOVERED`，与 `/status`（内部 `get_flow` 已 materialize，报 `compiled=true`）自相矛盾。实测：新 store 未加载时 `load_project_compile_result → None`、`export_project_package → None`；`ensure_project_loaded` 后同一函数返回 `flow_id='f1'`。

**最小修复**：这些函数开头 `store.ensure_project_loaded(project_id)`（或从 bundle manifest 枚举，不依赖 workspace）。

**关键代码**
```python
1036 if not plan_path.exists() or not dag_path.exists():
1037     return None
```

---

## 8. [P2] `_recover_staging` 启动时删除 `.staging` 下所有目录，包括其它进程正在执行的事务

**位置**：`project_use_cases.py:293-300`，实现见 `infrastructure/transaction.py:recover_staging_directories`。

**触发条件**：多实例/CLI 与服务并存时，其中一个进程启动 `ProjectStore`；另一个进程正处在 compile/import/restore 事务中。

**实际后果**：活动事务的 staging 被删除；该事务 `tx.commit()` 报“No staging directory to commit”（500），整次编译/导入/恢复的工作丢失；若删除发生在 commit 读写之间，失败位置取决于时序。

**最小修复**：staging 目录名带 pid/owner 信息；恢复时跳过被跨进程锁持有或 mtime 很新的目录，只在确认无锁时清理。

**关键代码**
```python
297 staging_root = self._base_dir / ".staging"
298 count = recover_staging_directories(staging_root)
```

---

## 9. [P2，竞态] `create_snapshot` 的 revision/snapshot_id 在锁外计算，并发下产生重复 ID / 错误 revision

**位置**：`project_use_cases.py:762-777`。

**触发条件**：同一项目的两个执行任务并发（`job_workers=2`）或执行与手动 `POST /snapshots` 并发；两个线程在加锁前读到相同的 revision 与 snapshots 长度。

**实际后果**：两个快照得到同一 `snapshot_id`（如 `snap-3-1`）；export 按 snapshot_id 选择时命中错误快照；快照记录的 revision 可能已过期；异常回滚分支（`:781-783`）可能 pop 到另一个线程刚追加的快照。

**最小修复**：在 `with self._lock` 内读取 revision、生成 ID（uuid/单调计数）、追加；`flow` 先深拷贝。

**关键代码**
```python
762 revision = int(self._projects[project_id].get("revision", 0))
763 snapshot_id = f"snap-{revision}-{len(self._projects[project_id]['snapshots']) + 1}"
776 with self._lock:
777     self._projects[project_id]["snapshots"].append(snapshot.model_dump())
```

---

## 10. [P3] 端口契约与实现漂移

**位置**：`ports/project_repository.py:10` vs `project_use_cases.py:509-511`；`ports/history_repository.py:9` vs `project_use_cases.py:734`；`project_service.py:22`（`store: Any`）；`ports/bundle_repository.py:10`、`ports/execution_gateway.py:9` 在仓库中没有实现（仅 `tests/test_application_ports.py` 的 Memory 实现）。

**触发条件/后果**：按协议编写的适配器把 `get()` 当 dict 使用（`repo.get(pid)["name"]`）会 `TypeError`；`HistoryRepository.list_history` 与实现方法 `get_version_history` 名字不匹配，无法替换/做测试替身；`ProjectApplicationService` 用 `Any` 使该不一致逃过类型检查；`application/__init__.py` 仍导出这些端口，给出错误的可替换性预期。

**最小修复**：把协议返回类型/方法名对齐真实 store（或增加 mapping adapter）；`ProjectApplicationService.store` 标注为 `ProjectRepository`；删除无实现端口或补适配层。

**关键代码**
```python
10 def get(self, project_id: str) -> dict[str, Any] | None: ...   # ports/project_repository.py
509 def get(self, project_id: str) -> ProjectRead | None:        # project_use_cases.py
```

---

### 备注
- 第 1、2、3、4、5、7 条均有可执行复现；第 6、8、9、10 条为代码级推断（第 9 条为窄竞态窗口，已标注）。
- 未报告纯风格问题；未修改仓库文件。
