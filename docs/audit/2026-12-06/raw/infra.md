# fnirs-flow v1.3.0 基础设施/安全层只读审计报告

- 审计范围（逐行通读）：`infrastructure/project_bundle.py`、`concurrency.py`、`transaction.py`、`portability.py`、`uri.py`、`filesystem.py`、`project_data_roots.py`、`security/models.py`、`security/validation.py`、`fnirs_flow/filesystem.py`、`settings.py`
- 方法：静态审查 + 在 `.tmp/audit/` 内用 `.venv/bin/python` 构造最小复现（未跑 pytest，未改仓库，未联网）
- 结论：10 条真实缺陷。P0 2 条、P1 7 条、P2 1 条。`settings.py` 与本层 `filesystem.py` 兼容导出未发现真实缺陷；`infrastructure/filesystem.py` 仅有一个低危符号链接健壮性问题，未进前 10。

---

## P0-1 `project_id` 未做路径校验，可越出项目根目录（任意目录复制/删除风险）

**位置**
- `project_bundle.py:60-64`（`bundle_path`/`workspace_path` 直接拼接 id）
- `project_bundle.py:469`（staging = `.x{project_id}`）、`483-485`（先 rmtree workspace 再 replace）
- `project_bundle.py:614-617`（`save_from_staging` 对 `workspace_path(project_id)` 做 `rmtree`）
- `transaction.py:118-120`（staging 路径）、`149`（copytree 源）
- `concurrency.py:233`（锁文件 = `lock_dir/f"{project_id}.lock"`）

**关键代码**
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

**触发条件**
任何把外部输入当 `project_id` 传入这三处的调用。当前仓库就有一条未校验入口：`POST /api/dependencies/resolve?project_id=...`（`fnirs_flow/api/routers/dependencies.py:22-27`，`project_id` 是 **query 参数**，在 `with ProjectTransaction(...)` 前没有 `store.get`/`ensure_project_loaded` 检查）。默认未设置 `FNIRS_API_KEY` 时本机请求免鉴权（`api/middleware.py:116-137`），本机网页可发起跨站 POST。
实测 `project_id="../../outside"`：staging 被建到 `.staging` 之外、锁文件被建到 `.locks` 之外，并成功把 store 外的目录整棵 `copytree` 进 staging（`staged secret: True`）。
`project_id=".."` 时 `workspace_path()` 解析为 project store 根目录；`"../.."` 解析为 store 的上级。

**实际后果**
1. 任意可读目录被复制进服务端可写目录（磁盘耗尽；若目标目录包含 staging 自身，例如 `project_id="../.."`，`copytree` 的 dst 在 src 内，会递归复制自身 → 路径爆炸/磁盘耗尽，**疑似**，验证方法见下）。
2. 锁文件/staging/临时目录被创建到 store 之外；对 `project_id=".."` 走 `save_from_staging` 的提交路径时，第 615-617 行会 `rmtree` 整个 project store（bundle、workspace、versions 全删）。提交前需 staging 内存在 `project.json`，因此端到端触发是**疑似**；验证方法：在临时 base 手工构造 `base/.staging/x/project.json` 后调用 `ProjectBundleManager(base).save_from_staging("..", staging)`，观察 base 被删除（不要在生产目录做）。
3. `_extract_bundle` 的 `483-485` 有同样的 rmtree 语义。

**最小修复**
- 在 `ProjectBundleManager`、`ProjectLockRegistry`、`ProjectTransaction` 入口统一校验 id：`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` 且 ≠ "."/".."；或强制 `resolved.is_relative_to(base_dir.resolve())` 后再做 mkdir/rmtree/replace。
- `ProjectTransaction.__enter__` 要求 `ensure_project_loaded(project_id) is True` 之后才允许建 staging。
- 锁路径对 id 做编码/哈希（如 sha256(id)）。

---

## P0-2 `save()` 把“可丢弃 workspace”当唯一数据源，workspace 缺失/陈旧时静默丢失 outputs

**位置**
- `project_bundle.py:206-211`（只检查 `workspace/project.json` 存在）
- `project_bundle.py:245-274`（整棵 workspace 重新打包）
- 触发方 `application/project_use_cases.py:302-313`（`_persist` 先建 workspace 目录并写 project.json，再 `save`，全程不 `ensure_project_loaded`）

**关键代码**
```python
workspace = self.workspace_path(project_id)
metadata_path = workspace / "project.json"
if not metadata_path.is_file():
    raise ProjectBundleError(...)
...
for source in self._iter_bundle_files(workspace):
```

**触发条件**
`ProjectStore` 默认 lazy 加载（`project_use_cases.py:266-299`），`.workspaces/<id>` 被明确描述为“disposable working copies”，测试里也直接 `shutil.rmtree(tmp_path/".workspaces")`。此时任何只写元数据的保存路径都会走到 `save()`：
- `POST /api/projects/{id}/ai/draft-flow` → `save_draft()` → `_persist()`；
- `confirm-draft` / `discard-draft`、`update_state()`（如 relink 接口）、`commit_project()`。
这些调用只要求 `store.get(project_id) is not None`（仅 verify bundle，不解包）。

**实际后果（已复现）**
先在项目中写入 `outputs/derivatives/result.csv` 并提交，得到 bundle 3 个成员、revision=2；清空 `.workspaces`、新建 `ProjectStore`（模拟重启）后调用 `save_draft()`：
```
before: ['bundle_manifest.json', 'outputs/derivatives/result.csv', 'project.json']
save_draft -> True
after:  ['bundle_manifest.json', 'project.json']
rev: 2 -> 3   # 接口成功返回
```
outputs 被静默从 canonical bundle 中删除，只留在 `.versions/revision-00000002.fnirsflow`（受 retention 限制，约 5 次保存后可被 prune）。第二种同源场景：另一个进程已提交新 outputs，本进程用陈旧 workspace 再 `save()`，会把新文件整体回滚掉。

**最小修复**
- 解包时写 `.workspace_revision`（canonical manifest 的 revision + 内容摘要）；`save()`/`save_from_staging()` 拒绝 revision 不匹配的 workspace。
- `_persist()` 在写 project.json 前调用 `ensure_project_loaded()`，并获取跨进程写锁。
- 或对比 previous manifest，删除文件数超过 N / 丢失 `outputs/**` 时强制失败而非静默重打包。

---

## P1-3 跨进程锁 stale 接管存在 TOCTOU，release 会删掉后继持有者的锁

**位置**：`concurrency.py:149-155`（检查 stale 后直接 unlink）、`157-163`（release 无条件 unlink）、`180-194`（心跳线程遇 OSError 即退出；30s 心跳 vs 300s stale）

**关键代码**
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

**触发条件**
- A 持有锁时进程被挂起/休眠 >300s（心跳线程不运行）或 `os.utime` 失败导致心跳线程 break；B 判 stale 接管；A 恢复后 `release()` 删除 B 的锁文件；C 立即获得“独占”锁 → 两进程同时写。
- 或 A、B 同时判定旧锁 stale，A unlink 后 B 又 unlink 掉 A 刚创建的新锁（`stat` 与 `unlink` 之间无身份校验）。

**实际后果**
互斥失效，两个 `save_from_staging` 同时执行 `rmtree(workspace)` + `shutil.move` + `os.replace`：丢失其中一方的输出/元数据、workspace 与 bundle 不一致，属于静默数据损坏。

**最小修复**
- 锁文件写 `holder_id`；release 前重新读取并仅当 `holder_id` 匹配时才 unlink。
- stale 接管用 `os.rename(old, f"{path}.stale-{uuid}")` 原子抢占并校验重命名后内容/mtime。
- 最好改用 `fcntl.flock`/`msvcrt.locking` 等内核锁，心跳仅作辅助。

---

## P1-4 启动时 `recover_staging_directories` 无条件清空所有 staging，会删掉另一进程进行中的事务

**位置**：`transaction.py:33-51`；调用点 `project_use_cases.py:293-299`（`ProjectStore.__init__` 每次执行）

**关键代码**
```python
for entry in sorted(staging_root.iterdir()):
    if not entry.is_dir():
        continue
    try:
        shutil.rmtree(entry, ignore_errors=True)
        count += 1
    except OSError as exc:
```

**触发条件**
进程 A 正在 `ProjectTransaction`（compile/execute/flow_saved）中；进程 B（第二个 serve 实例、benchmark、脚本、测试）构造 `ProjectStore` → 启动清理把 A 的 `.staging/<project>-<txid>` 整个删除。

**实际后果**
A 的 `tx.commit()` 报 “Staging directory has no project.json”，或 `save_from_staging` 打包中途 `FileNotFoundError`（`_iter_bundle_files` 已 materialize 路径列表，open 时文件已消失），未提交的分析/编译结果直接丢失。`ignore_errors=True` 还使 `except OSError` 成为死代码、返回值 count 虚报成功。

**最小修复**
- staging 目录名带 owner（pid + 启动标识），启动时只删 `pid` 已死或超过阈值（如 24h）的目录；或删除前检查对应项目的跨进程锁是否被持有。
- 去掉 `ignore_errors=True`，失败时记录 warning 并修正计数。

---

## P1-5 bundle 的 manifest/header 只做 JSON 解析不做类型校验，畸形 bundle 以未捕获异常打崩整个项目库

**位置**：`project_bundle.py:139-151`（header 读取 project.json）、`349-360`（`files`/`revision`）、`731-791`（history state）、`397`（只捕获固定异常类型）

**关键代码**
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

**触发条件**
磁盘损坏/同步截断/外部工具修改，或未来版本误写入的 bundle，其 JSON 合法但结构错误：
- `project.json` 为 `[]`、manifest `files` 为 list、`revision` 为 `"x"`、`history/state.json` 的 `head.commit_id` 为 int。

**实际后果（已复现）**
- `read_bundle_header` → `AttributeError: 'list' object has no attribute 'get'`；`load_all`（`project_use_cases.py:290-291`）只捕获 `ProjectBundleError/JSONDecodeError/OSError` → **`ProjectStore.__init__` 直接抛异常，整个 API 无法启动**，而不是把单个项目标成 corrupt。
- `verify()` → `TypeError: unhashable type: 'dict'`（files 为 list）；`history/state.json` 的 int commit_id → `TypeError 'int' object is not subscriptable`。
- lazy 列表阶段 `revision: "x"` → `list_all()` 抛 `ValueError: invalid literal for int()`（`_project_read` 里 `int(manifest.get(...))`）。

**最小修复**
- 在 `read_bundle_header`/`verify` 内逐字段校验类型（manifest/project_metadata 为 dict，`files` 为 `dict[str, dict]`，`revision` 为 int，refs/head 为 dict），统一转 `ProjectBundleError`。
- 在 `load_all` 与 `_project_read` 的捕获元组中加入 `(TypeError, AttributeError, ValueError)`（注意 `ProjectBundleError` 是 ValueError 子类，建议先显式包一层）。

---

## P1-6 可移植性扫描把“无法解码/非法 JSON”当成绝对路径命中，导致正常文件阻塞保存/打开；且扫描发生在大小限制之前

**位置**：`portability.py:113-129`（返回 `["<not-valid-utf8>"]` / `["<invalid-json>"]`）、`project_bundle.py:695-699`（任何 finding 都 raise）、`project_bundle.py:700-707`（先扫描后查 8MiB）

**关键代码**
```python
try:
    text = content.decode("utf-8")
except (UnicodeDecodeError, ValueError):
    return ["<not-valid-utf8>"]
...
except json.JSONDecodeError:
    return ["<invalid-json>"]
```

**触发条件**
`outputs/` 或 `history/` 下任一 `.json/.jsonl/.csv/.txt` 不是严格 UTF-8 / 不是严格 JSON（用户导出文件、BOM、NDJSON、被截断的 json），或 `.csv/.txt` 超过 8MiB。

**实际后果（已复现）**
- `commit_project` / `save` 抛 `ProjectBundleError: Machine-local absolute path in outputs/derivatives/bad.json: <invalid-json>`——错误信息误导，且用户无法保存项目（分析结果全会卡在事务提交）。
- 已存在的项目在 `verify()`（`380-391`）时会因同样的文件被判为损坏，无法打开/restore。
- `find_absolute_path_records` 在检查 `member_size` 之前就 `read_text()` 整个文件，大 CSV/TXT 会先整体进内存（OOM/卡死），随后才因 >8MiB 被拒绝。

**最小修复**
- 把“不可读/不可解析”与“包含本机绝对路径”拆成不同结果（warning 或 skip），不要当作 fatal path finding；至少错误信息要区分。
- 先 `stat` 检查大小/后缀，再扫描；扫描按字节上限截断并流式判断。
- `.jsonl` 的坏行同样降级为 warning。

---

## P1-7 安全校验信任客户端自报的 `execution_trust_level`：自定义 atom 可伪装成 builtin，跳过 manifest/quarantine 检查

**位置**：`security/validation.py:16-18`；`flow/atoms.py:271`（默认值）；`validation/state.py:452-453`（builtin 直接返回）

**关键代码**
```python
for atom in flow.flow_atoms:
    risks.extend(validate_custom_node_safety(atom))
...
# validation/state.py
if node.execution_trust_level == ExecutableTrustLevel.BUILTIN_MANAGED:
    return risks
```

**触发条件**
flow 中的可执行 atom 声明 `"execution_trust_level": "builtin_managed"`（或省略该字段——`FlowAtom` 默认就是 `BUILTIN_MANAGED`），即使其 `origin=user_created`、`atom_type/operation` 是自定义实现。

**实际后果（已复现）**
同一个 atom（`origin=user_created`，`capability_manifest{network:true, shell:true}`）：
```
builtin_managed -> []                                   # 零风险
project_custom  -> fatal: safety-operation/network/shell
```
即 manifest 缺失、network/shell、外泄路径、imported_custom 的 quarantine 检查全部可被一个客户端字段绕过。实际是否执行到自定义代码取决于 operation 是否在本地 registry 中解析（**疑似**；验证方法：在本机 `~/.fnirsflow/atoms` 放一个 atom 并以该方式提交 flow，compile 后看 plan 的 `execution_trust_level` 是否为 builtin_managed，再执行观察日志）。其余门禁（`security_status`、package importer 的 quarantine 元数据）也来自可写 flow/包内容，不构成独立信任链。

**最小修复**
- 服务端重新推导信任级别：operation 不在内置 registry → 一律按 `project_custom/imported_custom` 校验，忽略 flow 自报值；`origin` 同理。
- 任何未声明 manifest 的非内置 atom 直接 fatal，不依赖 trust 字段。

---

## P1-8 URI bindings / project data roots 配置文件非原子写、异常结构未捕获，损坏后静默清空

**位置**：`uri.py:127-140`；`project_data_roots.py:18-33`（同构缺陷）

**关键代码**
```python
data = json.loads(self._bindings_file.read_text(encoding="utf-8"))
bindings = data.get("bindings", {})     # data 为 list 时 AttributeError，未捕获
...
self._bindings_file.write_text(          # 非原子：截断后直接写
    json.dumps({"version": "1.0.0", "bindings": self._bindings}, indent=2),
```

**触发条件**
- `uri_bindings.json` / `project_data_roots.json` 为合法 JSON 但顶层不是 object（`[]`、`"x"`），或
- 进程在 `write_text` 中途崩溃/断电，或两个进程（两个 serve 实例）同时 `bind/set`。

**实际后果（已复现）**
- 顶层为 `[]` 时 `ProjectStore.__init__` 抛 `AttributeError: 'list' object has no attribute 'get'`——服务无法启动。
- 写入中断产生截断 JSON 时，`_load` 捕获 `JSONDecodeError` 后把 `self._bindings/self._roots` 置空且不报警；下一次 `bind()/set()` 只写回新条目，**其他所有 dataset binding / 项目 data root 永久丢失**；两个进程并发时后者覆盖前者。

**最小修复**
- 写入改为同目录 `tmp + os.replace + fsync`（可复用 transaction 的模式）。
- `_load` 先校验 `isinstance(data, dict)` 且 `bindings/roots` 为 dict；解析失败时不要静默重置，保留原文件、报错或落 `.bak` 后只读。
- 与项目锁一致地串行化跨进程读写。

---

## P1-9 支持读取 schema 1.0.0 bundle，但保存时无条件按 1.1.0 规则打包，迁移时静默丢文件/永久无法保存

**位置**：`project_bundle.py:34`（支持 1.0.0）、`351-363` + `380-391`（1.0 跳过 trackable 与绝对路径校验）、`275-282`/`562-573`（始终写 1.1.0）、`692-694`（保存时无条件按 1.1 过滤）

**关键代码**
```python
if schema_version == BUNDLE_SCHEMA_VERSION and not is_trackable_bundle_path(PurePosixPath(name)):
    raise ProjectBundleError(...)
...
if not is_trackable_bundle_path(relative_posix):
    continue
```

**触发条件**
恢复/打开一个 1.0.0 bundle，其中包含 1.1.0 不收录的路径（如 `outputs/work/*.json`、`outputs/export/*`、根目录其他文件），或文本文件中含绝对路径；随后执行任意 `save()`。

**实际后果（已复现）**
1.0.0 bundle 含 `outputs/work/intermediate.json`：加载成功，但第一次 `save()` 后新 bundle 只剩 `project.json` + manifest（`schema_version` 变 1.1.0），文件被静默丢弃。
含绝对路径的 1.0 项目：`save()` 在 `_iter_bundle_files` 直接 `ProjectBundleError`，且没有迁移/清理入口，项目从此无法保存（只能手工修 bundle）。

**最小修复**
- 对 1.0.0 做显式一次性迁移：要么保留全部旧文件并在新 manifest 中标注 legacy 路径，要么在打开时给出可操作的迁移错误（列出不兼容文件）；不要“读得进、写不出/悄悄丢”。
- 或把 1.0 设为只读（禁止 save，提示导出/新建项目）。

---

## P2-10 `CapabilityManifest.checksum` 在 JSON schema 中存在、Pydantic 模型没有该字段，解析时被静默丢弃

**位置**：`security/models.py:7`（re-export）、`flow/atoms.py:175-183`（模型无 checksum）、`schemas/capability_manifest.schema.json` 与 `schemas/fnirs_flow.schema.json` 均声明 `checksum`

**关键代码**
```python
class CapabilityManifest(BaseModel):
    allowed_operations: list[str] = Field(default_factory=list)
    file_access: list[str] = Field(default_factory=list)
    network: bool = False
    shell: bool = False
    dependencies: list[str] = Field(default_factory=list)
```

**触发条件**
flow / 可执行 atom 的 `capability_manifest` 带 schema 合法的 `checksum`（“executable code 的 SHA256”）参与解析、回写或随 bundle 打包。

**实际后果（已复现）**
`CapabilityManifest(allowed_operations=["run"], checksum="sha256:...")` 的 `model_dump()` 只剩 5 个字段，`hasattr(..., "checksum")` 为 False；`FlowGraph.model_validate` 后该字段消失。即 schema 宣称的代码完整性哈希在模型往返中被静默截断，安全校验也从未消费它，可执行代码完整性没有实际约束（契约不一致 + 静默数据丢失）。

**最小修复**
- 在 `CapabilityManifest` 增加 `checksum: str = Field(default="", pattern=r"^(sha256:[0-9a-f]{64})?$")`，并在导入/信任自定义 atom 时校验 digest；若不打算实现，则从两个 schema 中删除该字段以免误导。

---

## 附：复现记录（均只写 `.tmp/audit/`）
- workspace 丢失导致丢文件：`save_draft` 后 bundle 从 `outputs/derivatives/result.csv` 变为仅 `project.json`，revision 2→3。
- 畸形 bundle：`verify` → `TypeError`，`load_all` → `AttributeError`，`list_all` → `ValueError`。
- `find_absolute_path_records`：`bad.json` → `<invalid-json>`，非 UTF-8 `notes.txt` → `<not-valid-utf8>`，均被 `commit_project` 当致命错误。
- `uri_bindings.json=[]`、`project_data_roots.json=[]` → `ProjectStore.__init__` AttributeError。
- 1.0.0 bundle 迁移：`outputs/work/intermediate.json` 在 save 后消失。
- `validate_security`：同一 atom `builtin_managed` 零风险 vs `project_custom` 3 个 fatal。
- 路径穿越：`ProjectTransaction(store, "../../outside")` 把 store 外目录复制进 staging，锁文件落到 `.locks` 之外。
- `CapabilityManifest(checksum=...)` 字段被丢弃。
