# fNIRS-Flow 适配器 I/O 层只读审计报告

- 仓库：`/Users/zileitian/Documents/GitHub/fnirs-flow`（fnirs-flow v1.3.0）
- 范围：`fnirs_flow/adapters/` 下 16 个文件（homer3_import/export、analyzir_import/export、nirs_spm_tools、nirsspm_projection、localization_import、shimadzu_layout、vendor_processed_hb、processed_hb_split、processed_hb_mne_bridge、backend_registry、backend_protocol、backend_compatibility、cedalion_io、cedalion_capabilities）全部逐行阅读。
- 方式：静态审计 + `.venv/bin/python`（3.10）小片段复现；未运行 pytest、未联网、未修改仓库任何文件（临时脚本/夹具均在 `.tmp/audit/` 下并已清理）。
- 环境限制：本机未安装 `cedalion`，涉及 Cedalion/外部 R 的行为如无仓库内证据均标注「疑似」。
- 结论：确认 10 条真实缺陷，按严重度排序如下。

| # | 严重度 | 位置 | 类别 |
|---|--------|------|------|
| 1 | 高 | homer3_export.py:115 | 数据正确性 / 契约 |
| 2 | 高 | homer3_import.py:417 | 数据正确性 / 静默丢弃 |
| 3 | 高 | processed_hb_mne_bridge.py:52 | 尺寸无界 / 资源 |
| 4 | 高 | localization_import.py:133 | 静默覆盖 / 部分导入 |
| 5 | 中高 | vendor_processed_hb.py:183 | 数据正确性 / QC 契约 |
| 6 | 中 | analyzir_import.py:238 | 数据正确性 / header 解析 |
| 7 | 中 | analyzir_export.py:221 | 代码生成注入 / 错误处理 |
| 8 | 中低 | analyzir_export.py:113 | 契约 / 分析语义 |
| 9 | 中低 | backend_registry.py:202 | 错误处理 / 契约 |
| 10 | 低中 | nirs_spm_tools.py:304 | header 解析 |

---

## 1. [高] Homer3 导出把 fnirs-flow 参数名与 Homer3 参数名混写，真实参数被默认值静默覆盖

**位置**：`fnirs_flow/adapters/homer3_export.py:115`（`convert_flow_to_homer3`；产物由 `write_homer3_config` 写盘，CLI 命令 `fnirs-flow export-homer3` 直接可达）

**关键代码**：
```python
homer3_step = Homer3ProcessStep(
    name=atom_type,
    func=mapping["func"],
    params={**mapping["params"], **params},
)
```

**触发条件**：用标准 flow atoms 导出（registry 中 `bandpass_filter` 的参数就是 `l_freq`/`h_freq`，`beer_lambert_law` 是 `ppf`，`block_averaging` 是 `baseline_window`/`response_window`，见 `registry/methods.py`、本仓库 `tests/test_homer3_bidirectional.py` 的 fixture）。

**实际后果**（已复现）：

```
EXPORT bandpass_filter {'lpf': 0.5, 'hpf': 0.01, 'Order': 2, 'l_freq': 0.01, 'h_freq': 0.2}
EXPORT beer_lambert_law {'DPF': [6, 6], 'ppf': 6.5}
EXPORT block_averaging {'tRange': [-5, 20], 'baseline_window': (-2, 0), 'response_window': (0, 15)}
```

Homer3/AnalyzIR 只识别 `lpf/hpf/Order`、`DPF`、`tRange`；flow 的真实参数挂在无人读取的 `h_freq/l_freq/ppf/...` 键上。于是：

- 高截止被固定为 0.5 Hz（实际 0.2 Hz，差 2.5 倍），低截止 0.01（恰好等于示例默认值，掩盖了问题）；
- `DPF` 恒为 `[6, 6]`，忽略 `ppf`（示例 6.5）；
- 块平均窗口恒为 `[-5, 20]`，忽略 `(-2, 15)`；
- `write_homer3_mapping_report` 只输出 atom→函数名，不输出参数，用户无法从报告发现差异。

该 JSON 是仓库宣称的“Homer3 兼容、可外部复现”产物（模块 docstring），结果外部重放的是与 flow 不同的预处理管线，属于静默的科学参数错误。注意 `analyzir_export` 有 `param_mapper`，`homer3_export` 完全没有，属实现不一致。

**最小修复**：给 `ATOM_TO_HOMER3` 的每个条目加 `param_mapper`（可复用 `analyzir_export._r_bandpass_params` 的映射思路），只输出 Homer3 参数名；删除 `**params` 直通，对无法映射的键收集为 warnings/`unmapped_params`。对 `ppf → DPF` 这种有损映射显式告警（单值 ppf 无法表达双波长 DPF）。

---

## 2. [高] Homer3 `.cfg` 位置参数被整段丢弃，导入的 atom 只剩默认参数

**位置**：`fnirs_flow/adapters/homer3_import.py:417-418`（解析入口在 `:299`；对比 `parse_homer3_process_func` 在 `:375` 用了 `_positional_to_dict`，`.cfg` 分支没有）

**关键代码**：
```python
# Positional format - return as list wrapped in dict
values = [_try_parse_value(v.strip()) for v in raw.split(",")]
return {"positional": values}
```

**触发条件**：`.cfg` 中使用位置参数，例如本仓库测试自己写的
`[data] = hmrR_BandpassFilt(data, 0.5, 0.01, 2)`、`[data] = hmrR_OD2Conc(data, [6, 6])`。

**实际后果**（已复现）：

```
IMPORT hmrR_BandpassFilt {'method': 'bandpass'}      # 0.2/0.01 截止频率全部丢失
IMPORT hmrR_MotionCorrectSpline {'method': 'spline'} # p/FrameSize/Weight 全部丢失
IMPORT hmrR_OD2Conc {}                               # DPF 丢失
```

`_parse_homer3_params` 在无 `=` 时返回 `{"positional": [...]}`，而 `_map_bandpass_params`/`_map_bll_params` 只查 `lpf/hpf/DPF`，于是 mapper 返回空 dict，atom 以默认参数进入 flow，`warnings` 没有任何记录；首参 `data` 句柄也没有剥离。即便写成命名参数，mapper 仍会静默丢弃 `Order`、spline 的 `Weight`、`FrameSize` 以外的信息（`_map_spline_params` 只映射 p/FrameSize）。

**最小修复**：`.cfg` 路径在 `_parse_homer3_params` 后先剥离首参 `data`/`d` 句柄，再复用 `_positional_to_dict(func_name, values)`；mapper 返回后把未消费的键写入 `result.warnings`。同时给 cfg 加注释行过滤（`%` 开头），避免把被注释掉的步骤导入成活动 atom。

---

## 3. [高] 时间规整用 N×N 稠密矩阵计算最近距离，常规记录即可能 OOM

**位置**：`fnirs_flow/adapters/processed_hb_mne_bridge.py:52`（`regularize_processed_hb_time`，由 `execution/processed_hb_pipeline.py:476` 每条记录调用）

**关键代码**：
```python
count = int(np.floor((native[-1] - native[0]) * sfreq)) + 1
target = native[0] + np.arange(count) / sfreq
nearest = np.min(np.abs(target[:, None] - native[None, :]), axis=1)
max_deviation = float(np.max(nearest))
```

**触发条件**：任意长度正常的记录；`sfreq` 默认 = 1/median_dt，因此 `count ≈ n`。或调用方把 `target_sfreq_hz` 设得比原生采样率高（配置来自 `preset["time_regularization"]`，无上界校验）。

**实际后果**：`target[:, None] - native[None, :]` 分配 `count × n` 的 float64，外加中间数组。实测 n=3000 时 `tracemalloc` 峰值 144 MB（两个 3000² 数组），0.02 s 仅是分配+归约时间；20 分钟 @10 Hz（n≈12000）约 **2.3 GB** 峰值，常见笔记本/容器会被 OOM kill。`max_interpolation_deviation_s` 闸门在分配**之后**才检查，所以恶意/误配的 `target_sfreq_hz`（如 1e4 Hz）会先耗尽内存再报错。此外 n=1 时 `np.max(np.abs(dt - median_dt))` 对空数组抛 `ValueError: zero-size array`，不走结构化错误。

**最小修复**：用 `idx = np.searchsorted(native, target)` 取左右两邻点，`nearest = np.minimum(|target-native[idx-1]|, |target-native[idx]|)`，O(n log n)、O(n) 内存；对 `count` 设上限（如 `count <= 10 * n`），并显式拒绝 `n < 2`。

---

## 4. [高] 定位投影导入的输出文件名只由 group_id 决定，多个 CSV 静默互相覆盖

**位置**：`fnirs_flow/adapters/localization_import.py:132-135`（`import_projection_coordinate_csv`；调用方 `execution/group_executor.py:229-243` 传共享的 `outdir/derivatives/localization`）

**关键代码**：
```python
safe_stem = _safe_stem(coordinate_set)          # coordinate_set = coordinate_set_id or group_id or source.stem
csv_path = output_path / f"{safe_stem}_projected_mni_channels.csv"
json_path = output_path / f"{safe_stem}_projected_mni_channels.json"
manifest_path = output_path / f"{safe_stem}_projection_import_manifest.json"
```

**触发条件**：group 运行中对多个来源 CSV 调用该 atom，且这些文件的 `group_id` 相同（列名即 group_id，跨被试常量很常见），或模板里配置了同一个 `coordinate_set_id`。

**实际后果**（已复现）：对 `sub-01.csv`、`sub-02.csv`（同 `group_id=GROUP_A`）依次导入，第二次写入与第一次完全相同的三个路径；第一次的标准化 CSV/JSON/manifest 被覆盖，而第一次 atom 的 `artifact_paths`/manifest 仍指向同一路径——`derivatives` 中只剩最后一个文件的内容，第一个被试的数据无告警丢失。并发 group 执行时两个 atom 还会同时 `write_text` 同一路径，可能写出半截 JSON。`nirsspm_projection.py:143-146` 使用同一命名模式（`coordinate_set = coordinate_set_id or group_id or source.stem`），同样受影响。

**最小修复**：输出 stem 追加来源标识（`source.stem` 或文件 sha256 前 8 位；若 `coordinate_set_id` 已显式配置则再拼 atom id），或在目标已存在时抛 `FileExistsError`；写入改为临时文件 + `os.replace` 原子替换。

---

## 5. [中高] vendor processed-Hb 的 HbT 非有限值绕过闸门，QC/provenance 仍报 pass

**位置**：`fnirs_flow/adapters/vendor_processed_hb.py:182-186`（有限性闸门只覆盖 hbo/hbr）与 `:247`（hbt_status 只看有限性）、`:282`（parser_status 硬编码 "pass"）

**关键代码**：
```python
finite_channels = np.isfinite(
    numeric_values[:, [fields[(number, chrom)] for number in channels_numbers for chrom in ("hbo", "hbr")]]
)
if not finite_channels.all():
    raise ProcessedHbParseError("NONFINITE_UNRESOLVED: HbO/HbR data contain non-finite values")
```
```python
hbt_status = "pass" if np.isfinite(err).all() else "fail"
```

**触发条件**：`totalHb` 列出现 `nan`/`inf`（`float("nan")` 不抛 `ValueError`，前面逐格 `float()` 的 try/except 拦截不到）。

**实际后果**（已复现）：`hbt_validation` 返回 `[[0.05 0.05 nan 0.05]]`，`ParserQC.status="pass"`、`warnings=()`，`provenance.parser_status="pass"`，只有 `hbt_check_status="fail"`、`hbt_mae/rmse=nan`。直接 API/CLI（`fnirs-flow split-processed-hb`）消费者拿到含 NaN 的 HbT 继续处理；flow 管线随后用 `nan > tol` 得到 NaN，`nan <= max` 为 False 而把记录以 `HBT_TOLERANCE_EXCEEDED` 排除，错误归因成“HbT 超出容差”而不是“数据非有限”，且 `observed_value` 写成 NaN（JSON/CSV 中出现非规范 NaN）。另外 `hbt_check_status` 的语义只是“有限”，完全不看 `hbt_mae` 容差，命名与对外契约不符。

**最小修复**：把 hbt 列并入 `finite_channels`（存在时一并 raise `NONFINITE_UNRESOLVED`）；`ParserQC.status`/`parser_status` 由 warnings/fail 状态派生（>=warn 时不写 pass）；`hbt_check_status` 按容差给出 `pass/fail/unavailable`，或改名 `hbt_finite_status`。

---

## 6. [中] AnalyzIR 导入的参数解析会静默丢失位置参数、截断科学计数法

**位置**：`fnirs_flow/adapters/analyzir_import.py:238`（`_extract_r_param` 数值正则）与 `:133-147`（bandpass mapper 只读命名参数；`:375` 只剥离 data 句柄）

**关键代码**：
```python
pattern = rf"{param_name}\s*=\s*([-+]?\d*\.?\d+)"
match = re.search(pattern, r_params)
```
```python
lpf = _extract_r_param(r_params, "lpf")
hpf = _extract_r_param(r_params, "hpf")
```

**触发条件**：
1. R 脚本使用模块 docstring 自己声明支持的位置参数：`data <- hmrR_BandpassFilt(data, 0.5, 0.01)`；
2. 参数使用科学计数法：`lpf=1e-3`、`hpf=1.5e-2`。

**实际后果**（已复现）：

```
hmrR_BandpassFilt {'h_freq': 1.0, 'l_freq': 0.01, 'method': 'bandpass'}   # 1e-3 被截成 1.0
hmrR_BandpassFilt {'method': 'bandpass'}                                  # 位置参数全部丢失
```

第一种情况把 0.001 Hz 的高截止读成 1.0 Hz（1000 倍），第二种把 0.5/0.01 两个截止频率整段丢弃，均无 warning；导入得到的 pipeline 与源分析参数不同，且 `write_import_report` 只列函数名，无法发现。JSON 路径同样走这些 mapper（`parse_analyzir_json` 把 dict 转成 R 字符串），`_to_r_value` 对 `1e-05` 这类 float 也会生成科学计数文本，触发同一截断。

**最小修复**：数值正则改为 `[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?` 并校验转换失败；为每个函数建立位置参数顺序表（剥离 `data`/`d` 首参），与 `homer3_import._positional_to_dict` 保持一致；解析不到任何已知参数时写入 warnings，而不是静默返回默认值。

---

## 7. [中] 生成的 AnalyzIR R 脚本未做字符串转义/引用：脚本语法被破坏且存在 R 代码注入

**位置**：`fnirs_flow/adapters/analyzir_export.py:221-222`（列表参数逐元素 `str()`）与 `:247`（路径直接插入 R 字符串字面量）

**关键代码**：
```python
elif isinstance(val, list):
    r_vec = ", ".join(str(v) for v in val)
    parts.append(f"{key}=c({r_vec})")
```
```python
script.data_load_cmd = f'data <- load("{data_path}")'
```

**触发条件**：`atoms` 中含字符串列表参数（`estimate_contrast` 的 `contrasts: ["A>B"]` 是 registry 默认形态），或 `data_path`/`output_dir` 来自用户输入且含 `"`、`\`、换行。

**实际后果**（已复现）：

```r
data <- load("my "quoted" data.snirf")          # 语法破坏
data <- hmrR_GLM(data, contrasts=c(A>B))        # 未加引号，A>B 被当成符号/比较，语法或语义错误
```

生成的 `fnirs_pipeline.R` 由 CLI `export-analyzir` 写出、通常由用户在 R 中执行：路径含引号时脚本直接无法解析；更严重的是路径/参数中可注入任意 R 表达式（如 `"); system("..."); #`），构成代码注入。附带问题：R 的 `load()` 只读 `.RData/.rda` 并返回已加载对象名的字符向量，`data` 变成字符向量而非数据，且根本无法加载 SNIRF，因此脚本即使语法正确也不是可运行产物。

**最小修复**：统一 R 字面量编码（双引号字符串转义 `\`、`"`、换行，或 `shQuote`）；列表中的字符串元素逐个引用；改用与数据格式匹配的读取函数；生成后用 `Rscript -e 'parse(...)'` 做语法校验，失败即报错而不是写盘。

---

## 8. [中低] `build_design_matrix`/`estimate_contrast` 被折叠成三个顺序 `hmrR_GLM` 调用（疑似外部 API 不接受这些参数）

**位置**：`fnirs_flow/adapters/analyzir_export.py:108-122`

**关键代码**：
```python
"first_level_glm": {"func": "hmrR_GLM", "params": {}, ...},
"build_design_matrix": {"func": "hmrR_GLM", "params": {}, ...},
"estimate_contrast": {"func": "hmrR_GLM", "params": {}, ...},
```

**触发条件**：标准分析链 `build_design_matrix → first_level_glm → estimate_contrast`。

**实际后果**（已复现生成脚本）：

```r
data <- hmrR_GLM(data, hrf_model="glover")
data <- hmrR_GLM(data, method="OLS")
data <- hmrR_GLM(data, contrasts=c(A>B))
```

flow 的一个 GLM 阶段被展开为三次 GLM 调用：第二次起把 GLM 结果当作输入数据，`hrf_model`/`method`/`contrasts` 也不是 `hmrR_GLM` 的参数（Cedalion/AnalyzIR 侧参数集本仓库未验证，标注「疑似」）。结果要么脚本运行失败，要么重复拟合出与 flow 不同的统计结果；而 `write_analyzir_mapping_report` 将三步都标记为 Mapped，没有“已合并/不可映射”的提示。

**最小修复**：在 `convert_flow_to_analyzir` 中把 `build_design_matrix`/`estimate_contrast` 识别为 GLM 的配置片段，合并进单个 `hmrR_GLM` 步骤；无法合并时归入 `unmapped_atoms` 并在报告中说明。

---

## 9. [中低] 后端 `load()` 只捕 ImportError/AttributeError，导入期错误原样穿透且根因丢失

**位置**：`fnirs_flow/adapters/backend_registry.py:196-204`（`load`）与 `:215-219`（`create` 抛出的 `BackendLoadError` 无 cause）

**关键代码**：
```python
try:
    module = importlib.import_module(module_path)
    backend_class: type[BackendProtocol] = getattr(module, class_name)
    ...
except (ImportError, AttributeError) as e:
    logger.warning(...)
    return None
```

**触发条件**：backend 模块在 import 期抛出非 `ImportError`/`AttributeError` 的异常，例如 adapter 依赖的本机库缺失（`OSError`）、模块级初始化 `RuntimeError`/`ValueError`。此时 `find_spec` 仍能定位模块，`is_available()` 返回 True。

**实际后果**（已用临时包复现）：`registry.is_available("broken")` 返回 True；`registry.load("broken")` 让 `OSError: libfoo.so missing` 直接穿透；`create()` 也原样抛出。`execution/orchestrator_impl.py::_create_backend_adapter` 只把 `BackendNotAvailableError`/`BackendLoadError`/`ValueError` 转成结构化 `ImportError`，因此用户得到未包装的 traceback 而不是“backend 加载失败/请重装”的指引；而若走 `load()` 返回 None 的路径，`create()` 抛出的 `BackendLoadError` 的 `cause` 为 None，最初的 OSError 只留在日志里，结构化错误丢失根因。`describe()` 同时报告 `is_available=True` 与随后 `create()` 失败，能力声明与实际可加载性不一致。

**最小修复**：`load()` 捕获 `Exception`，保存并随 `BackendLoadError(cause=...)` 抛出（或记录 last_error）；`create()` 透传 cause；`is_available` 至少评估模块可导入性（或把导入期失败缓存为 not-available），避免“可用但加载失败”的矛盾状态。

---

## 10. [低中] NIRS-SPM header 检查报告错误推断通道数、丢弃整数波长，且 issues 仍为空

**位置**：`fnirs_flow/adapters/nirs_spm_tools.py:304`（通道数启发式）与 `:297`（波长只匹配小数）

**关键代码**：
```python
if measurement_columns:
    inferred_channels = measurement_columns // (3 if measurement_columns % 3 == 0 else 2)
```
```python
wavelengths.extend(float(value) for value in re.findall(r"\d+\.\d+", line))
```

**触发条件**：测量列数能被 3 整除但实际是每通道 1 列（或每通道 2 波长）；波长写成整数（`Wavelength 760 850`）。

**实际后果**（已复现）：12 个测量列、header 里 6 个 `(1,1)…(6,6)` 通道对的文件，报告 `inferred_channels=4`（实际 6，`3 if %3==0 else 2` 假设每通道 3 个 chromophore 列）；`wavelengths=[]`（`\d+\.\d+` 不匹配整数 760/850）；`issues=""`，即报告把该文件标为“valid header”，`valid_headers` 计数包含它。下游若依赖该报告做通道数/波长 QC，会拿到错误元数据且无告警（该函数不涉及信号，因此是元数据错误而非数值损坏）。

**最小修复**：通道数优先取 header 中的 `(x,y)` pair 数量或 `[Channels]`/`Channels=` 段；列数启发式不可整除/存在歧义时输出 `None` 并加 issue（如 `channel_inference_ambiguous`）；波长正则改为 `\d+(?:\.\d+)?`，并对缺失波长加 `wavelengths_not_found` issue。

---

## 附：审计中确认无问题的点（避免重复排查）

- `shimadzu_layout`：对二进制/非法 INI 均 fail-closed，`interpolation=None`，未发现可利用缺陷（但恒返回 `channels: []`，属未完成能力而非缺陷）。
- `backend_compatibility`：仅做静态版本冲突判定，逻辑与依赖 profile 一致。
- `cedalion_io` / `cedalion_capabilities`：生产代码无调用（仅集成测试使用），未发现可触达的真实缺陷；`glm_fit_with_uncertainty` 与 `glm` 共用 `fit` 属于能力重复，但没有消费者，未列条。
- `processed_hb_split`：形状/标签对齐校验充分；`npz` 通过文件句柄写入的注释与实际行为一致。
- `nirs_spm_tools` 其余两个函数（inventory、probe_layout_split）路径与列校验完整。
