# fnirs-flow v1.3.0 registry/config 只读审计

- 仓库：`/Users/zileitian/Documents/GitHub/fnirs-flow`（未做 git 操作，未修改仓库文件）
- 范围（完整阅读）：`registry/presets.py`、`scenarios.py`、`risk_rules.py`、`acquisition_presets.py`、`acquisition_templates.py`、`dependency_profiles.py`、`evidence_config.py`、`evidence_store.py`、`combat_diagnostics.py`
- 方法：源码静态审阅 + 在 `/Volumes/新加卷/fnirs-flow-dev/.venv-atoms/bin/python` 下跑最小片段（`HOME=$PWD/.tmp/home`），未联网、未跑 pytest
- 环境：Python 3.12.14；仓库为 editable 安装

## 结论摘要（按严重度）

| # | 严重度 | 位置 | 问题 |
|---|--------|------|------|
| 1 | 高 | `scenarios.py:48-53,61-72,365-377` | scenario 的 required 类型词表与真实 atom_type/模板 ID 不一致；4/6 内置场景无法生成 draft，且 scenario 校验对合法 flow 产生 7 条 high 假阳性 |
| 2 | 高 | `dependency_profiles.py:77-82` | Cedalion profile 使用 `==1.9.*` / `==2.2.*`，仓库 resolver 不支持通配符，永远判定版本不兼容 |
| 3 | 中高 | `evidence_config.py:132-144,209-216` | `configs/evidence_backed_presets.json` 未打进 wheel/sdist；缺失时静默忽略，且 `sequence=[]` 覆盖模型默认，预处理链为空 |
| 4 | 中 | `combat_diagnostics.py:106-121` | 声明了 biological_covariates 却从不校验 manifest 中是否存在；preflight 返回 ready=True |
| 5 | 中 | `combat_diagnostics.py:66-84` | 只要任一行有 site 就通过检查；缺 site 的行被计为 "unknown" 站点并可满足最小样本数 |
| 6 | 中 | `evidence_config.py:159-163,255-270,361-367` | 设备 ID 用 PresetLibrary 的 `*_defaults` 会静默回退到通用配置（Hitachi 得到 760/850 而非 695/830）；场景列表缺 multi_site，非 resting 场景静默套 task GLM |
| 7 | 中低 | `presets.py:92,146,167` + `ai/draft_generator.py:180` | `applicable_atom_types` 混用 atom_type / 模板 ID / scenario 标签；ML 与 multi-site 默认 preset 实际永不生效 |
| 8 | 低 | `combat_diagnostics.py:82-84,160-161` | 以 run 行数代替 subject 数；`input_subject_count` 实际写入 run 数（部分「疑似」） |
| 9 | 低 | `combat_diagnostics.py:70-75,95,98-100` | harmonization RiskItem 从不写 `code`，公开 typed error codes 永不产出；3-4 样本的 severity=medium 与文档 high 冲突 |
| 10 | 低 | `evidence_store.py:68,87` | 缺/空/带 BOM 的 `record_id` 会破坏记录分组；CSV `year` 被丢弃；缺文件静默返回 0 |

---

## 1. scenario 词表与真实 atom 契约不一致（高）

**位置**：`fnirs_flow/registry/scenarios.py:48-53`, `61-72`, `365-377`；消费方 `validators.py:37-40`、`ai/draft_generator.py:43-46,163-173`

**触发条件**
- 用 `generate_draft_flow("task")` 生成 draft，再以 `validate_scenario_constraints(flow, "task")` / `validate_flow(flow, "task")` 校验。
- 用 CLI `fnirs-flow generate-flow-draft real_world` 或 `... multi_site`。
- 用 `validate_flow(flow, scenario_id)` 的公开校验入口校验任何真实生成的 draft。

**实际后果**
- 真实 draft 的 atom_type 为 `data_import/design/filter/mbll_conversion/first_level_glm`，而 scenario 要求 `dataset_discovery/study_design/event_extraction/filtering/beer_lambert_law/design_matrix/contrast`，校验必然产生 7 条 high 级 `scenario-missing-atom-*`（resting_state 为 4 条），使 scenario 校验不可信。
- `real_world` 要求的 `event_reconstruction`、`multi_site` 要求的 `multi_site_harmonization` 在内置模板库中不存在，draft 直接抛 `ValueError`；`hyperscanning` / `machine_learning` 也因必需输入端口无上游而抛 `ValueError`。CLI 帮助却宣称 6 个场景均可用。
- 单元测试只用手工构造的 `atom_type="filtering"` 等假节点，掩盖了该问题。

**最小修复**
- 把 required 列表统一为真实的 `atom_type`（如 `filter`、`mbll_conversion`、`data_import`、`design`），并在需要区分 design_matrix/contrast 时改用 `template_id` 匹配；或者在校验处建立显式 alias 表并同时匹配 `atom.atom_type` / `atom.template_id` / `atom.operation`。
- 为 real_world / multi_site 补模板或把不可用项移出 required；新增「generate_draft_flow 输出必须通过自身 scenario 校验」的测试。

**关键代码**
```python
# scenarios.py:50-51（旧词表被当作 atom_type 使用）
if not self.required_atom_types and self.required_node_types:
    self.required_atom_types = list(self.required_node_types)
# scenarios.py:67-68（真实库中不存在 atom_type=filtering；bandpass_filter 的 atom_type=filter）
"filtering",
"beer_lambert_law",
```

**证据（实测）**
```
task 7 ['scenario-missing-atom-task-dataset_discovery', ..., '...-contrast']
resting_state 4 ['...-dataset_discovery', '...-filtering', '...-beer_lambert_law', '...-connectivity_analysis']
real_world: ValueError ... unavailable required MethodAtom templates: event_reconstruction
multi_site: ValueError ... unavailable required MethodAtom templates: multi_site_harmonization
hyperscanning/machine_learning: ValueError ... requires inputs not available in the built-in draft path
```

---

## 2. 依赖 profile 的通配符版本说明符被 resolver 判为不兼容（高）

**位置**：`fnirs_flow/registry/dependency_profiles.py:77-82`；解析逻辑 `fnirs_flow/dependencies/resolver.py:249-284`

**触发条件**
- 任意 atom 声明 `dependency_profile_id="cedalion-26.5"`，执行 `fnirs-flow deps resolve ...` 或 `POST /api/projects/{id}/dependencies/resolve`。
- 即便隔离环境中安装的是精确匹配的 mne 1.9.x / numpy 2.2.x。

**实际后果**
- `_check_version_match` 对 `==1.9.*` / `==2.2.*` 在 `int("9.*")` 处抛 `ValueError`，被 `except (ValueError, IndexError)` 捕获后 **fail closed**，永远返回 `False`。
- 结果：mne/numpy 被标为 `INCOMPATIBLE_VERSION`，plan 为 `APPROVAL_REQUIRED`，环境动作建议「Upgrade ... to ==1.9.*」（同一个不可能满足的说明符），Cedalion 永远无法进入 `SATISFIED/READY_TO_EXECUTE`。
- 该错误不会抛异常，只在 dependency_plan.json 中体现，容易被忽略。

**最小修复**
- 改为 PEP 440 可解析的区间：`>=1.9,<1.10`、`>=2.2,<2.3`；或在 resolver 改用 `packaging.specifiers.SpecifierSet` 并加 `==X.Y.*` 测试。
- 顺带核对 `environment_strategy="isolated_backend_env"` 与 resolver 只检查当前解释器环境这一矛盾（疑似设计缺陷：主环境 mne 1.12 必然与 profile 的 1.9 冲突）。

**关键代码**
```python
PackageRequirement(distribution="mne", import_name="mne", version_specifier="==1.9.*", source="pypi://mne"),
PackageRequirement(distribution="numpy", import_name="numpy", version_specifier="==2.2.*", source="pypi://numpy"),
```

**证据（实测）**
```
_check_version_match("1.9.0", "==1.9.*") -> False
_check_version_match("2.2.3", "==2.2.*") -> False
_check_version_match("26.5.1", "==26.5.1") -> True
```

---

## 3. evidence 配置未随包分发，缺失时静默降级为空预处理链（中高）

**位置**：`fnirs_flow/registry/evidence_config.py:126-144`, `209-216`；打包配置 `pyproject.toml:117-127`

**触发条件**
- 以 wheel 或 sdist 安装（非 editable / 非仓库根运行）后调用 `ConfigManager()`（默认路径 `Path(__file__).parent.parent.parent / "configs"`）。
- 或显式传入一个不存在/拼错的 `config_dir`。

**实际后果**
- `[tool.hatch.build.targets.wheel] packages=["fnirs_flow"]` 和 sdist include 列表都不含根目录 `configs/`，安装后默认路径指向 `site-packages/configs`，文件不存在。
- `_load_presets` 用 `if preset_file.exists()` 静默跳过，无日志/异常，`self._presets={}`。
- `get_preprocessing_config` 用 `preset.get("sequence", [])` 显式传入空列表，覆盖 `PreprocessingConfig` 的非空默认，返回 `sequence=[]`；调用方按此编排会得到「零预处理步骤」，且 QC/analysis/ML 全部静默使用硬编码默认值，配置修改永远不生效。
- `test_init_with_default_dir` 断言 `_config_dir.exists()`，只在源码树中通过，安装环境下不成立。

**最小修复**
- 把 JSON 放进包内资源（参考 `fnirs_flow/resources/presets/vendor_processed_hb_v1.json`），用 `importlib.resources.files(...)` 读取；文件缺失时显式报错（或明确走模型默认，但不要用 `[]` 覆盖默认 sequence）。
- 补「安装包环境下 ConfigManager 可取到 presets」的测试。

**关键代码**
```python
preset_file = self._config_dir / "evidence_backed_presets.json"
if preset_file.exists():
    with open(preset_file, encoding="utf-8") as f:
        data = json.load(f)
        self._presets = data.get("presets", {})
...
sequence=preset.get("sequence", []),
```

**证据（实测）**
```
ConfigManager(config_dir=<empty tmp>).get_preprocessing_config("task").sequence -> []
ConfigManager().get_device_list() -> ['standard_cw_fnirs', 'nirx_nirscout', 'hitachi_etg4000', 'nirx_nirsport']
```
（第二行只在源码树成立；wheel 中应为 `[]`。）

---

## 4. ComBat preflight 不校验声明的协变量是否存在（中）

**位置**：`fnirs_flow/registry/combat_diagnostics.py:106-121`（文档承诺见 `44-48`）

**触发条件**
- 调用 `validate_combat_preflight(manifest, biological_covariates=["age","sex"])`，但 `subject_session_runs` 的每一行都没有 `age`/`sex` 键（或值为空）。
- 生产路径 `group_executor.py:366-380` 也会把 role-map 推导出的协变量名直接传入。

**实际后果**
- 代码只把传入列表回显到 `covariate_summary`，从不检查 run 字典；`ready` 只由 fatal 决定，因此返回 `ready=True`。
- 下游 ComBat 会认为需要保留 age/sex，但数据里没有，最终要么在 harmonization 阶段报错，要么静默丢失协变量，preflight 的「Biological covariates are declared」检查形同虚设。

**最小修复**
- 对每个协变量检查所有（或至少存在 site 的）run 是否含非空值；缺失则追加 high/fatal `RiskItem`（如 `combat-missing-covariate-<name>`）并设置 `ready=False`（或至少 high + ready=False，按产品策略）。

**关键代码**
```python
result.covariate_summary = {
    "declared_covariates": biological_covariates,
    "n_covariates": len(biological_covariates),
}
if not biological_covariates:  # 仅检查列表非空，未检查 runs
```

**证据（实测）**
```
runs = [{"subject": f"sub-{i:02d}", "site": "site_A"} for i in range(6)]
validate_combat_preflight(..., biological_covariates=["age","sex"])
-> ready=True, covariate_summary={'declared_covariates': ['age','sex'], ...}
```

---

## 5. 缺失 site 的行被当作 "unknown" 站点并可通过 preflight（中）

**位置**：`fnirs_flow/registry/combat_diagnostics.py:66-84`（另见 `128` 的 group 处理）

**触发条件**
- manifest 中只有部分行含 `site` 字段（`has_site = any(...)` 即通过），或 site 值存在但为空串/None。
- 缺失行数 ≥ `min_samples_per_site`（默认 5）。

**实际后果**
- 缺 site 的行被计为名为 `"unknown"` 的站点（空串/None 也会成为独立 site），preflight 仍返回 `ready=True`；只要 unknown ≥ 5，连 few-samples 风险都没有。
- 下游 ComBat 会把这些「未知站点」当作一个真实 site 做 harmonization，污染 site 效应估计，且诊断报告会把 unknown 当成站点计数。

**最小修复**
- 把「每个 run 必须有非空 site」作为硬条件：缺失即 fatal `harmonization-site-missing` 并 return；不要把缺省值当成站点。
- 若需要统计未知 site，单独计入 `missing_site_runs`，不参与 site_counts。

**关键代码**
```python
has_site = any(site_field in run for run in runs)   # any，而非 all
...
site = run.get(site_field, "unknown")
site_counts[site] = site_counts.get(site, 0) + 1
```

**证据（实测）**
```
5 行 site=A + 7 行无 site -> ready=True,
site_summary={'n_sites': 2, 'site_counts': {'A': 5, 'unknown': 7}, 'total_runs': 12}
```

---

## 6. evidence_config 的设备/场景词表与注册表脱节，未知键静默回退（中）

**位置**：`fnirs_flow/registry/evidence_config.py:159-163`, `255-270`, `352-367`

**触发条件**
- 使用 `PresetLibrary` 暴露的 ID 调 `get_acquisition_config(device="hitachi_etg4000_defaults")` / `"nirx_nirscout_defaults"` / `"shimadzu_omm_defaults"`。
- 调 `get_acquisition_config(device=<拼错的名字>)`。
- 查询 `get_scenario_list()` 或 `get_analysis_config("multi_site"|"hyperscanning"|"machine_learning")`。

**实际后果**
- `configs/evidence_backed_presets.json` 的键是 `nirx_nirscout` / `hitachi_etg4000`，而 `presets.py:420-448` 的 preset_id 是 `nirx_nirscout_defaults` / `hitachi_etg4000_defaults` / `shimadzu_omm_defaults`；三者全部落到 `standard_cw_fnirs` 兜底。
- 实测 Hitachi 返回 `wavelengths_nm=[760,850]`（应为 695/830）、`device_brand_model=""`、距离被默认成 30/8 mm；Shimadzu 的 780/805/830 和三波长信息丢失，且 `source_detector_distance_mm=None` 被替换成 30 —— 即「静默产生看似合理但错误的 acquisition 元数据」，会进入报告/下游 MBLL。
- `get_scenario_list()` 只返回 5 个场景，遗漏 `multi_site`；`get_analysis_config` 只有 resting_state 与 task 两个分支，multi_site/hyperscanning/machine_learning 静默拿到 task GLM 参数，而 config 文件中已定义的 `hyperscanning.standard_config` 无任何访问入口。

**最小修复**
- 以 `PresetLibrary` / `ScenarioRegistry` 作为单一事实源，建立 ID 别名映射（如 `*_defaults` → canonical key），未知 device/scenario 抛 `ValueError` 而不是回退。
- `get_scenario_list` 改为从 ScenarioRegistry 生成；补齐 hyperscanning/multi_site 的 analysis 分支或显式拒绝。

**关键代码**
```python
preset = acq_presets.get(device)
if preset is None:
    preset = get_builtin_acquisition_preset(device)
if preset is None:
    preset = acq_presets.get("standard_cw_fnirs", {})  # 静默兜底
```

**证据（实测）**
```
hitachi_etg4000_defaults -> '' [760, 850] 30 8
shimadzu_omm_defaults    -> '' [760, 850] 30 8
get_scenario_list() -> ['task','resting_state','hyperscanning','machine_learning','real_world']
```

---

## 7. preset 的 applicable_atom_types 混用三套词表，默认 preset 实际失效（中低）

**位置**：`fnirs_flow/registry/presets.py:21`, `92`, `146`, `167`, `221`, `337`, `417`；应用逻辑 `fnirs_flow/ai/draft_generator.py:178-181`

**触发条件**
- 以真实 atom_type（`filter`、`signal_qc`、`ml_classification`、`resting_connectivity`）或模板 ID 匹配 preset。
- 用 `generate_draft_flow("machine_learning")`/`"multi_site"` 时检查默认 preset 是否被套用。

**实际后果**
- `applicable_atom_types` 的值分属三套词表：atom_type（`motion_correction`、`short_channel_regression`）、模板 ID（`bad_channel_detection`、`site_level_qc`、`design_matrix`、`connectivity_analysis`）、以及 scenario 计划标签（`filtering`、`multi_site_harmonization`）。
- 结果：`ml_leakage_safe`（目标 `cross_validation`）不会匹配生成计划中的 `ml_model`；3 个 multi_site preset 的目标 `multi_site_harmonization` 不存在于内置库，`site_qc_strict` 的目标 `site_level_qc` 是模板 ID 而非 atom_type（实际为 `signal_qc`），因此 multi-site 场景的默认 preset 全部失效（多站点场景本身也生成失败）；`filtering` 只因 draft_generator 用 scenario 标签当键才偶然生效，按真实 atom_type=`filter` 匹配则全部失效。
- 用户/UI按节点 atom_type 过滤可用 preset 时得到空列表，但没有任何报错。

**最小修复**
- 为 preset 增加显式 `applicable_template_ids` / `applicable_atom_types` 两组，或在单一规范词表（atom_type）上做映射；增加测试：每个 `scenario.default_presets` 至少能匹配生成节点中的一个，且每个 preset 至少匹配一个内置模板。

**关键代码**
```python
applicable_atom_types: list[str] = Field(default_factory=list)
...
applicable_atom_types=["filtering"],          # 实际 atom_type 是 filter
applicable_atom_types=["cross_validation"],   # 计划标签是 ml_model
applicable_atom_types=["multi_site_harmonization"],  # 内置模板无此 atom_type
```

**证据（实测）**
- `ml_leakage_safe` 未被 ML draft 应用（生成的 `ml_model` 配置来自模板默认值）。
- scenario multi_site 的 preset 目标（3 个 `multi_site_harmonization`、1 个 `site_level_qc`）均不是内置 atom_type（`create_builtin_library()` 中无 `multi_site_harmonization`；`signal_qc` 才是站点级 QC 的 atom_type）。

---

## 8. ComBat 以 run 行数代替 subject 数，输出字段命名不符（低，部分疑似）

**位置**：`fnirs_flow/registry/combat_diagnostics.py:82-84`, `86-90`, `160-161`

**触发条件**
- 直接传入 `DataManifest` 形态的 `subject_session_runs`（每个 run 一行，同一被试可能多 session/run）；文档正是这样描述的。
- 生产路径 `group_executor` 传入的是 participant table 投影（通常一被试一行），因此生产路径下该问题可能不显现（标「疑似」）。

**实际后果**
- `count` 按 run 行数累计，同一被试 6 个 run 会让只有 1 个被试的站点通过 `min_samples_per_site=5`；ComBat 的站点样本量前提被高估。
- `generate_combat_output_manifest` 把 `site_summary["total_runs"]` 写进 `input_subject_count`，即使输入正确也是「run 数冒充 subject 数」的元数据错误。

**最小修复**
- 从 run 记录中按 `subject`（或 `subject+session` 策略）去重计数；`ComBatOutputManifest` 同时记录 `input_run_count`，`input_subject_count` 使用去重后的被试数。

**关键代码**
```python
site = run.get(site_field, "unknown")
site_counts[site] = site_counts.get(site, 0) + 1
...
input_subject_count=preflight.site_summary.get("total_runs", 0),
```

**证据（实测）**
```
6 行全部为 subject="sub-01", site="A"
-> ready=True, site_counts={'A': 6}
generate_combat_output_manifest(...).input_subject_count -> 6
```

---

## 9. ComBat 风险项不填 typed code，severity 与公开契约不一致（低）

**位置**：`fnirs_flow/registry/combat_diagnostics.py:69-75`, `95`, `98-100`, `113-116`, `135-139`；契约 `fnirs_flow/validation/error_codes.py:45-47,93-95`（公开文档 `docs/specs/fnirs_flow_public_api.md:213-215`）

**触发条件**
- 任何 ComBat preflight 风险产生时，按 `RiskItem.code` 消费（API/报告/UI 过滤）。
- 站点只有 3-4 个样本时。

**实际后果**
- 公开 typed error codes 定义了 `harmonization-site-missing`(fatal)、`harmonization-site-confounded`(high)、`harmonization-insufficient-samples`(high)，但 combat_diagnostics 创建的 RiskItem 全部不传 `code`，因此这些码在生产中永不产出；前端/下游只能看到自造的 `combat-*` risk_id。
- 3-4 个样本时本地 severity 为 `medium`，而契约中 `harmonization-insufficient-samples` 为 `high`，同一条件两种严重度。

**最小修复**
- 在四类 RiskItem 上设置 `code=ErrorCode.HARMONIZATION_*.value`，severity 从 `ERROR_CODE_SEVERITY` 映射；补断言 code/severity 的测试。

**关键代码**
```python
RiskItem(
    risk_id="combat-no-site-field",
    severity="fatal",
    domain="harmonization",
    message=...,   # 没有 code=
)
```

---

## 10. legacy EvidenceStore CSV 读取：记录分组/年份/缺文件处理（低）

**位置**：`fnirs_flow/registry/evidence_store.py:59-87`（`EvidenceRecord.year` 见 `26-31`）

**触发条件**
- CSV 的 `record_id` 缺列、为空串，或文件带 UTF-8 BOM（Excel 导出）。
- CSV 含 `year` 列。
- 传入不存在的路径。

**实际后果**
- 缺列/BOM：`row.get("record_id", f"rec-{count}")` 每行生成不同 `rec-N`，同一个 paper 被拆成多条记录；空串：所有行归入 `record_id=""` 的单条记录。两种都无告警。
- `year` 从未写入 `EvidenceRecord`，读取后恒为 0；与 `evidence/migration.py:100` 的处理不一致。
- 路径不存在直接 `return 0`，调用方无法区分「空文件」与「路径错误」。

**最小修复**
- 用 `utf-8-sig` 打开；要求 `record_id` 列存在（或固定 fallback 为同一值以保持分组）；把 `year` 纳入 rec dict 并做 int 校验；缺文件时按调用场景抛 `FileNotFoundError` 或返回结构化错误。
- 注意：该类在仓库内无生产调用（仅 tests），影响面有限。

**关键代码**
```python
rid = row.get("record_id", f"rec-{count}")   # 缺列时每行不同
...
for rec in grouped.values():
    self._records.append(EvidenceRecord(**rec))  # rec 不含 year
```

**证据（实测）**
```
带 BOM、record_id 为空 -> [('rec-0', 1 item), ('rec-1', 1 item)]
无 BOM、record_id 为空 -> [('', 2 items)]
```

---

## 未计入 10 条的补充观察

1. **范围外但严重**：`fnirs_flow/registry/node_templates.py:1768-1771` 的 `COMBAT_HARMONIZATION` 模板把 `atom_type` 写成 `"short_channel_regression"`（operation 才是 `combat_harmonization`）。这会让多站点 harmonization 在 atom_type 语义、scenario 匹配和 UI 分组中被当成短通道回归；与 finding 1/7 的 multi_site 问题叠加。建议作为独立缺陷转给 node_templates 负责人。
2. `risk_rules.py`：`BUILTIN_RISK_RULES` 在仓库内无任何消费者（仅 tests 计数），阈值/message 永不渲染；rule_id 与 `validation/error_codes.py` 的公开码不一致（`qc-sci-threshold` vs `qc-sci-below-threshold`、`design-no-contrasts` vs `flow-missing-contrasts`），且 `qc-sd-distance` 模板用米、evidence_config 用毫米。属「注册表已定义但未接线」，未计入正式条目。
3. `presets.py:99-100,128`：`short_channel_regression.regression_method` 与 `real_world_qc.motion_threshold` 在 executor 中没有对应参数（`builtin_handlers.py:146` 读 `method`），手工套用 preset 时静默无效。
4. `evidence_config.py:341-350`：`get_motion_correction_info()` 直接返回内部 `methods` 列表引用，调用方原地修改会污染后续读取；`get_qc_config` 从不传 `max_bad_channel_percentage`。
5. `evidence_config.py:137`：`json.load` 失败会直接抛异常（可接受），但没有 `schema_version` 校验，字段类型错误会在 `.get` 处变成 `AttributeError`。
6. `dependency_profiles.py:39-44`：`get_by_backend` docstring 说「latest profile」，实际返回先注册项；当前每 backend 只有一个 profile，暂无影响，未来多版本会选旧版（疑似）。
7. `evidence_store.py:39-43`：`add()` 抛错实现「只读」，但 `load_from_csv` 仍可重复追加且无去重；`all()` 返回记录对象引用（可被调用方原地修改）。该类无生产调用，影响低。

## 验证记录

- 场景：`generate_draft_flow` 6 个场景逐一调用；task/resting_state 生成后 `load_canonical_flow` + `validate_scenario_constraints` 计数。
- 依赖：`DependencyResolver._check_version_match` 对 profile 中的 6 种 specifier 逐项调用。
- 配置：用临时空目录构造 `ConfigManager` 验证缺文件路径；用仓库 `configs` 验证 device/scenario 解析。
- ComBat：用 3 组最小 manifest 验证协变量缺失、部分 site 缺失、同被试多 run。
- EvidenceStore：用 BOM/空 record_id/缺列 3 种 CSV 验证分组。
- 全程未写仓库文件（除本报告），未联网，未跑 pytest，未执行 git。

## 限制

- `ConfigManager`、`EvidenceStore`、`RiskRuleLibrary` 在仓库内无生产调用者，因此其缺陷主要影响公共 API/安装包使用者，严重度按此折减。
- 未审计范围外执行器/适配器；finding 2 的「resolver 只检查主环境而非 isolated backend env」、finding 1 的「combat_harmonization atom_type 错写」只作为关联线索，未展开验证。
- 「疑似」已明确标注：finding 8 的样本量高估仅在直接使用 DataManifest 形态输入时成立；生产 group 路径使用 participant table 投影。
