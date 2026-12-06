# fnirs-flow v1.3.0 执行处理器安全/正确性审计

范围：`fnirs_flow/execution/` 下 18 个文件（scientific/acquisition/builtin/deep_learning/processed_hb_*/result_outputs/artifact_writer/artifacts/provenance/failures/models/dag_payload/operations/operation_*）。
方法：逐行阅读 + 在 `.venv` 中用最小片段复现（未跑 pytest，未联网，未改仓库文件）。所有"实测"结论均来自本次运行的代码片段。

严重度排序如下（前 5 条为静默的错误科学结果，触发后流程仍标记 completed）。

---

## 1. [严重] `pca_denoising` / `ica_denoising` 返回成分空间而非去噪信号，默认参数下完全静默

- 位置：`fnirs_flow/execution/scientific_handlers.py:303-314`（`_replace_raw` 见 `:164-173`）
- 触发：任意 flow 使用 `pca_denoising` / `ica_denoising`（registry 已注册，`generic_handler_factory` 可达，已确认）。
- 实际后果：
  - `pca_denoising(n_components=k)` 返回 `(k, n_times)` 的**主成分得分**，通道从 n 变 k；`_replace_raw` 构造 `RawArray` 因通道数不符抛异常，被 `except Exception` 吞掉后**静默降级为 ndarray**（丢失 ch_names/单位/类型）。实测：6 通道 Raw + `n_components=2` → 返回 `ndarray (2, 60)`。
  - 默认 `n_components=None` 时 k=min(n_chans,n_times)=n_chans，形状不变、类型仍是 Raw，但数据被旋转到主成分空间，下游把它当"通道"继续 GLM/QC，完全无报错（实测返回 `RawArray`，仅数值被旋转）。
  - `ica_denoising` 同理，返回 ICA 时间序列而没有做任何成分剔除/回投影；FastICA 未收敛也只产生 warning。
- 关键代码：
  ```python
  model = (PCA(n_components=n) if op == "pca_denoising"
           else FastICA(n_components=n or min(data.shape), random_state=0, whiten="unit-variance"))
  transformed = model.fit_transform(data.T).T
  return _replace_raw(raw, transformed)
  ```
- 最小修复：去噪必须回投影（`X_clean = (S - S_artifact) @ A.T` 或 `pca.inverse_transform`），保留原通道数与 info；`_replace_raw` 的 `except Exception` 改为显式失败（或只捕获已知异常并记录 warning）；对 `n_components` 变化做显式报错。

---

## 2. [严重] `eta_squared` 与 `bayes_factor` 的公式与数据无关，输出恒为可预测值

- 位置：`scientific_handlers.py:387`（eta_squared）、`:676-682`（bayes_factor）
- 触发：调用 `eta_squared`、`bayes_factor`（二者均在 `SCIENTIFIC_OPERATIONS`，registry 实测为 `generic_handler_factory` 可执行）。
- 实际后果（实测）：
  - `eta_squared` 恒等于 `1/(1+n/(n-1)^2)`，只由样本量决定：n=10 → 0.8901，n=100 → 0.9899，与效应量无关；常数输入 → `nan`（RuntimeWarning 被 record 为 warning，结果仍是 `{"eta_squared": nan}`）。
  - `bayes_factor` 恒等于 `n^-0.5`：n=10 → 0.3162，n=100 → 0.1，n=100 全零数据仍得 0.1；`t` 只作为附属字段返回，未参与 BF 计算。样本越多 BF 反而越小，方向与证据累积相反。
- 关键代码：
  ```python
  return {"eta_squared": float(np.var(x) / (np.var(x) + np.var(x, ddof=1) / max(1, len(x) - 1)))}
  ...
  bic_alt = n * np.log(max(np.var(x - np.mean(x)), np.finfo(float).eps)) + 2 * np.log(n)
  bic_null = n * np.log(max(np.var(x), np.finfo(float).eps)) + np.log(n)
  return {"bf10": float(np.exp((bic_null - bic_alt) / 2)), "t": t}
  ```
- 最小修复：eta² 用组间/总平方和（`SS_between/SS_total`，需分组输入）；BF 的 BIC 必须在同一响应变量上比较两个不同模型（H0 无效应 vs H1 有效应），不能对 `var(x)` 与 `var(x-mean(x))` 取对数；无法实现时应 `raise NotImplementedError` 而非返回近似值。

---

## 3. [严重] 组水平统计在零方差时输出 `p=0.0`（最强显著）与零宽 CI，而非报错

- 位置：`fnirs_flow/execution/result_outputs.py:276-294`
- 触发：同一 ROI/contrast 下各被试 beta 完全相同（平坦通道、量化后的 beta、单值重复注入等；`std_beta` 为 0）。
- 实际后果（实测）：`ROIResult(beta=0.5)` × 3 名被试 → `p_value=0.0`、`confidence_interval=(0.5, 0.5)`、`std_beta=0.0`。`se = std/√n = 0`，`ttest_1samp` 得到 `t=inf` → `p=0.0`，于是被当作"高度显著"，并原样写入 `group_summary.csv` / `group_summary.json`。零方差本应无定义，不能给出最大显著性。
- 关键代码：
  ```python
  n = len(betas)
  if n > 1:
      t_stat, p_value = stats.ttest_1samp(betas, 0)
      se = std_beta / np.sqrt(n)
      ci_lower = mean_beta - t_crit * se
  ```
- 最小修复：在 `ttest_1samp` 前判断 `se == 0`（或 `np.ptp(betas) == 0`）：返回 `p_value=None`/`nan` + 显式 `reason_code`（如 `ZERO_VARIANCE`），或整条 summary 标记失败，禁止输出有限 p 值。

---

## 4. [严重] RLS/Kalman 用 `np.empty_like` + `zip` 截断，参考长度不足时静默输出未初始化样本

- 位置：`scientific_handlers.py:341-360`（核心 `:352-359`）
- 触发：`rls` / `kalman` 的 `reference` 长度小于信号长度（或参考字段长度不一致，常见于参考通道与 data 采样点错位）。
- 实际后果（实测）：`data=(1,10)`、`reference=len 4` → 输出前 4 个样本为递推值，**后 6 个样本从未被写入**（`np.empty_like` 的未定义内存；本次新进程实测为 0.0，长期进程复用堆内存时会是上一次残留数据）。`zip(row, ref)` 静默截断，无长度校验、无 warning，结果标记 success。`data=(1,16)`/`ref=len 3` 时 13/16 样本未定义。
- 关键代码：
  ```python
  corrected = np.empty_like(row)
  for j, (sample, nuisance) in enumerate(zip(row, ref)):
      ...
      corrected[j] = err
  out[ci] = corrected
  ```
- 最小修复：进入循环前 `if ref.size != row.size: raise ValueError(...)`；缓冲区改 `np.zeros_like`（或显式 `fill(np.nan)`）；参考为空/含 NaN 时显式失败。

---

## 5. [严重] `bootstrap_confidence_interval` 每次迭代重建同种子 RNG → CI 恒为零宽且偏离点估计；`power_analysis` 未做功效分析

- 位置：`scientific_handlers.py:735-741`（`power_analysis` 同分支，见 `:731`）
- 触发：调用 `bootstrap_confidence_interval` 或 `power_analysis`。
- 实际后果（实测）：`x=0..9, n_boot=200` → `{"estimate": 4.5, "ci": [3.3, 3.3]}`。列表推导内每次 `default_rng(0)`，200 次重采样完全相同 → 分位数退化成一个重采样均值（3.3），既零宽又不包含 estimate（4.5），置信区间完全无效。`power_analysis` 落入同一分支，只返回均值 + 该无效 CI，没有任何 power/样本量计算。
- 关键代码：
  ```python
  boot = np.array([
      np.mean(np.random.default_rng(0).choice(x, x.size, replace=True))
      for _ in range(int(p.get("n_boot", 1000)))
  ])
  return {"estimate": float(np.mean(x)), "ci": [float(np.quantile(boot, 0.025)), float(np.quantile(boot, 0.975))]}
  ```
- 最小修复：`rng = np.random.default_rng(int(p.get("random_state", 0)))` 放到循环外并复用；`power_analysis` 要么实现功效/样本量公式，要么显式 `raise NotImplementedError`，不要返回 bootstrap CI 冒充 power。

---

## 6. [高] processed-Hb：窗口/ML 分支的失败 `continue` 把记录从**主 GLM 分析**中剔除，与注释语义相反

- 位置：`fnirs_flow/execution/processed_hb_pipeline.py:501-514`（另见 `:530-555`、`:556-569`、`:586-600`）
- 触发：manifest 提供 `window_set_uri`（或其缺失/损坏）、`channel_annotation_path` 缺失/映射失败、`artifact_mask_uri` 缺失或读取失败——这些都属于窗口 QC/特征附属分支。
- 实际后果：`except ...: rows["exclusions"].append(...); continue` 位于 `for run in manifest.runs:` 内、在 GLM/design/estimate 之前，所以一条附属分支的错误会**跳过该记录的 run 行之后的所有一级分析**：不产生 designs/estimates/contrasts/residual_qc，也不写 window 行。注释（`:484-486`）明确写 "Keep this separate from the first-level GLM rows ... do not alter model eligibility"，实现却相反。表现为"分析成功 + completed_with_exclusions"，但被试静默消失于主结果，且 acceptance 的 `frozen_record_count` 只对 run 行计数、无法发现估计缺失。
- 关键代码：
  ```python
  except Exception as exc:
      rows["exclusions"].append({..., "reason_code": "WINDOW_SET_INVALID", ...})
      continue
  ```
- 最小修复：附属分支失败只跳过该记录的特征/窗口写入（记录 exclusions 后 `break` 出窗口块或置 `window_set=None`），不要 `continue` 整个记录；主 GLM 的 eligibility 只由 `analysis_included/event_primary_eligible` 决定。

---

## 7. [高] `fnirs_record_id`/`model_id` 未清洗即拼入输出路径，可写出 `derivatives/` 之外

- 位置：`fnirs_flow/execution/processed_hb_outputs.py:102-113`
- 触发：`data_manifest.json` 中 `fnirs_record_id`（或 design bundle 的 `model_id`）含 `../`、绝对路径或系统保留字符。`ProcessedHbRun.fnirs_record_id` 只是普通 `str`（`fnirs_flow/data/processed_hb_models.py:17`），无 pattern 校验；manifest 来自项目/导入包（`package_importer`、CLI），属不可信输入。
- 实际后果（实测）：`record_id="../../escaped"` → 文件被写到 `derivatives/` 上一级目录（本次落在输出目录的父目录 `.../escaped.csv.gz`），且返回的相对路径 `native_timestamps/../../escaped.csv.gz` 还会被写进 `design_matrix_manifest.csv` / provenance；`analysis_manifest["output_artifact_sha256"]` 用 `derivatives.rglob` 计算，逃逸文件不在清单内 → 磁盘上出现清单外、不可审计的产物。攻击者可用 `../../...` 覆盖输出树外的任意可写文件。
- 关键代码：
  ```python
  path = root / "native_timestamps" / f"{record_id}.csv.gz"
  ...
  path = root / "design_matrices" / f"{record_id}__{bundle.model_id}.csv.gz"
  ```
- 最小修复：对 `record_id`/`model_id` 做白名单清洗（如 `re.sub(r"[^A-Za-z0-9_.-]", "_", ...)`，拒绝以 `.` 开头），或在写出前 `resolved.relative_to(root)` 断言；manifest 解析时为这两个字段加 pydantic pattern。

---

## 8. [高] manifest 路径解析接受绝对路径、`..` 逃逸与 basename 兜底，可读任意本地文件/静默绑错文件

- 位置：`fnirs_flow/execution/processed_hb_pipeline.py:63-74`（`_resolve`）、`:77-90`（`_resolve_manifest_artifact`）
- 触发：manifest 的 `signal_uri` / `events_uri` / `artifact_mask_uri` / `window_set_uri` / `channel_annotation_path` 被构造成绝对路径、`external-data://x/../../target` 或"缺失路径 + 同名文件"。
- 实际后果（实测）：
  - `_resolve("/etc/hosts", data_root)` 直接返回 `/etc/hosts`（`Path(value).is_file()` 优先于 `data_root` 约束）；
  - `_resolve("external-data://x/../secret.txt", data_root)` 返回 `data_root/../secret.txt`，逃出 `data_root`；
  - `_resolve_manifest_artifact("subjA/raw.txt", compiled, compiled)` 在 `subjA/raw.txt` 缺失时回退到 `compiled/raw.txt`，实测读到另一文件的 `"ROOT-OTHER"` → 用错被试/错侧车数据继续分析且无告警。
- 关键代码：
  ```python
  path = Path(value)
  if path.is_file():
      return path
  ...
  candidate = Path(data_root) / relative
  if candidate.exists():
      return candidate
  ...
  basename_candidate = root / Path(value).name
  ```
- 最小修复：所有 manifest 路径必须相对且规范化后 `resolve().relative_to(data_root)`（或对应 root）校验，拒绝绝对路径与 `..`；删除 basename 兜底（找不到就 `FileNotFoundError`），把 `data_root` 作为强制参数而不是可选旁路。

---

## 9. [高] 多个 MethodAtom 的 generic 实现返回无关结果却标记成功（`alff_falff` 只做 detrend、`block_average`/`artifact_detection` 原样返回）

- 位置：`scientific_handlers.py:298-302`（alff_falff）、`:724-730`（block_average / artifact_detection）
- 触发：flow 使用 `alff_falff`、`block_average` 或 `artifact_detection`（registry 实测均可执行）。注意 `signal_quality_check` 被 builtin 抢先注册，故走 native QC；这三个没有。
- 实际后果（实测）：`alff_falff` 返回的数组与 `scipy.signal.detrend(x)` 逐元素相同（ALFF/fALFF 应为低频功率指标，不是去趋势后的时域信号）；`block_average` 返回 `{"data": <原数据>, "n_channels": ..., "finite": ...}`，没有任何叠加平均（真正的 `block_averaging` 是另一个 op）；`artifact_detection` 同样只返回原始数据和 finite 标记，没有检测结果。三者一律 `status=completed`，下游拿到的是伪装成目标指标的原始数据。
- 关键代码：
  ```python
  if op in {"detrending", "alff_falff"}:
      from scipy.signal import detrend
      data = _array(raw)
      return _replace_raw(raw, detrend(data, axis=-1))
  ...
  if op in {"block_average", "artifact_detection", "signal_quality_check", "batch_effect_diagnostics"}:
      data = _array(raw)
      return {"data": data, "n_channels": int(data.shape[0] if data.ndim > 1 else 1), "finite": bool(np.isfinite(data).all())}
  ```
- 最小修复：把未实现语义的 op 从 `SCIENTIFIC_OPERATIONS` 删除或改为 `raise NotImplementedError`（编译门禁会失败而非静默完成）；若保留，`alff_falff` 至少输出频带功率，`block_average` 委托 `block_averaging` 的适配器实现，`artifact_detection` 输出检测掩码/原因码。

---

## 10. [中] 运行结果表非有限值校验不完整，导致非法 JSON 与"失败 run 留下部分产物"

- 位置：`fnirs_flow/execution/artifact_writer.py:53-84`（检查 `:58-61`，写盘 `:67-72`，登记 artifact `:73-84`）
- 触发：channel/roi 行内出现 `np.float32("nan")`、嵌套 list/dict 中的 NaN，或某一类行含顶层 `float('nan')`。
- 实际后果（实测）：
  - 检查只识别顶层 `isinstance(value, float)`；`np.float32` 不是 `float` 子类，嵌套数组不会被遍历。于是 `json.dumps` 仍以默认 `allow_nan=True` 写出裸 `NaN` token（严格 JSON 解析器失败，实测严格 parse 报 `bad const NaN`），CSV 写出 `"[0.0, nan]"`；`np.float32` NaN 则让 `json.dumps` 抛 `TypeError`（非 `ValueError`），出现在写盘中途。
  - 校验按 kind 顺序执行：channel 类先通过并**写盘、登记 artifact**，随后 roi 类因 NaN 抛 `ValueError`；`run_executor` 捕获后把 run 标记 failed，但 channel 的 json/csv 与 `run_result.artifacts` 已落盘（实测两个文件残留）→ 失败 run 的部分产物进入产物清单。
- 关键代码：
  ```python
  for key, value in row.items():
      if isinstance(value, float) and not math.isfinite(value):
          raise ValueError(f"Non-finite {kind} result at row {row_index}, field '{key}'")
  json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
  ```
- 最小修复：先对全部 rows 做递归有限性校验（`np.asarray(...)`/`np.isfinite` 或遍历嵌套容器，覆盖 `np.floating`），再统一写盘；`json.dumps(..., allow_nan=False)`；写盘用临时文件 + `replace`，任一步失败即删除已写文件并清空本 run 的 artifact 列表。

---

## 附：核查过但未列入前十的点（供后续 cherry-pick）

- `processed_hb_pipeline.py:859`：`record_pair_success = len(bundles) == 3` 与 `:673-685` 的 `preset["models"]` 子集功能冲突——只选 1–2 个模型时所有记录都被判为失败，manifest 的 `successful_record_pairs_by_chromophore` 恒为 0；`:1236` 又直接 `preset["models"]`，自定义 preset 缺该键会在全部计算完成后 KeyError。
- `processed_hb_acceptance.py:91-95`：`json.loads(regressor_names_json)` 位于 try 之外，单行坏 JSON 会让整份 acceptance 报告崩溃（实测 JSONDecodeError），而不是记一条失败检查；`:188` 对非 dict 的 `analysis_manifest.json` 会 AttributeError；`:190-193` 用 manifest 里的 key 拼 `derivatives / key`，同样存在路径穿越读取。
- `acquisition_handlers.py:47-49`：`source_handle` 指定但源 dict 中不存在时，静默绑定整个 dict；`_emit` 先写 report 再对 `files` 逐个 `file_hash`，writer 未产出文件时抛 FileNotFoundError，已写文件和已注册 artifact 处于半完成状态。
- `deep_learning_handlers.py:138-147`：`accuracy/predictions` 都在训练集上计算（无 train/val 划分），`DataLoader(shuffle=True)` 未设种子，`epochs` 默认 1，报告的"accuracy"是训练内准确率且不可复现。
- `operations.py:122-128`：注册重复 alias 时先写入 `operation_id` 再抛错，registry 留下半注册状态；`operation_dispatcher.canonicalize` 与模块级 `canonical_operation` 对已注册 alias 给出不同结果（后者才返回规范 id）。
