# fnirs-flow v1.3.0 — API routers 只读审计报告

审计对象：`fnirs_flow/api/routers/` 全部 14 个文件（ai, dependencies, diagnostics, discovery,
evidence_automation, execution, history, packages, progress, projects, recommendations,
registry, results, __init__），并结合 `api/app.py`、`api/router_dependencies.py`、
`application/project_use_cases.py`、`exporters/package_importer.py`、
`dependencies/environment_manager.py`、`evidence/*` 核对调用链。

约束遵守：未修改仓库任何非 `.tmp/` 文件；未执行 git 操作；未联网；未运行 pytest。
静态阅读 + 用 `.venv/bin/python`（`HOME=$PWD/.tmp/home`）做最小动态验证：
`ProjectStore` 临时目录实验、`httpx2.ASGITransport` 直连 `fnirs_flow.api.app`、
`ProgressBuffer` 行为模拟、`EnvironmentManager` 删除实验。

严重度排序，最多 10 条。每条给出：位置、触发条件、实际后果、最小修复、关键代码（≤5 行）。

---

## 1. [严重] `DELETE /api/dependency-environments/{id}` 路径穿越可删除任意目录

**位置**：`fnirs_flow/api/routers/dependencies.py:134-141`（下游
`fnirs_flow/dependencies/environment_manager.py:176-178`、`303-320`）

```python
@router.delete("/api/dependency-environments/{environment_id:path}")
parts = environment_id.split("/", 1)
if get_installation_orchestrator().remove_environment(parts[0], parts[1]):
```

**触发条件**：客户端请求
`DELETE /api/dependency-environments/..%2F..%2F<任意已存在目录>`。`{environment_id:path}`
使用 `.*` 正则并接收解码后的 `/`；handler 仅要求存在一个 `/`，把 `..` 当作
`profile_id`、把 `../<dir>` 当作 `environment_revision` 传给
`EnvironmentManager.remove_environment`。默认部署仅收 loopback，但任何本机进程、
DNS-rebinding 页面，或持有 `FNIRS_API_KEY` 的远程客户端都满足该条件。

**实际后果**：`get_environment_path` 直接 `cache_root / profile_id / revision` 拼接后
`shutil.rmtree(path)`，可删除 cache root 之外的任意已存在目录（用户数据丢失），
且返回 200 `{"status":"removed"}`。已动态验证：
- `httpx2` 调用该路由（`..%2F..%2Fvictim%2Fdata`）→ 200，handler 收到
  `('..', '../victim/data')`；
- `EnvironmentManager(cache_root=tmp).remove_environment("..", "../victim")` →
  `victim` 整个目录被删除，日志显示
  `Removed environment: .../backend-envs/../../victim`。

**最小修复**：对 `profile_id`/`environment_revision` 做白名单校验（如
`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`，拒绝 `.`、`..`），在
`EnvironmentManager.get_environment_path` 内 `resolve()` 后要求
`is_relative_to(self._cache_root.resolve())`，否则 422；`remove_environment` 只对
通过校验的路径执行 `rmtree`。

---

## 2. [高] SSE 进度流在环形缓冲截断后永久停止推送，并误发 `stream_closed`

**位置**：`fnirs_flow/api/routers/progress.py:69-93`（缓冲截断在 `34-48`）

```python
74  last_idx = len(initial_events)
80  events = buffer.events.get(project_id, [])
81  new_events = events[last_idx:]
82  last_idx = len(events)
92  yield f"data: {json.dumps({'type': 'stream_closed', 'reason': 'idle_timeout'})}\n\n"
```

**触发条件**：项目累计推送超过 `settings.progress_buffer_limit`（默认 1000）个进度事件后，
`ProgressBuffer.push` 用 `events[-limit:]` 截断列表；此时任意已连接/新连接的 SSE 客户端
游标 `last_idx` 等于当前长度（=limit）。之后每次 push 列表长度仍为 limit，
`events[last_idx:]` 永远为空。进度事件按 15 个 `_emit_progress` 调用点分散在每次
run/atom 上，且 buffer 按 project 累积、跨 attempt 不重置，长项目很容易达到 1000。

**实际后果**：执行仍在进行，但 `/progress` 不再发送任何新事件；600 个 idle tick（约
300 s）后发送 `stream_closed: idle_timeout` 并断开，前端把未完成任务显示为停滞/结束。
已用 3 条容量的 buffer 复现：连接时 `len=3`，随后 push 5 次，`new_events` 恒为 0。

**最小修复**：不要用列表长度做游标。利用已注入的 `sequence` 字段（必要时改为全局单调
count）记录每个 attempt 最后已发送的序号，按 `(attempt_id, sequence) > last_seen` 过滤；
或在截断时检测 `len(events) == limit` 并改为按事件 id 去重发送。删除/缩小
`idle_ticks >= 600` 的自动关闭，或只在明确无运行任务时关闭。

---

## 3. [中高] `import-package` 非事务写入，失败后留下半导入/只读项目

**位置**：`fnirs_flow/api/routers/packages.py:115-144`

```python
122 resolved_package_path = _resolve_package_path(package_path, project_id)
125 result = do_import(resolved_package_path, str(outdir), relink_data=..., ...)
127 imported_flow = load_flow_from_compiled_package(outdir / "compiled")
134 store.update_flow(project_id, imported_flow)
```

**触发条件**：zip 通过 `_validate_zip_for_import`（只校验路径/大小/符号链接/清单）但缺少
`compiled/flow.json` 或 `compiled/plan.json`，或其中 JSON 非法。`do_import` 会先直接向
**真实** workspace 的 `outputs/` 解压文件并写入 `import_metadata.json`（`read_only: true`），
之后 `load_flow_from_compiled_package` 才抛 `FileNotFoundError`/`JSONDecodeError`。

**实际后果**：接口返回 500（OSError 分支）或 400，但项目已被写入一半：旧 `compiled/`
被覆盖/混合、`import_metadata.json` 仍标记 `read_only`，且没有回滚；项目随后既不能正常
编辑（read-only）也可能无法执行（flow 未更新或与 compiled 不一致）。若期间有并发事务，
`update_flow` 的 `_persist` 还会因 `_active_transactions` 被跳过，造成文件与 flow 元数据不一致。

**最小修复**：先解压到临时目录，校验并成功加载 Flow/metadata 后，再通过
`ProjectTransaction` 原子替换 `outputs/`（失败即丢弃临时目录）；任何失败路径不得修改
现有项目。

---

## 4. [中高] `/api/ai/draft-flow` 在 async handler 中同步调用外部 provider，且超时无上限

**位置**：`fnirs_flow/api/routers/ai.py:97-111`（调用点 `58-62`；超时来源 `31-34`）

```python
58  generated = generate_openai_compatible_flow(...)   # urllib.request.urlopen(...)
98  async def generate_ai_draft_endpoint(body: GenerateAIDraftRequest) -> dict[str, Any]:
101     draft_inputs = _draft_generation_inputs(payload, ai_settings)
```

**触发条件**：请求 `ai_settings.mode="openai-compatible"` 且服务端已配置
`OPENAI_API_KEY`；`_sanitize_ai_settings` 原样接受客户端 `timeout_seconds`，
`_provider_config` 只做 `max(int(...), 1)`，无上限；provider 慢或客户端塞入超大超时。

**实际后果**：`generate_openai_compatible_flow` 内部是阻塞的 `urlopen`（默认 60 s，可被
客户端调大），运行在唯一 event loop 上（`cli.py` 用 `uvicorn.run(app, ...)` 单进程），
期间所有 API/SSE/健康检查被阻塞，形成廉价 DoS。项目变体还在检查项目是否存在之前就
发起付费外部调用（`ai.py:109` 调用、`115` 才 404）。

**最小修复**：改为 `await run_in_threadpool(_draft_generation_inputs, ...)`；把
`timeout_seconds` 限制在 1–120 s（服务端上限）；先校验 `project_id` 存在再调用 provider。

---

## 5. [中] `fork` 对不存在/未编译项目返回 500，并遗留空项目

**位置**：`fnirs_flow/api/routers/packages.py:147-167`

```python
152 source_dir = store.get_output_dir(project_id)
154 proj = store.create(fork_name or f"{project_id}_fork", ...)
156 result = fork_package(str(source_dir), str(fork_dir), unfork=True)
157 store.update_flow(proj.id, load_flow_from_compiled_package(fork_dir / "compiled"))
```

**触发条件**：`POST /api/projects/<不存在>/fork`，或 fork 一个没有 `compiled/` 的现有项目。
`store.get_output_dir` 不会报错（返回不存在的路径），`store.create` 先创建新项目，
随后 `shutil.copytree` 或 `load_flow_from_compiled_package` 抛 `FileNotFoundError`。

**实际后果**：OSError 分支返回 500 "File system error during fork"（应为 404/422）；
每次失败还留下一个新项目（`list_all` 可见，`flow={}`），反复重试会无界累积垃圾项目。
已用临时 `ProjectStore` 验证：失败 fork 后新项目仍在，异常为 `FileNotFoundError`。

**最小修复**：先校验源项目存在且 `compiled/plan.json` 可加载（404/409），fork 到临时目录，
成功后再创建/提交新项目；失败时删除已创建的项目。

---

## 6. [中] FlowVCS 历史接口把常规状态/不存在资源映射成 500

**位置**：`fnirs_flow/api/routers/history.py:43-47`（另见 `21-27`、`50-57`、
`119-127`、`130-138`）

```python
43 @router.get("/api/projects/{project_id}/history/commits", ...)
47     return _store().list_design_commits(project_id, branch, limit=limit, offset=offset)
24     commit_id = _store().initialize_design_history(project_id)
124    _store().delete_design_branch(project_id, name)
```

**触发条件**（均为普通客户端操作）：
- 项目存在但设计历史未初始化 → `list_commits`/`diff`/`checkout` 抛
  `HistoryNotInitialized`；`initialize`/`commit` 对不存在项目抛 `KeyError`；
- 删除当前分支 → `delete_branch` 抛 `ValueError`（不是 `BranchNotFound`）；
- `get_commit` 对未初始化历史也抛 `HistoryNotInitialized`。

**实际后果**：HTTP 500，客户端无法区分 "未初始化（409/可恢复）"、"项目不存在（404）"、
"分支非法（409/422）"。已通过 ASGI 请求验证：未初始化 `GET commits` → 500；
不存在项目 `POST initialize`/`POST commits` → 500；删除当前分支 → 500；初始化后再取
commits 才 200。

**最小修复**：所有 `/history/*` 入口先 `store.get(project_id)` 判存在 → 404；捕获
`HistoryNotInitialized` → 409（或 200 + 空历史）；捕获 `ValueError`（删当前分支）→ 409；
`CommitNotFound`/`BranchNotFound` → 404。

---

## 7. [中] 证据 admission 对未哈希化 JSON 值抛 TypeError，且阻断原因从不落库

**位置**：`fnirs_flow/api/routers/evidence_automation.py:309-353`

```python
326 if payload.get("admitted") in {True, "true", "1"}:
327     if payload.get("source_valid") is not True and payload.get("source_valid") not in {"true", "1"}:
342 if payload.get("withdrawn_or_corrected") in {True, "true", "1"}:
345     raise HTTPException(status_code=422, detail={"reason_code": "admission_blocked", ...})
```

**触发条件**：`POST /api/evidence/{id}/admission` 的 `payload` 是任意 JSON
（`EvidenceObjectWriteRequest.payload: dict[str, Any]`），包含
`{"admitted": []}`、`{"source_valid": []}` 或 `{"withdrawn_or_corrected": {}}` 等
list/dict 值时，`x in {True, "true", "1"}` 触发 `TypeError: unhashable type`。

**实际后果**：客户端输入导致 500 而非 422（已通过 HTTP 验证三种 payload 均为 500）。
另外 `blocking` 只会在进入 `admitted` 为真分支时非空，随后立即 raise，因此
`350-353` 的 `payload["admission_reason_codes"] = ...` 是死代码：被阻断的 admission
永远不会写入原因码，与注释"每次 admission 都持久化原因、便于修复队列"矛盾。

**最小修复**：用安全的布尔归一化函数（仅 `is True` 或 `isinstance(str)` 后比较，
其余 → 无效值），避免对任意 JSON 做 set 成员测试；阻断原因要么先持久化为
`admitted=false` 记录再返回 422，要么删除死代码并明确不落库。

---

## 8. [中] `discover-data` 把缺失本地目录上报为 500、把路径校验错误误标为 404

**位置**：`fnirs_flow/api/routers/discovery.py:144-161`

```python
144 except ValueError as exc:
145     raise api_error(404, "DATASET_NOT_FOUND", str(exc), ...)
153 except (OSError, KeyError, RuntimeError) as exc:
154     raise api_error(500, "DATA_DISCOVERY_FAILED", str(exc), ...)
```

**触发条件**：
- 项目已设置 data root，但目录被删除/改名，或 `data_path` 指向不存在的子目录 →
  `resolve_project_data_path` 抛 `FileNotFoundError`（属于 `OSError`）→ 500；
- `data_path` 为绝对路径、含 `..`、或项目未配置 data folder → 抛 `ValueError` →
  404 `DATASET_NOT_FOUND`（实际是请求校验错误 422）。

**实际后果**：缺失的本地资源被报成服务端故障；路径校验/配置错误被误报为"数据集不存在"，
前端无法给出正确引导（"选择已注册 dataset" vs "检查路径/配置"）。vendor processed-Hb
分支缺 4 个输入文件时同样落入 404（`discover_project_data` 的 `ValueError`）。

**最小修复**：单独捕获 `FileNotFoundError` → 404/422（如 `DATA_FOLDER_NOT_FOUND`）；
把 `normalize_project_relative_path` 的路径错误映射为 422 `INVALID_DATA_PATH`；404 仅保留给
真正的未知 dataset。

---

## 9. [中] AI draft 直接改写项目 Flow，绕过 ETag/If-Match 与写事务

**位置**：`fnirs_flow/api/routers/ai.py:105-123`（关键 `114-119`）

```python
114 store = _store()
115 if store.get(project_id) is None: raise HTTPException(404, ...)
117 store.save_draft(project_id, flow)
119 store.update_flow(project_id, flow)   # external 模式直接落盘，无版本条件
```

**触发条件**：`ai_settings.mode="openai-compatible"` 生成成功（`external=True`），
或同一项目同时有另一个客户端在 `PUT /flow`（该端点是版本化 + `ProjectTransaction`）。

**实际后果**：`update_flow` 直接覆盖 canonical flow，不校验 `If-Match`/`base_revision`，
也不获取跨进程写锁；并发保存时后写者静默覆盖先写者（lost update），且不会返回 409。
若此时另一个 `ProjectTransaction` 活跃，`update_flow` 的内存修改会被 `_persist` 跳过
（`project_use_cases.py:304-306`），却可能在无关事务 commit 时被一起写入，造成非预期的
Flow 版本。响应还宣称 `imported_to_flow: true`，与"需确认"语义冲突。

**最小修复**：与 `PUT /flow` 复用同一 `save_flow_versioned` + `If-Match`/`428`/`409`
路径；或 external 模式只写 `pending_draft`，不触碰 canonical flow，确认后再走版本化保存。

---

## 10. [低中] 证据读取接口每次请求全量 `materialize()`/重算哈希链，`lineage` 无分页

**位置**：`fnirs_flow/api/routers/evidence_automation.py:240-254`、
`584-593`、`654-665`；下游 `fnirs_flow/evidence/store.py:213-230`、`322-339`

```python
247 items = [item for item in _store().materialize() if item["object_type"] == ...]
657 events = [event for event in _store().events() if event.object_type.value == object_type ...]
```

**触发条件**：events.jsonl 持续增长后，调用 `/api/evidence/sources`、
`/claims/queue`、`/clusters`、`/syntheses`、`/{id}/admission`、`/{id}/appraisal`、
`/claims/{id}`、`/lineage/...` 中任意一个。`materialize()`/`events()` 每次都会重读整个
JSONL 并对每条事件重算 SHA-256 链，然后在 Python 层过滤/分页。

**实际后果**：`limit`/`offset` 不能降低 I/O 与 CPU（O(总事件数)/请求），append-only
日志使其单调恶化；`/lineage` 返回该对象全部事件、无 limit，响应和内存随版本增长。
并发/重复读取会放大 CPU 占用。

**最小修复**：在 `VersionedEvidenceStore` 维护按对象的最新版本索引或只追加的内存缓存
（写入时更新），GET 直接走索引；为 `/lineage` 加 `limit`/`offset` 或 tail 上限；
哈希链校验只在 snapshot/publish 时做，读取路径不做全量校验。

---

## 补充观察（未计入 10 条）

- **疑似**：`POST /api/evidence/snapshots/build` 的 `release_metrics` 路径要求
  `gate_attestation_sha256` 且必须在 `<store>/automated_evidence/gate_attestations/<sha>.json`
  存在（`evidence_automation.py:72-100`），但仓库内没有任何写入该文件的代码/端点；
  而不带 `release_metrics` 构建的 snapshot `release_gate_passed=False`。结合
  `SnapshotController.activate` 要求 gate passed（`evidence/snapshots.py:246-250`），
  纯 API 流程下 `activate` 永远 422。若 attestation 由外部发布流水线手工放置，请补充文档。
- **疑似**：`GET /api/local-folders`（`projects.py:78-102`）接受任意绝对路径并列出目录，
  不套用 `app.py:_resolve_allowed_local_file` 的 allowed roots；作为本地文件夹选择器合理，
  但以 `FNIRS_API_KEY` 暴露远程时构成服务器文件系统枚举面，建议限制到项目/配置根。

## 已核查未报的项（避免误报）

- 本仓库 routers 内没有任何 `UploadFile`/`File(...)`/`Form(...)` 端点；zip 导入有
  `package_policy.py` 的包/成员/压缩比/文件数上限 + `_validate_zip_path` + 拒绝符号链接，
  `package_path` 经 `_resolve_allowed_local_file` 的 allowed roots 校验。
- `PUT /flow` 的 ETag/If-Match：缺失 → 428、版本冲突 → 409（`FlowVersionConflictError`
  全局 handler），写事务有跨进程锁。
- `snapshot_id` 在 `_snapshot_path` 中经 `_SNAPSHOT_ID_RE` 校验；`lineage` 的 object_type
  仅用于等值过滤，无路径拼接。
- 证据写接口的 idempotency reserve/complete 能识别同 key 不同 payload（422）和并发
  in-progress（409）；`start_run` 也会比较 payload/provenance。
- 默认绑定 loopback + `FNIRS_API_KEY` 中间件；CORS 仅允许本地 origin。
