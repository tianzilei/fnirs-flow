# fnirs-flow 执行核心只读审计

- 仓库：`/Users/zileitian/Documents/GitHub/fnirs-flow`（v1.3.0，Python 3.10.22）
- 范围（全部逐行阅读）：`engine.py`、`orchestrator.py`、`orchestrator_impl.py`、`service.py`、`run_executor.py`、`run_worker.py`、`dag_scheduler.py`、`batch.py`、`batch_adapter.py`、`concurrency.py`、`group_executor.py`、`plan_loader.py`、`errors.py`、`__init__.py`
- 方法：静态审阅 + 在 `.venv` 中用最小片段复现（`HOME=$PWD/.tmp/home`）。未运行 pytest、未联网、未修改仓库；实验目录只建在 `.tmp/audit/` 且事后清理。
- 结论：10 条（高 4 / 中 5 / 中低 1）。

---

## 1. [高] `continue_on_failure=False` 只停当前 run 的 atom，不会停止后续 run

**位置**：`fnirs_flow/execution/orchestrator_impl.py:170-229`（进程池一次性提交 186-189；串行循环 212-229）

**触发**：CLI `fnirs-flow run ... --no-continue-on-failure`（帮助文本明确写 “stop on first failure”，`fnirs_flow/cli.py:1171-1175`）或 API 传 `continue_on_failure=False`；批量中第一个 run 失败。

**实际后果**：该标志只被传给 `RunExecutor._execute_dag`，用于失败后停止该 run 内剩余 atom；外层 run 循环没有 `break`，进程池更是在取消前已把全部 run 提交。后续 run 继续消耗算力并写输出，与用户“首个失败即停止”的契约相反。复现：两个 run 的 atom 均失败，`continue_on_failure=False` 下结果仍为 `[('sub-01','failed'), ('sub-02','failed')]`，说明第二个 run 确实执行了。

**最小修复**：串行循环在 `run_result.status == "failed"` 且 `not request.continue_on_failure` 时 `break`；进程池改为增量提交，或在首个失败后取消尚未开始的 future 并停止继续提交，同时明确“已启动 run 无法中断”。

**关键代码**：
```python
for run_ctx in runs:                                   # L214
    self._check_cancelled()
    run_result = self.run_executor.execute(            # L217
        ..., continue_on_failure=request.continue_on_failure)  # L222
    run_results.append(run_result)                     # L224  -> 无 break
```

---

## 2. [高] 编译期接受的 group-scope 原子在执行期被 GroupExecutor 直接判为不支持

**位置**：`fnirs_flow/execution/group_executor.py:411-412`；注册与 scope 见 `fnirs_flow/execution/operations.py:348-381`、`:448-454`；编译期接受见 `fnirs_flow/compiler/compiler.py:32-45`、`:265-266`

**触发**：编译后的 DAG 含 `combat_harmonization`、`linear_mixed_effects_glm`、`site_covariate_glm`、`group_summary`、`participant_metadata_join` 等 group-scope 原子（这些 operation 都有 handler，`validate_execution(..., scope="group", require_handler=True)` 返回空错误，因此能通过编译）。

**实际后果**：`GroupExecutor._execute_group_scope_atoms` 的 if/elif 白名单不包含上述 operation，落入 `else` 抛 `ValueError("Unsupported group operation: ...")`，被自身捕获后记为 failed。于是任何使用这些合法 MethodAtom 的 plan 必然产生 group 失败（整体 `failed_runs` +1），multi-site/组水平分析无法执行。复现：`execute_atoms` 处理单个 `combat_harmonization` group 原子返回 `failed / Unsupported group operation: combat_harmonization`。

**最小修复**：在 GroupExecutor 中通过 `OperationDispatcher` 调用已注册的 group handler（或为这些组原子实现真正的 group 汇总入口）；在实现前把无执行器的 group operation 从编译白名单移除并给出编译错误。

**关键代码**：
```python
else:
    raise ValueError(f"Unsupported group operation: {operation}")  # L411-412
```

---

## 3. [高] group 设计矩阵/GLM 失败被写成 blocked 文件后吞掉，执行仍报告成功

**位置**：`fnirs_flow/execution/group_executor.py:601-618`（design）与 `:650-673`（GLM）；成功判定见 `fnirs_flow/execution/orchestrator_impl.py:306-308`、`:324-336`

**触发**：组水平元数据触发的 `build_group_design_matrix` / `fit_group_glm` 抛 `ValueError`（如自变量秩亏、组别不足、`design_type` 非法），且 `participant_table` 非空。

**实际后果**：`_write_group_design_outputs` 只写 `group_design_validation.json`/`group_glm_validation.json` 然后 `return`，不抛异常；而 `group_design_matrix`/`group_level_glm`/`group_contrast` 原子的 handler 是 `deferred_to_group_summary`，状态被记为 `completed`，因此 `failed_runs` 仍为 0，CLI 退出码 0 / API job 视为完成。用户只会在未注册进 manifest 的 JSON 里看到 blocked，实际组水平统计并未计算。复现：`_write_group_design_outputs(..., {"design_type":"bogus"})` 写出 `{"status":"blocked",...}`，无任何异常。

**最小修复**：把 blocked 状态回填为对应 group atom 的 `failed`（带 error_code），或直接抛出由 `_execute_impl` 记录；同时把 validation JSON 注册为 artifact。

**关键代码**：
```python
except ValueError as exc:                                      # L613
    (group_dir / "group_design_validation.json").write_text(   # L614
        json.dumps({"status": "blocked", "error": str(exc)}), ...)
    return                                                     # L618（成功路径继续）
```

---

## 4. [高] 进程池取消不终止在跑 worker，取消后科学计算继续执行并写盘

**位置**：`fnirs_flow/execution/orchestrator_impl.py:197-201`；`fnirs_flow/execution/run_worker.py:37`

**触发**：`FNIRS_PARALLEL_BACKEND=process`，run 执行期间 API/CLI 的 `cancel_check()` 变真（WebUI 取消按钮走 `api/jobs.py`）。

**实际后果**：`future.cancel()` 只取消排队任务；`pool.shutdown(wait=False, cancel_futures=True)` 会立即返回，**不终止已在运行的子进程**，且 `execute_run_worker` 创建服务时 `cancel_check=None`，worker 本身永远看不到取消。主流程随即抛 `ExecutionCancelledError`，API 的 `ProjectTransaction` 会回滚/删除 staging；而旧 worker 仍在跑并在删除后的 staging 路径下继续 mkdir/写文件，可能残留 staging，重试时与新 attempt 并发写同一 outdir（run 级输出不带 attempt 目录隔离）。用标准库复现：`shutdown(wait=False, cancel_futures=True)` 0.0s 返回，1.8s 后 worker 仍写出 marker 文件。

**最小修复**：把 `multiprocessing.Event`（或共享 cancel 标志）传入 `RunWorkerRequest` 并让 worker 的 `cancel_check` 读取它；取消后终止/杀死 worker 进程（或至少等待 in-flight worker 完全退出、确认不再写盘）再返回，且不要在 worker 存活时释放项目锁/staging。

**关键代码**：
```python
except ExecutionCancelledError:                     # L197
    for future in futures:
        future.cancel()
    pool.shutdown(wait=False, cancel_futures=True)  # L200 立即返回
    raise
```

---

## 5. [中] project-scope 原子被静默跳过：`package_export` 等永远不执行，也不报错

**位置**：`fnirs_flow/execution/orchestrator_impl.py:608-623`（只保留 run 原子）、`:710-712`；`fnirs_flow/execution/group_executor.py:45-52`（只收 group）

**触发**：任何合法包含 project-scope 原子的 plan。官方 `ai_flow_generation_guide.md:148/176/204` 给出的三条骨架链都以 `package_export` 结尾；`package_export` 模板为 `default_execution_scope="project"`，并已注册 `DelegatedOperationHandler`（提示“must be executed by its project-scope executor”），编译可通过。

**实际后果**：`_execute_dag` 的 layers 只保留 run 原子；`GroupExecutor` 只筛选 group 原子；代码库中不存在 project-scope executor。`package_export` 原子既没有 atom_result 也没有失败记录，run 结果仍可能为 completed，用户以为包已导出。复现：DAG 仅含 `package_export` project 原子 + 一个 skipped run，结果 `failed_runs=0`，`run_results` 只有 `sub-01`，**没有任何 package 文件**，也没有该原子的执行记录。

**最小修复**：在 run/group 之后执行 project-scope 原子（至少实现 `package_export`/`project_report` 的 delegated handler），或在编译期/执行入口显式拒绝 project-scope 原子并报“unsupported execution scope”，禁止静默跳过。

**关键代码**：
```python
layers = [[atom_id for atom_id in layer if atom_id in run_atom_id_set] ...]  # L616
...
if execution_scope != "run":
    continue                                        # L711-712（project 原子不会进入循环）
```

---

## 6. [中] 不可信 data_manifest 的 BIDS entity 直接拼进 run_id，导致 outdir 外的路径穿越写入

**位置**：`fnirs_flow/execution/engine.py:80-99`；`fnirs_flow/execution/plan_loader.py:64-78`；`fnirs_flow/execution/orchestrator_impl.py:573-574`；`fnirs_flow/execution/artifact_writer.py:62-66`

**触发**：执行一个由外部导入的 compiled plan（`data_manifest.json` 是普通 JSON，`resolve_runs` 用 `json.loads` 读取，未做 pydantic/正则校验），其中 `subject`/`session`/`task`/`run` 含 `/` 与 `..`，例如 `"subject": "x/../../../ESC"`；同时给一个存在的 `path` 让 run 不被 skipped。

**实际后果**：`run_id = "sub-x/../../../ESC"`，`run_outdir = outdir / run_id` 在 `outdir` 之外创建目录；后续 `write_run_result_tables` 的 `stem = f"{run_id}_{kind}_results"`、acquisition 的 atom 输出目录等同样带该 run_id。复现（真实 `ExecutionService.execute`，仅替换 backend 避免 MNE）：执行在 `.tmp/audit/out` 之外的 `.tmp/audit/ESC` 建出目录，`run_results[0].status == "completed"`。不可信 plan 包因此获得任意目录创建/受限文件名写能力。

**最小修复**：构建 run_id 前按 BIDS 标签白名单校验（禁止 `/`、`\`、`..`、空段），并在 `_execute_dag` 中用 `resolve()` + `is_relative_to(outdir)` 断言 run_outdir；`resolve_runs` 用 `SubjectSessionRun.model_validate` 并校验 `relative_path`/`path` 在 data_root 内。

**关键代码**：
```python
parts.append(f"sub-{sr['subject']}")                 # engine.py:88
run_id = "_".join(parts)                             # engine.py:97
run_outdir = outdir / run_ctx.run_id                 # orchestrator_impl.py:573
run_outdir.mkdir(parents=True, exist_ok=True)        # L574
```

---

## 7. [中] 复用 outdir 时把上一 attempt 的 group 派生文件登记为本次 artifact

**位置**：`fnirs_flow/execution/orchestrator_impl.py:356`、`:373-383`；`fnirs_flow/execution/artifact_writer.py:87-121`；早退/blocked 路径见 `fnirs_flow/execution/group_executor.py:490-492`、`:613-618`

**触发**：同一 outdir 已存在上一 attempt 的 `derivatives/group/group_summary.csv`（或 `group_glm_results.csv`、`contrast_results.csv` 等）；本次 attempt 没有 ROI 结果（如 run 全 skipped）或 group design 被 blocked（第 3 条），导致 `_generate_group_summary` 早退、旧文件未被覆盖。

**实际后果**：`collect_group_result_artifacts` 只按固定文件名 `exists()` 收集，不清空目录、不区分 attempt；于是本次 `ExecutionResult.artifacts` 和 `logs/artifact_manifest.json` 把上一 attempt 的统计结果登记为本 attempt 的产物（含旧 checksum 与旧数值），package 导出/审计会复制错误结果。复现：跳过 run、group 目录预置 `group_summary.csv`，执行后 `result.artifacts == ['derivatives/group/group_summary.csv']`，`artifact_manifest.json` 含 1 条，尽管本次没有任何 group 计算。

**最小修复**：attempt 开始时清理/隔离 `derivatives/group`，或记录本次实际写出的路径集合再收集；blocked 时明确删除或标记旧 group 结果不可用。

**关键代码**：
```python
group_artifacts = self._collect_group_result_artifacts(outdir)  # L356
...
for artifact in group_artifacts:                               # L373
    artifact_store.register(ArtifactRecord(...))               # L374-383
```

---

## 8. [中] 非 canonical（legacy `nodes`/空）DAG 触发 GroupExecutor 无限递归

**位置**：`fnirs_flow/execution/group_executor.py:920-926`；`fnirs_flow/execution/orchestrator_impl.py:412-414`；legacy 支持见 `fnirs_flow/execution/dag_payload.py:16-22`

**触发**：`execution_dag.json` 没有 `atoms`/`flow_atoms` 键（例如仍受支持的 legacy `{"nodes": [...]}`，或 `{}` / 第三方占位 DAG），且 host 是真实 `ExecutionService`。

**实际后果**：`GroupExecutor.execute_atoms` 的回退分支调用 `self.host._execute_group_scope_atoms`，而 `ExecutionService._execute_group_scope_atoms` 又调用 `self.group_executor.execute_atoms`，形成无限递归。`_execute_impl` 在 `group_atom_results = ...`（orchestrator_impl.py:168）处直接 `RecursionError`，发生在任何 run 之前，不产生 summary/failure 记录。端到端复现：真实 `ExecutionService.execute` + legacy `nodes` DAG → `RecursionError: maximum recursion depth exceeded`；`{"execution_layers": []}` 同样复现。

**最小修复**：移除真实 host 上的自引用兼容 wrapper，或在 `execute_atoms` 中判断 `self.host is service` 后直接调用 `_execute_group_scope_atoms`；legacy 输入应先经 `normalize_execution_dag_payload` 并据此判断是否存在 atoms。

**关键代码**：
```python
if "atoms" not in dag and "flow_atoms" not in dag and hasattr(self.host, "_execute_group_scope_atoms"):
    return self.host._execute_group_scope_atoms(dag, outdir)  # L924-925
# ExecutionService._execute_group_scope_atoms -> self.group_executor.execute_atoms  # L414
```

---

## 9. [中] GroupExecutor 异常遏制过窄，单个坏 group atom 可中止整个 execution

**位置**：`fnirs_flow/execution/group_executor.py:83-93`（参数转换在 try 外）、`:414-417`（只捕获 `OSError/ValueError/TypeError`）；调用点在 `fnirs_flow/execution/orchestrator_impl.py:168`

**触发**：不可信/损坏 plan 的 group atom `parameters` 不是 mapping（如 list），或 group 使用的可选依赖缺失（`ImportError`）、handler 抛 `KeyError`/`AttributeError` 等。

**实际后果**：`params = dict(atom.get("parameters", {}))` 在 try 之前，list 参数直接抛 `TypeError`；`ImportError/KeyError` 也不在捕获列表内。异常从 `execute_atoms` 逃逸到 `_execute_impl`，在 run 循环之前中止整个 attempt：没有 run 结果、没有 `execution_summary.json`/failure manifest（这些在 run 之后才写），只留下部分 group 输出。复现：单个 group atom 参数为 `[1,2]` → `TypeError` 逃逸。

**最小修复**：把参数解析移入 try；按 `RunExecutor` 同样的方式捕获 `Exception`（`ExecutionCancelledError` 除外）并记录为 failed atom，使 group 失败不终止 run 执行。

**关键代码**：
```python
params = dict(atom.get("parameters", {}))          # L86（try 之外）
...
except (OSError, ValueError, TypeError) as exc:    # L414
```

---

## 10. [中低] `FNIRS_MEMORY_BUDGET_MB` 在未安装 psutil 时静默失效（psutil 未声明依赖）

**位置**：`fnirs_flow/execution/concurrency.py:45-51`、`:102-110`；`fnirs_flow/settings.py` 的 `memory_budget_mb` 配置

**触发**：默认安装（`pyproject.toml` 依赖只有 pydantic/jsonschema，未声明 psutil；本机 `.venv` 也未安装），同时设置 `FNIRS_MEMORY_BUDGET_MB` 并使用 process backend。

**实际后果**：`_available_memory_mb()` 捕获 `ImportError` 返回 `None`，`resolve_concurrency` 的 memory 分支被整体跳过；`run_workers` 不缩减，`fallback_reason` 与 `warning` 均为空，但返回的 `EffectiveConcurrency.memory_budget_mb` 仍显示预算值，调用方/日志会误以为已生效。复现：`Settings(memory_budget_mb=256, run_workers=8, parallel_backend="process")`、8 个 run → `run_workers=8`、`available_memory_mb=None`、`fallback_reason=''`、无 warning。多 run 进程池因此可能 OOM。

**最小修复**：把 psutil 声明为可选依赖并在缺失时给出明确 `fallback_reason`/warning（或按 CPU 上限做保守兜底），不要静默宣称预算已生效。

**关键代码**：
```python
def _available_memory_mb():
    try:
        import psutil
        return int(psutil.virtual_memory().available / 1024**2)
    except ImportError:
        return None                                  # L45-51
if settings.memory_budget_mb is not None and available_memory is not None:  # L102
```

---

## 附：主要复现记录（均只写 `.tmp/audit/`，已清理实验目录）

1. **continue_on_failure**：真实 `ExecutionService.execute`，2 个 run、每 run 一个未注册 atom，`continue_on_failure=False` → `[('sub-01','failed'), ('sub-02','failed')]`，第二个 run 仍被执行。
2. **group 原子被拒**：`create_default_registry().validate_execution("combat_harmonization", scope="group", require_handler=True) == []`，但 `GroupExecutor.execute_atoms` 返回 `failed / Unsupported group operation`。
3. **blocked 被吞**：`_write_group_design_outputs(..., {"design_type":"bogus"})` 写出 `group_design_validation.json` 后正常返回，无异常。
4. **取消泄漏**：`ProcessPoolExecutor(max_workers=1)` 提交 1.5s 任务，`shutdown(wait=False, cancel_futures=True)` 0.0s 返回；1.8s 后 worker 仍写出 marker，证明在跑任务未被终止。
5. **路径穿越**：manifest `subject="x/../../../ESC"`，真实 `execute` 在 outdir 外创建 `.tmp/audit/ESC`，run 状态为 completed。
6. **陈旧 artifact**：无 ROI、run skipped，但 outdir 预置上一 attempt 的 `derivatives/group/group_summary.csv`；执行后该文件被列入本次 `result.artifacts` 与 `logs/artifact_manifest.json`。
7. **递归**：legacy `{"nodes":[...]}` DAG 端到端触发 `RecursionError`。
8. **group 异常逃逸**：group atom `parameters=[1,2]` → `TypeError` 从 `execute_atoms` 逃逸。
9. **内存预算**：无 psutil 时 8 个 run、256MB 预算仍保持 `run_workers=8`，无告警/回退原因。

## 未发现/已验证正常（避免误报）

- 循环依赖：`DAGScheduler.normalize_layers` 有环必抛 `ValueError`，且运行期 `_execute_dag` 会转换为 run failure，未发现静默通过。
- 进程池结果聚合顺序：`futures` 与 `runs` 按下标对应，`strict=True` 的 zip 未发现错位。
- `RunExecutor` 的取消异常：显式 re-raise，未翻译成 failed run；逻辑正确（问题在进程池 worker 端，见第 4 条）。
- 空 data manifest / 无匹配 run：`resolve_runs` 明确抛 `ValueError`，不是静默成功。
