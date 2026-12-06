# registry-lib 只读审计（fnirs-flow v1.3.0）

范围：`methodatom_library.py`、`local_atoms.py`、`atom_templates.py`、`node_templates.py`、`node_library.py`、`methods.py`、`validators.py`，并抽查 `fnirs_flow/registry/methodatom_lib/`。
方式：全文阅读 + 只读 Python 片段复现；未修改仓库其他文件，未运行 pytest，未联网。

数据抽查：`method_atoms.csv` 28 列/114 行，无重复 `atom_id`、无多/少列；`atom_evidence_links.csv` 3222 行、114 个 atom 全覆盖、无悬空 `method_atom` 链接。主要缺陷在加载、注册与校验逻辑。

---

## 1. [严重] v1.3.0 的 10 个模板在注册表重建时被整体丢弃

**位置**：`fnirs_flow/registry/node_templates.py:2326`（定义于 `2157-2310`，先由 `2312-2322` 加入）

**触发条件**：导入 `node_templates`、调用 `create_builtin_library()` 或请求 `/api/atom-templates`。

**实际后果**：`discover_method_atom_templates(globals())` 只收集模块顶层的 `MethodAtomTemplate` 实例，忽略列表容器（`node_library.py:311-334`）。`PROCESSED_HB_V130_TEMPLATES` 中的 10 个对象只在列表里，末尾切片赋值将它们全部擦除。实测 `library.get()` 对以下模板全部返回 `None`：

```
ingest_frozen_window_set, join_channel_annotation_table,
evaluate_processed_hb_window_qc, aggregate_window_modality_availability,
extract_processed_hb_channel_window_features, freeze_processed_hb_feature_artifacts,
write_processed_hb_ml_derivatives, nested_grouped_regression,
validate_information_boundary, run_continuous_vas_models
```

UI 无法选择/创建这些 v1.3.0 原子；引用这些 `template_id` 的 flow 在 `create_atom` 时得到 `None`。执行层虽手工注册了 handler，但没有模板和端口契约。

```python
# node_templates.py:2312-2322 / 2324-2327
ALL_NODE_TEMPLATES.extend([..., *PROCESSED_HB_V130_TEMPLATES])
...
ALL_NODE_TEMPLATES[:] = discover_method_atom_templates(globals())
ALL_NODE_TEMPLATES.extend(ACQUISITION_TEMPLATES)
```

**最小修复**：重建后追加 `ALL_NODE_TEMPLATES.extend(PROCESSED_HB_V130_TEMPLATES)` 并校验 ID；或把 10 个对象提升为模块级变量。增加“所有声明容器中的 template_id 都能在 library 中取到”的测试。

---

## 2. [高] 场景校验用 `atom_type` 对比模板 ID 词汇，正确流程固定产生 7 条 high 误报

**位置**：`fnirs_flow/registry/validators.py:37-40`

**触发条件**：调用 `validate_scenario_constraints(flow, "task")`，包括公共 `validate_flow(..., scenario_id=...)` 路径。

**实际后果**：场景 required 填的是模板 ID（`dataset_discovery`、`study_design`、`event_extraction`、`filtering`、`beer_lambert_law`、`design_matrix`、`contrast` 等），这里却只收集 `atom.atom_type`。用 `create_atom` 生成完整 task flow 后，实测仍返回 7 条 `high`：

```
dataset_discovery, study_design, event_extraction, filtering,
beer_lambert_law, design_matrix, contrast
```

反过来，`ml_model` 模板 atom_type 为 `ml_classification`，永远无法满足 machine_learning 场景要求。docstring 声称“fallback to legacy node type”，代码中无任何 fallback。

```python
# validators.py:37-40
atom_types = {atom.atom_type for atom in flow.flow_atoms}
required_types = scenario.required_atom_types or scenario.required_node_types
for required_type in required_types:
    if required_type not in atom_types:
```

测试 `tests/test_scenarios.py:76-84` 用 `FlowNode(atom_type=<template_id>)` 手工构造 flow，恰好绕开真实 atom_type，掩盖了该问题。

**最小修复**：匹配 `{atom.atom_type, atom.template_id}` 两个集合，或把 required 语义改为 atom_type/operation 并建立模板 ID→atom_type 映射；用 `create_atom` 生成 flow 补集成测试。

---

## 3. [高] 内建 ML 原子的数据泄漏校验永远不触发，且漏掉 `random`/`trial_wise`

**位置**：`fnirs_flow/registry/validators.py:160-168`（相关 `node_templates.py:31`、`:1381`）

**触发条件**：通过 `ML_MODEL`/`SVM_MODEL` 等模板创建 ML 原子，设置 `config["split_strategy"]="random_trial_split"`，或在 UI 选择模板 options 中的 `random`/`trial_wise`。

**实际后果**：`if atom.atom_type == "ml_model"` 对真实模板永远为假，因为 `ML_MODEL.atom_type == "ml_classification"`。实测：

- 真实 `ml_model` 模板原子，`split_strategy="random_trial_split"` → 无 `ml-leakage-risk`；
- 手工 `FlowNode(atom_type="ml_model")` → 出现 fatal `ml-leakage-risk`。

此外 `prohibited` 集合只有 `random_trial_split`/`random_window_split` 及其短形式，而 `COMMON_PARAMETER_OPTIONS["split_strategy"]` 允许 `random` 和 `trial_wise`，这两个泄漏风险取值永远不会被标记。

```python
# validators.py:160-168
if atom.atom_type == "ml_model":
    split = atom.config.get("split_strategy", "")
    prohibited = scenario.constraints.get("prohibited", [])
    prohibited_expanded = set(prohibited)
    for p in prohibited:
        if p.endswith("_split"):
            prohibited_expanded.add(p[:-6])
```

**最小修复**：按 `template_id == "ml_model"`（或 operation/category）识别 ML 模型；把 `random`、`trial_wise` 加入 prohibited；测试使用 `create_atom` 而非手工 atom_type。

---

## 4. [高] 本地 `.py` 语法错误 / 元数据非 mapping 会让注册表刷新和 API 启动直接崩溃

**位置**：`fnirs_flow/registry/local_atoms.py:59`（`ast.parse`）、`:116`（`metadata` 强转）、`:134`（捕获元组）

**触发条件**：`~/.fnirsflow/atoms`（或 `FNIRS_LOCAL_ATOM_DIR`）下任一 `.py` 有语法错误；或 JSON 的 `"metadata"` 为整数等非 mapping。

**实际后果**：`ast.parse` 抛 `SyntaxError`，`dict(record.get("metadata") or {})` 抛 `TypeError`，二者都不在 `except (OSError, ValueError, json.JSONDecodeError)` 中。异常冒泡到 `refresh_method_atom_templates`；`fnirs_flow/api/app.py` 的 lifespan 启动时调用它，因此一个损坏的用户本地文件会让 API 无法启动。实测：

- `bad.py` 内容 `METHOD_ATOM = {this is not python` → `SyntaxError`；
- `{"template_id":"x",...,"metadata":5}` → `TypeError: 'int' object is not iterable`。

```python
# local_atoms.py:59
tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
# :134
except (OSError, ValueError, json.JSONDecodeError) as exc:
# :116
metadata = dict(record.get("metadata") or {})
```

**最小修复**：逐文件捕获 `SyntaxError`/`TypeError`（或 `Exception`）并附 path 记录到 `errors`；`metadata` 先校验 `isinstance(..., dict)`。

---

## 5. [中高] 单个本地文件失败会丢弃所有有效本地原子，并把旧缓存继续留在注册表

**位置**：`fnirs_flow/registry/atom_templates.py:101-104`、`:124-125`

**触发条件**：本地目录中任一文件 JSON/Pydantic 校验失败；尤其是之前成功加载过本地原子后，用户替换了其中一个文件为坏文件。

**实际后果**：`if local_discovery.errors:` 只赋值 `local_errors`，整个 `else` 分支（包括 `LOCAL_METHOD_ATOM_TEMPLATES[:] = local_templates` 和 `_LOCAL_LIBRARY_STATE = local_state`）被跳过。随后 `raw_combined` 仍使用旧 `LOCAL_METHOD_ATOM_TEMPLATES`：

- 首次启动：同目录中合法文件的原子也被全部忽略（实测 good.json + bad.json → `local_templates=0`）；
- 已有旧状态：被删除/改坏的本地原子继续出现在 `ALL_METHOD_ATOM_TEMPLATES`、API 列表和执行中（实测先 good 后坏 → `local_demo` 仍在 ALL）。

```python
# atom_templates.py:101-104 / 124-125
if local_discovery.errors:
    local_errors = local_discovery.errors
else:
    ...
    LOCAL_METHOD_ATOM_TEMPLATES[:] = local_templates
    _LOCAL_LIBRARY_STATE = local_state
```

**最小修复**：始终用本次成功解析出的 templates 更新 `LOCAL_METHOD_ATOM_TEMPLATES` 和 `_LOCAL_LIBRARY_STATE`，错误单独累加返回并清理失效 ID。

---

## 6. [中] 本地原子会被静默合并进同 operation 的内建模板并“消失”

**位置**：`fnirs_flow/registry/atom_templates.py:43-73`（调用点 `:126-131`）

**触发条件**：本地模板与内建模板 `category` 相同、`operation` 相同、ports 相同、`default_config` 相同，例如用户复制/包装 TDDR。

**实际后果**：`_merge_compatible_operation_templates` 不区分 `origin`，把本地模板当作“证据变体”并入 canonical；`merged_template_ids` 只是返回值，没有别名解析，本地 `template_id` 从 `ALL_METHOD_ATOM_TEMPLATES` 消失。实测本地 `my_tddr`（operation=`tddr`，端口/default 与 `tddr_motion_correction` 相同）刷新后：

```
merged_template_ids = {'my_tddr': 'tddr_motion_correction'}
library.get('my_tddr') is None
```

本地实现、来源和 readiness 不会生效；引用该 ID 的 flow 在创建时得到 `None`。

```python
# atom_templates.py:43-50 / 59-64
template = source.model_copy(deep=True)
operation = str(template.operation or template.atom_type)
...
if ([port.model_dump(...) ...] != [...] or canonical.default_config != template.default_config):
    consolidated.append(template)
```

**最小修复**：只对 `origin == MethodAtomOrigin.EVIDENCE_DERIVED` 合并；本地 `IMPORTED`/`USER_CREATED` 永不合并，或保留本地 ID 作为 alias 并让 `create_atom`/`get` 能解析。

---

## 7. [中] 打包 CSV 缺失时静默返回空库/空证据，整套 literature 功能消失

**位置**：`fnirs_flow/registry/methodatom_library.py:196-198`、`:81-82`

**触发条件**：`method_atoms.csv` 或 `atom_evidence_links.csv` 在打包/安装/自定义路径中缺失或被重命名。

**实际后果**：`load_literature_method_atom_templates` 对不存在的 CSV 直接 `return []`；`_load_evidence_link_refs` 对不存在的 links 直接 `return {}`；没有日志或异常。模块导入时的 `ensure_literature_method_atom_templates_current(force=True)` 仍成功，状态里 `loaded_templates=0`，但 API/UI 只看到空列表。若只有 links 缺失，所有 literature 模板的 `evidence_refs` 变为空（叠加 #8 的 fallback 缺陷），3222 条证据链接全部丢失。

```python
# methodatom_library.py:196-198
path = Path(csv_path)
if not path.exists():
    return []
# methodatom_library.py:81-82
if not path.exists():
    return {}
```

**最小修复**：对包内默认路径缺失时 `raise FileNotFoundError`，至少在 state 中记录 error 并校验加载数量；仅对用户显式提供的可选路径允许缺失。

---

## 8. [中低] `evidence_refs` 的回退逻辑不可达，且链接引用不去重

**位置**：`fnirs_flow/registry/methodatom_library.py:71-76`、`:85-90`

**触发条件**：CSV 的 `evidence_refs` 不是合法 JSON 数组（当前 114/114 行都是普通文本，如 `synthesis_of_extracted_literature`、`Cohen1988`、`Homer3_hmrR_GLM`，无一行是 JSON 数组），或同一 atom 的 `evidence_ref` 在 links 中重复（当前有 7 对重复）。

**实际后果**：`_safe_json(value, [])` 解析失败时已返回 `[]`（list），下面 `if isinstance(refs, list): return [...]` 立即返回空列表，第 75-76 行“把原始文本当作一个 ref”的 fallback 永远不可达。因此：

- links 缺失/不完整时，新 atom 的 `evidence_refs` 静默为空；
- links 存在时 `setdefault(...).append(...)` 不去重，`ATOM_data_import` 实测 224 个 refs 仅 221 个唯一，`ATOM_methods_report` 43→36，证据计数/审计被夸大。

```python
# methodatom_library.py:72-76
refs = _safe_json(row.get("evidence_refs", ""), [])
if isinstance(refs, list):
    return [str(ref) for ref in refs]
ref = row.get("evidence_refs", "").strip()
return [ref] if ref else []
# :90
refs_by_atom.setdefault(target_id, []).append(evidence_ref)
```

**最小修复**：用 `_safe_json(value, None)` 区分“解析失败”和“空列表”，失败时回退原始文本；链接写入用 `dict.fromkeys` 去重；可再按 `target_object_type == "method_atom"` 过滤。
