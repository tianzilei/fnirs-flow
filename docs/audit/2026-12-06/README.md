# fnirs-flow Python 主包审计报告

- 日期：2026-12-06
- 范围：`fnirs_flow/`（271 个 Python 文件，约 57k 行）及其测试、打包与 API 契约
- 分支：`audit/python-package`（基于 `feat/per-record-windows-channel-identity`），已于 2026-12-06 fast-forward 合并到 `main`（`27da2be`）
- 结论：修复 11 类已复核缺陷（其中 5 类安全问题/数据丢失），静态检查与测试全部通过；剩余问题按子系统列在「未修复清单」，多数需要产品决策或较大重构。

## 1. 方法与验证基线

审计分三条线并行：

1. **机器基线**：ruff、mypy、vulture、bandit、全量 pytest，先拿到"当前到底哪些是坏的"。
2. **逐行人工审计**：按子系统切分 14 个审计单元，完整阅读源码，要求每条发现给出 `文件:行号`、触发条件、后果、最小修复和复现证据。
3. **复核与修复**：对高严重度发现逐条回到源码验证，用最小脚本复现，再写回归测试并提交；未复核的条目标注「待复核」，不与已确认项混排。

验证环境使用外置盘已有的开发环境（Python 3.12.14、MNE 1.12.1、mne-nirs 0.7.3、NumPy 1.26.4、FastAPI 0.148.0），无需重新安装：

```bash
HOME=$PWD/.tmp/home MPLCONFIGDIR=$PWD/.tmp/mpl \
  /Volumes/新加卷/fnirs-flow-dev/.venv-atoms/bin/python -m pytest -q
```

最终结果：

| 检查 | 结果 |
|---|---|
| pytest（全量，无 deselect） | **1779 passed, 6 skipped** |
| `ruff check fnirs_flow` | **0 error**（审计前 2 个） |
| `mypy fnirs_flow` | **0 error, 271 files**（审计前 5 个） |
| vulture（80% 置信度） | 仅剩 `__exit__` 参数等误报 |
| bandit | 无高/中危代码问题；subprocess 调用均为固定参数 |

此前被排除的两个 discovery 用例已改为使用本地 BIDS-NIRS-Tapping 样本：`FNIRS_SAMPLE_DATA_ROOT`（默认 `/Volumes/新加卷/fnirs-flow-dev/Sample`）下的 `BIDS-NIRS-Tapping-master`，样本缺失时自动 skip，不再依赖 MNE 数据集下载（`22af59b`）。当前全量测试无 deselect。

## 2. 已修复缺陷

所有修复都有回归测试，未修改既有断言。

| # | 级别 | 位置 | 问题 | 修复 commit |
|---|---|---|---|---|
| 1 | **P0 安全** | `dependencies/environment_manager.py`、`api/routers/dependencies.py` | `DELETE /api/dependency-environments/{id}` 将调用方传入的 profile/revision 直接拼路径，`..%2F..%2F<dir>` 可 `rmtree` 缓存根之外的任意目录 | `60a7afd` |
| 2 | **P0 安全** | `history/zip_json_store.py` | object/commit ID 直接拼入路径，`../state` 可读写 history 目录之外；state 写入非原子 | `a064aaa` |
| 3 | **P0 安全** | `execution/processed_hb_outputs.py` | 导入包 manifest 里的 `record_id`/`model_id` 含 `../` 时，衍生产物写到 derivatives 之外，返回的相对路径仍看似合法 | `a35f511` |
| 4 | **P0 安全** | `infrastructure/project_bundle.py`、`infrastructure/transaction.py`、`api/routers/dependencies.py` | `POST /api/dependencies/resolve?project_id=../../outside` 在存在性检查前就创建事务，staging/lock/workspace 路径逃逸出项目库 | `e3d0560` |
| 5 | **P1 功能** | `execution/scientific_handlers.py` | PCA/ICA 返回成分分数而非回投影信号（`n_components<channels` 时形状改变）；eta² 公式与分组无关且常量输入得 NaN；BF₁₀ 恒为 `n^-0.5`；RLS/Kalman 用 `np.empty_like` 且不校验参考长度；bootstrap 每次重设 `default_rng(0)` 导致零宽 CI；`power_analysis` 复用了这个假 CI | `3c2e60b` |
| 6 | **P1 统计** | `execution/result_outputs.py` | 被试间方差为 0 时 `ttest_1samp` 产生 `p=0.0` 和零宽 CI，零方差组被当成"最显著"结果写进 group summary | `3c2e60b` |
| 7 | **P1 安全/部署** | `api/middleware.py`、`api/routers/progress.py` | 设置 `FNIRS_API_KEY` 后静态 WebUI 资源全部 401（浏览器无法附带自定义头）；非 ASCII API key 头触发 `TypeError` 500；SSE 用列表下标做游标，buffered 截断后永久停止推送 | `3d4473a` |
| 8 | **P1 打包** | `exporters/package_verifier.py` | 必需文件只在 manifest 中查、不在 zip 成员中查：manifest 声明 `plan.json` 但归档缺失时 `valid=True` | `fab34bb` |
| 9 | **P1 数值** | `adapters/mne_nirs_preprocessing.py` | SNR 用 `(b, a)` + `filtfilt`，fs≥25 Hz 时数值失稳，SNR 达数百 dB 或 `-inf`，坏道判定失效 | `dc40e76` |
| 10 | **P1 依赖** | `dependencies/resolver.py` | `==1.9.*` 被 `int("*")` 解析失败并 fail-closed，Cedalion profile 的所有依赖恒为 `INCOMPATIBLE_VERSION` | `7ce7d37` |
| 11 | **P0 数据丢失** | `application/project_use_cases.py` | 重启后项目只加载了 7 字段 header，`save_draft`/`update_state`/`confirm_draft`/`discard_draft` 把 header 写回 `project.json`，Flow/快照/state 永久丢失 | `e1d7631` |
| 12 | **P1 功能** | `registry/node_templates.py` | `ALL_NODE_TEMPLATES` 重建只收集模块级对象，`PROCESSED_HB_V130_TEMPLATES` 里的 10 个 v1.3.0 模板被整体丢弃，UI 不可见、引用即失败 | `0971cf0` |
| 13 | 质量 | `acquisition/signals.py`、`cli.py` 等 | ruff 2 项、mypy 5 项；开发专用 CLI 命令用静态导入不存在的模块，导致 mypy 报错 | `176881f`、`30a157d` |

### 复现要点

- 路径穿越三项均用真实 API/存储调用复现：目标目录在 workspace 外创建/删除，且接口返回 200。
- scientific handlers 用 NumPy 片段复现：6×60 数据 `n_components=2` 旧实现返回 `(2,60)`；`[-1,1,-1,1]` 与 `[5,5.5,6,6.5]` 的 BF₁₀ 分别为 0.5 与 0.5（旧实现与数据无关）。
- SSE：buffer limit=3 推 5 条事件后，旧游标 `last_idx=len=3`，再推第 6 条仍返回空。
- 包校验：只含 `manifest.json`、manifest 里声明 `plan.json` 的 zip，旧 `verify_package` 返回 `valid=True`。

## 3. 未修复清单（首轮原始清单）

以下条目已定位但未在首轮修改，按"复核状态"标注；第二轮已修复的条目见 §6，状态以 §5 为准。详细复现与代码引用见 `raw/<subsystem>.md`。

### 基础设施 / 持久化（`raw/infra.md`、`raw/history.md`）

- **P0 数据丢失（已修复）**：`save()` 现在用 `.workspace_state.json` 标记判断 workspace 是否完整，缺失时先从现有 bundle 恢复成员、再写回新 metadata（`dc6f358`）。
- **P0 数据丢失（已复核）**：`ProjectStore.__init__` 的 `_recover_staging` 无条件删除 `.staging/*`，第二个进程启动会删掉活动事务的 staging（API 与 CLI 并发时）。
- **P1 并发（已复核）**：跨进程锁 stale 判定与 unlink 之间存在 TOCTOU，release 无条件 unlink，可能删掉后继持有者的锁。
- **P1 健壮性（已复核）**：`project.json` 为 `[]`、`files` 为 list、`revision="x"` 等畸形 manifest 以 `AttributeError/TypeError` 打崩 `ProjectStore` 构造。
- **P1（已复核，部分修复）**：history 迁移的 `flow_atoms` 支持与 `main/HEAD` 回退已修（`5ddce4d`）；object/commit 的哈希在 put 与 get 两侧都会校验（`d79cd3b`、`14543a1`）；`state.json` 已改为 CAS（`a507b20`）；legacy 与 canonical 的 semantic hash 已在计算前统一 normalize（`e94caa6`）。
- **P1（待复核）**：bundle 1.0 schema 迁移在首次 save 时静默丢弃 1.0 允许的文件。
- **P2（已复核）**：URI bindings/data roots 写入非原子，损坏后 `_load` 静默清空。

### API（`raw/api-core.md`、`raw/api-routers.md`）

- **P0 已修复**：dependency environment 删除穿越（见上）。
- **P1（已复核）**：`lifespan` 启动时触发 staging 清理，与 CLI 并发会删活动事务（同 infra）。
- **P1（已复核）**：job cancel 落在 `tx.commit()` 窗口时，输出已提交但状态标 `cancelled`；`ExecutionJobManager` 从不 shutdown，线程非 daemon。
- **P1（已修复）**：`import_package` 现在在隐藏 staging 目录完成解压/链接/隔离/元数据，成功后才原子替换（或合并）目标目录，失败清理 staging（`4a5c9b1`）；配合此前的 JSON 预校验，半导入目录问题已消除。
- **P1（已修复）**：AI provider 调用已移入线程池、未知项目在调用前 404、timeout 限 1–120s（`f59aff3`）；外部生成结果通过 `save_ai_draft` 在乐观 revision 校验下写入，冲突返回 409 并保留 draft（`aab6303`）。
- **P2（已复核）**：多个常规错误路径返回 500（history 未初始化/删除当前分支、admission 非标量值、discover 路径错误状态码错位、fork 不存在项目）。
- **P2（已修复）**：`static` catch-all 对未知 `/api/*` 返回 JSON 404（`66ef56a`）；SVG sanitizer 已处理斜杠前缀事件处理器、未闭合标签与危险 URL（`dc10879`）。
- **P2（待复核）**：无 API key 时 `client=None`（如 `--uds`）被视为本机，且无 Host 校验，存在 DNS rebinding 风险。

### 执行引擎（`raw/exec-core.md`、`raw/exec-handlers.md`）

- **P1（已复核）**：`--no-continue-on-failure` 不停止后续 run；进程池取消不终止在跑 worker；`project` scope 原子（如 `package_export`）被静默跳过。
- **P1（已复核）**：`group_executor` 白名单拒绝已注册的 `combat_harmonization` 等 group 原子；group design/GLM 失败被吞，CLI 仍返回 0。
- **P1（已复核）**：`processed_hb_pipeline` 窗口/通道映射附属分支失败时 `continue`，把记录整个排除出主 GLM，与其注释 "do not alter model eligibility" 相反。
- **P1（已复核）**：manifest 路径解析允许绝对路径与 `..`，且 basename 兜底会把缺失文件静默绑到另一文件。
- **P1（已复核）**：`artifact_writer` 只检查顶层 `float` NaN，嵌套 NaN 写出非法 JSON；失败 run 留部分产物。
- **P2（已复核）**：legacy/空 DAG 触发 `RecursionError`；group 参数 `TypeError` 可中止整个 execution；复用 outdir 会把上一 attempt 的 group 产物登记为本轮 artifact。
- **P2（已复核）**：`alff_falff` 实际是 `detrend`；`block_average`/`artifact_detection` 是占位实现但标记 completed。

### 适配器（`raw/adapters-io.md`、`raw/adapters-mne.md`）

- **P1（已复核）**：MNE 适配器 `noise_model="ar1"` 只记录不生效，始终 OLS（AR(1) 数据上 t 从 5.26 虚高到 12.26）。
- **P1（已复核）**：Homer3 导出参数名未映射（`h_freq` 不被 Homer3 读取）；`.cfg` 位置参数整段丢失；AnalyzIR 数值正则截断科学计数（`1e-3`→1.0）。
- **P1（已复核）**：`processed_hb_mne_bridge` 用 `count×n` 广播矩阵算最近时间点，20 min@10 Hz 峰值约 2.3 GB。
- **P1（已复核）**：CBSI 公式符号错误，功能信号被放进 HbR；`detect_bad_channels` 内部固定 fs=10。
- **P2（已复核）**：定位投影同名输出互相覆盖；vendor HbT 非有限值绕过 QC；R 脚本未转义；Haemoglobin hash 只取首尾各 100 个样本。
- **P2（待复核）**：多 recording SNIRF 的 `recording_index` 无法传入 Cedalion 适配器。

### 导出 / 注册表 / 依赖

- **P1（已复核）**：manifest 自报 `size_policy` 可把 10 MiB 默认上限抬到 8 GiB；`plan.json` 与 `./plan.json` 别名可绕过重复检测。
- **P1（已复核）**：导入的 quarantine 只从 `plan.json` 派生，`execution_dag.json`/`flow.json` 中的 custom atom 不被隔离。
- **P1（已复核）**：`package_exporter` 不校验 `MAX_PACKAGE_FILES`/压缩比，且直接 `ZipFile(path,"w")` 截断旧包，失败留下半包。
- **P1（已复核）**：`scenarios.py` 把 `required_node_types` 当 `atom_type` 用，合法 draft 产生 7 条假阳性；6 个场景只有 2 个能生成。
- **P2（已复核）**：`combat_diagnostics` 协变量/site 只回显不校验，缺 site 被计为 `unknown` 站点并通过 readiness；`evidence_config` 默认 preset ID 与 JSON key 不一致导致静默回退；方法原子 `combat_harmonization` 模板 `atom_type` 误写为 `short_channel_regression`。
- **P1（已复核）**：本地 `.py` 原子语法错误或 `metadata` 非 mapping 会让 `refresh_method_atom_templates` 抛异常，API lifespan 启动失败。
- **P1（已复核）**：场景校验拿模板 ID 与 `atom_type` 比较，合法 task draft 产生 7 条 high 假阳性；ML 泄漏校验 `atom_type == "ml_model"` 永不触发。
- **P2（已复核）**：单个坏本地原子会丢弃全部本地原子并保留旧缓存；本地原子与内建同 operation 时被合并后 ID 消失；包内 `method_atoms.csv` 缺失时静默返回空库。
- **P2（已修复）**：`inclusion_audit` 缺失计数（`fd40af3`）与 evidence 事件日志重复解析/哈希（`6ebc530`）均已处理。

## 4. 测试与工程化改动

新增回归测试（33 个文件，全部通过）：

| 文件 | 覆盖 |
|---|---|
| `tests/test_dependency_environment_paths.py` | profile/revision 穿越、API 400 |
| `tests/test_history_store_paths.py` | object/commit ID 穿越、原子写 |
| `tests/test_processed_hb_output_paths.py` | record/model ID 穿越 |
| `tests/test_project_id_validation.py` | project_id 校验、resolve 422/404 |
| `tests/test_api_key_middleware.py` | 静态资源免 key、API 需 key、非 ASCII key |
| `tests/test_progress_cursor.py` | buffer 截断后的 SSE 游标 |
| `tests/test_scientific_correctness.py` | PCA/ICA、eta²、BF、RLS、bootstrap、零方差 |
| `tests/test_package_verifier_members.py` | manifest 声明但归档缺失 |
| `tests/test_mne_preprocessing_snr.py` | 高采样率 SNR 数值稳定性 |
| `tests/test_dependency_version_specifiers.py` | `==1.9.*` 等通配符 |
| `tests/test_project_lazy_persistence.py` | 重启后 draft/state 不丢 Flow |
| `tests/test_node_template_registry.py` | v1.3.0 模板未丢失、ID 唯一 |
| `tests/test_project_persistence_hardening.py` | staging 活锁保护、restore 回滚、分支持久化 |
| `tests/test_execution_continue_on_failure.py` | no-continue 停止调度、run_id 校验、group 递归 |
| `tests/test_processed_hb_artifact_resolution.py` | manifest 路径约束与 basename 回退范围 |
| `tests/test_artifact_writer_finite.py` | 嵌套 NaN、NumPy 标量、原子写 |
| `tests/test_mne_provenance_and_cbsi.py` | 全量 hash、acquisition 保留、CBSI 符号 |
| `tests/test_local_atom_discovery.py` | 坏本地原子隔离、成功子集保留 |
| `tests/test_history_api_errors.py` | history 409/404 映射 |
| `tests/test_mne_glm_noise_model.py` | AR(1) 生效、未知 noise model 报错 |
| `tests/test_job_cancellation.py` | shutdown 取消、commit 后取消不改状态 |
| `tests/test_package_import_quarantine.py` | 全索引隔离、坏 JSON 预校验 |
| `tests/test_inclusion_and_hash_regressions.py` | 精确缺失计数、对象篡改拒绝复用 |
| `tests/test_cross_process_lock_identity.py` | 释放前校验持有者身份 |
| `tests/test_workspace_state_marker.py` | workspace 清空后 save 恢复 outputs/draft |
| `tests/test_diff_and_spa_regressions.py` | 顶层 diff、未知 API 路由 404 |
| `tests/test_ai_provider_timeout.py` | provider 超时上下界 |
| `tests/test_flow_revision_guard.py` | 并发修改时拒绝应用 AI draft |
| `tests/test_history_state_cas.py` | state 并发保存 CAS |
| `tests/test_history_dirty_state.py` | dirty 与 commit 判定一致 |
| `tests/test_evidence_store_cache.py` | 事件日志缓存与失效 |
| `tests/test_evidence_lineage_pagination.py` | lineage limit/offset |
| `tests/test_svg_sanitizer_hardening.py` | 斜杠前缀事件处理器/未闭合标签/危险 URL |

除一处经复核的语义修正外，未修改既有测试断言：`tests/test_processed_hb_windows.py` 原先断言窗口集无效的记录不进入 GLM（`successful_record_pairs == 1`），与「窗口分支不得改变模型资格」的设计相悖；现改为断言两条记录都产生GLM 估计、只有有效窗口记录产生窗口特征（见 §5 #20）。`.venv-atoms` 是外置盘已有环境，未向内部磁盘安装新依赖。

## 5. 第二轮修复（同日续）

首轮未改的高优先级项继续处理，新增 7 个提交：

| # | 位置 | 问题 | commit |
|---|---|---|---|
| 13 | `infrastructure/transaction.py`、`application/project_use_cases.py` | 启动时 `recover_staging_directories` 无条件删除 `.staging/*`，会删掉其他进程的活动事务；`_persist` 固定临时文件名并发冲突；`restore_bundle_revision` 提交失败后内存已换成旧版本；设计分支创建/删除不落 bundle | `1dade0b` |
| 14 | `execution/engine.py`、`orchestrator_impl.py`、`group_executor.py` | `continue_on_failure=False` 仍执行后续 run；manifest 的 subject/session 可拼出 `../` run 目录；group 参数解析异常逃逸中止整个执行；legacy DAG 的 host hook 无限递归 | `cebb4ef` |
| 15 | `execution/processed_hb_pipeline.py`、`artifact_writer.py` | 缺失的冻结输入会退回到 compiled 目录的 basename，静默绑定错误文件；artifact writer 只查顶层 float NaN，嵌套 NaN 写出非法 JSON，失败留半套文件 | `100a54c` |
| 16 | `exporters/package_exporter.py` | 导出直接截断目标包，失败留下半包；未校验文件数与压缩比 | `d9d58b2` |
| 17 | `adapters/mne_nirs_*.py` | Raw 重建丢失 annotations/acquisition，后续 MBLL 回退默认 DPF；信号 hash 只取首尾各 100 个样本；CBSI 符号错误把功能成分放进 HbR | `8fd6f88` |
| 18 | `registry/local_atoms.py`、`atom_templates.py` | 本地 `.py` 语法错误/metadata 非 mapping 会让 API 启动崩溃；单个坏文件导致全部本地原子被丢弃并保留旧缓存 | `6ef94b9` |
| 19 | `api/routers/history.py` | 未初始化 history/删除当前分支返回 500，而不是 409 | `c00b7e4` |
| 20 | `execution/processed_hb_pipeline.py` | 窗口/通道映射/artifact mask 失败时 `continue`，把记录整个排除出主 GLM，与注释「不改变模型资格」矛盾 | `9eecb9c` |
| 21 | `adapters/mne_nirs_analysis.py` | `noise_model="ar1"`（默认值）只写进结果，拟合始终 OLS，AR(1) 数据 t 值虚高约 2.3 倍 | `1700707` |
| 22 | `history/migration.py` | 迁移把 `main/HEAD` 回退到 legacy 快照链（initialize 后 current flow 必然等于 HEAD）；v0.4 `flow_atoms` 快照被当作空流跳过；混时区按字符串排序会颠倒父链 | `5ddce4d` |
| 23 | `execution/group_executor.py`、`orchestrator_impl.py` | group design/GLM 被 block 时只写 `*_validation.json` 并 return，attempt 仍成功、CLI 退出码 0 | `124d86f` |
| 24 | `api/jobs.py`、`api/app.py` | 取消落在 `tx.commit()` 窗口时输出已提交却标 `cancelled`；shutdown 不取消排队任务，进程退出等待长任务 | `124d86f` |
| 25 | `exporters/package_importer.py` | quarantine 只看 `plan.json`，`flow.json`/`execution_dag.json`/`method_atom_manifest.json` 独有的 custom atom 未隔离 | `c042985` |
| 26 | `exporters/package_importer.py` | 先解压后解析 JSON，坏 `plan/flow/dag` 会留下半导入目录 | `c042985` |
| 27 | `exporters/inclusion_audit.py` | 缺失字段人数用 `int((1-completeness)*n)` 截断，1/10 缺失报告 0/10 | `fd40af3` |
| 28 | `history/zip_json_store.py` | `put_object` 见文件存在即复用，被篡改的对象可长期保留；`HistoryHashMismatch` 从未使用 | `d79cd3b` |
| 29 | `history/zip_json_store.py` | `get_object`/`get_commit` 读取时不重算哈希，直接篡改文件即可让调用方拿到伪造内容 | `14543a1` |
| 30 | `infrastructure/concurrency.py` | `release()` 无条件 unlink 锁文件，失去所有权的旧持有者会删掉后继者的锁 | `da3f2a6` |
| 31 | `infrastructure/concurrency.py` | stale 判定与 unlink 之间存在 TOCTOU，心跳恰好落在此期间会删掉活锁 | `77adc00` |
| 32 | `infrastructure/project_bundle.py` | `save()` 打包 workspace 现状：workspace 被清空后会把只剩 `project.json` 的 stub 写成新 bundle，`outputs/` 静默丢失 | `dc6f358` |
| 33 | `application/project_use_cases.py` | 重启后 `get_draft()` 不 materialize，pending draft 看似消失 | `dc6f358` |
| 34 | `history/diff.py` | diff 只比较 atoms/edges，顶层 `settings` 变化时 hash 不同但 changes 为空 | `66ef56a` |
| 35 | `api/static.py` | SPA catch-all 对未知 `/api/*` 返回 200 HTML，JSON 客户端误判成功 | `66ef56a` |
| 36 | `exporters/package_importer.py` | 导入直接写入目标目录，解压/链接/quarantine/元数据任一步失败都会留下半导入只读项目 | `4a5c9b1` |
| 37 | `api/routers/ai.py`、`ai/openai_compatible.py` | 同步 `urlopen` 在 async handler 中阻塞事件循环；未知项目也先花一次 provider 请求；`timeout_seconds` 无上限 | `f59aff3` |
| 38 | `api/svg_sanitizer.py` | 属性正则要求前置空白，`<a/onmouseover=…>`、`<image/onerror=…>` 与未闭合 `<script>` 可绕过 | `dc10879` |
| 39 | `application/project_use_cases.py`、`api/routers/ai.py` | AI draft 直接覆盖当前 Flow，provider 调用期间的并发编辑被静默丢弃 | `aab6303` |
| 40 | `history/models.py`、`history/*_store.py` | `state.json` 无 CAS，并发 commit 后写覆盖先写 | `a507b20` |
| 41 | `history/service.py` | `check_dirty` 只比 semantic hash（忽略 metadata），与 `commit()` 判定不一致：metadata-only 修改显示 clean 但可提交 | `e96d127` |
| 42 | `history/canonical.py` | legacy `nodes` 与 canonical `flow_atoms` 表示同一设计却得到不同 semantic hash | `e94caa6` |
| 43 | `evidence/store.py` | 每次 evidence API 读取都重新解析 events.jsonl 并逐事件重算 SHA-256 | `6ebc530` |
| 44 | `flow/atoms.py` | JSON schema 声明 `capability_manifest.checksum`，pydantic 模型 round-trip 时丢弃 | `4861a2a` |
| 45 | `api/routers/evidence_automation.py` | `/lineage` 一次性返回全部事件，无分页 | `543c741` |
| 46 | `tests/conftest.py` 等 | discovery 用例依赖 MNE 数据集下载或仓库内私有目录，默认 pytest 会挂起 | `22af59b` |

最终验证：pytest **1779 passed / 6 skipped**（无 deselect），ruff 与 mypy 均无问题。

## 6. 限制与后续建议

- Cedalion、PyTorch、trimesh 未安装，相关适配器结论以静态审查为主（报告已标注「疑似」）。
- 未做全量模糊测试与性能基准；`processed_hb` 的 O(N²) 时间对齐和 evidence 的全量读取建议单独优化。
- 优先级建议：先修 §3 中 4 个数据丢失项（save 丢 outputs、staging 清理、事务回滚、history 迁移），再处理 execution 的 group 原子与取消语义，最后做适配器参数映射与数值修正。
- 原始审计记录保留在 `raw/`，其中包含未复核线索与复现脚本说明；引用前请以本报告的复核状态为准。
