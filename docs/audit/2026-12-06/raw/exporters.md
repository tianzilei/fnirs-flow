# fnirs-flow v1.3.0 exporters 只读审计

审计范围：`fnirs_flow/exporters/` 全部 11 个 `.py`（package_exporter / package_importer / package_policy / package_verifier / inclusion_audit / methods_report / reports / reportlets / reproducibility / outputs / `__init__`）。仓库只读，未做 git 操作；所有验证脚本与临时产物只在 `.tmp/audit/` 下。

验证方式：Python 3.10.22，`PYTHONDONTWRITEBYTECODE=1 HOME=$PWD/.tmp/home`，直接调用 exporter API 构造小型 zip/导入目录；未跑 pytest、未联网。以下 10 条均至少有一条实测证据（文末汇总）。

---

## 1. [高] zip 成员路径别名/大小写/Unicode 归一化可覆盖已哈希校验的文件

**位置**：`fnirs_flow/exporters/package_importer.py:185-190`、`fnirs_flow/exporters/package_importer.py:266-269`；`fnirs_flow/exporters/package_policy.py:64`；`fnirs_flow/exporters/package_verifier.py:145-147`

**触发**：压缩包同时包含 `plan.json`（在 `manifest.files` 中且哈希正确）和 `./plan.json`（未声明，内容是恶意 JSON），或 `PLAN.json` / NFC/NFD 变体。

**实际后果**：`_validate_zip_path` 先做 `PurePosixPath(member.rstrip("/"))`，`"./plan.json"` 被归一化后通过检查；`_extract_validated_members` 却用原始 `info.filename` 写盘，于是 `./plan.json` 覆盖 `plan.json`。`validate_archive_size` 只比较原始字符串（`package_policy.py:64`），不认为二者重复。实测 `verify_package` 返回 `valid=True`（仅有一条 `Unexpected files: {'./plan.json'}` warning），`import_package` 成功后磁盘上的 `plan.json` 是未声明的恶意内容，哈希校验形同虚设。大小写/Unicode 变体在 macOS 默认大小写不敏感 APFS 上同理。

```python
path = PurePosixPath(member.rstrip("/"))
...
target = (outdir / member).resolve()
return target.is_relative_to(outdir.resolve())
```

```python
target = (extract_dir / info.filename).resolve()
target.parent.mkdir(parents=True, exist_ok=True)
with zf.open(info) as source, target.open("wb") as destination:
```

**最小修复**：在 `PurePosixPath` 之前按原始 `member.split("/")` 拒绝空段、`.`、`..`；把规范化后的路径作为唯一 key 做重复检测（含 `casefold()` 和 `unicodedata.normalize("NFC", ...)` 冲突）；写盘后按 manifest 重新计算落盘文件哈希，而不是只哈希 zip 成员。

---

## 2. [高] manifest 自报 size_policy 可把默认 10 MiB 上限抬到 8 GiB，导包时整文件读入内存/写盘

**位置**：`fnirs_flow/exporters/package_policy.py:76-93`；`fnirs_flow/exporters/package_importer.py:255`；`fnirs_flow/infrastructure/portability.py:171`

**触发**：恶意包在 `manifest.json` 写入 `size_policy: {max_package_bytes/max_uncompressed_bytes/max_member_bytes: 8 GiB}`，实际压缩包小于 10 MiB，内含一个约 7.5 GiB 的 `.txt`（压缩率调到 1000 以下）或同尺寸非文本成员。

**实际后果**：`validate_archive_size` 先做 8 GiB 绝对上限，随后完全信任包内声明的 policy（`defaults` 被包内值覆盖）。导入校验阶段 `find_archive_absolute_path_records(zf)` 对每个文本成员执行 `zf.read(info)` 全量读入，7.5 GiB 的 bytes 再 decode 成 str，通常直接 OOM；若成员不是文本扩展名，则 `_extract_validated_members` 向磁盘写入约 7.5 GiB。实测 12 MiB `.txt` + 32 MiB 自报策略可绕过默认 10 MiB 并成功导入（`big.txt` 12,582,912 字节），证明上限由攻击者控制。

**最小修复**：对“不可信包”使用独立于包内声明的本地上限（例如默认仍 10 MiB，超过需显式 `--allow-large-package` 授权）；把 `find_archive_absolute_path_records` 改为分块流式扫描并设置总扫描字节预算；落盘计数按实际写入字节而非 `ZipInfo.file_size`。

---

## 3. [高] 隔离审计只从 plan.json 派生，DAG/flow 中独有的 imported_custom atom 不会被隔离

**位置**：`fnirs_flow/exporters/package_importer.py:340-359`、`fnirs_flow/exporters/package_importer.py:369-375`

**触发**：`execution_dag.json`（或 `flow.json`）中存在 `origin: "imported"` / `execution_trust_level: "imported_custom"` 的 atom，但 `plan.json` 中没有该 atom，或 plan 中 id 不同。

**实际后果**：`_plan_atom_records(plan)` 只遍历 plan 的 `method_atoms/preprocessing_atoms/analysis_atoms/output_atoms` 四个数组；DAG 循环只对已进入 `quarantined_ids` 的 atom 打标，不会重新判定 origin/trust。因此 DAG 中的自定义 atom 保持 `security_status: "trusted"`，`import_metadata["quarantined_atoms"]` 为空；`assert_atom_security()` 只检查 `quarantined/blocked`，直接放行，`rerun_package` 的 quarantine 预检也看不到它。实测构造上述包后 `quarantined=[]`，`assert_atom_security` PASSED。

```python
for atom in _plan_atom_records(plan):
    ...
    is_custom = trust_level in {"project_custom", "imported_custom"} or origin in {"imported", "user_created"}
    if is_custom:
        atom["security_status"] = "quarantined"
        atom_id = atom.get("atom_id", operation)
```

```python
for atom in dag.get("atoms", dag.get("nodes", [])):
    if str(atom.get("atom_id") or atom.get("step_id")) in quarantined_ids:
        atom["security_status"] = "quarantined"
```

**最小修复**：对 `plan.json`、`flow.json`、`execution_dag.json`、`method_atom_manifest.json` 中的全部 atom 运行同一套 trust/origin/registry 判定，合并 quarantine 集合后再统一写回；DAG 中未知或 origin=custom 的 atom 默认隔离。

---

## 4. [高] 不可信 data_manifest 的受试者标签未校验，rerun 时输出目录可逃逸

**位置**：`fnirs_flow/exporters/package_importer.py:103-114`（触发点在 `rerun_package`，`package_importer.py:602-617`）；下游实际拼接在 `fnirs_flow/execution/orchestrator_impl.py:573`

**触发**：导入包 `data_manifest.json` 的 `subject_session_runs[].subject`（或 session/task/run）为 `"../../../Library/LaunchAgents"`。

**实际后果**：`_relink_manifest` 对 `relative_path` 调用 `create_external_data_uri`，路径本身会被校验，但 `subject/session/task/run` 标签被原样保留。`ExecutionService` 的 `resolve_runs` 用这些值调用 `_build_run_id`，得到 `sub-../../../Library/LaunchAgents_ses-...`，再执行 `run_outdir = outdir / run_ctx.run_id; run_outdir.mkdir(parents=True, exist_ok=True)`；`Path.resolve()` 显示该目录逃出 `outdir`。实测 `subject="../../../Library/LaunchAgents"` 时 run 输出目录解析到 outputs 之外，后续报告/产物写入外部目录。触发需要用户执行导入包的 rerun/execute，但这正是包导入工作流。

**最小修复**：在 `import_package`/`_relink_manifest` 中对 `subject/session/task/run` 复用 BIDS label 校验（仅 `[A-Za-z0-9_-]+`，同 `reports._sanitize_bids_label`），非法拒绝导入；执行侧对 `run_id` 再校验/编码，作为纵深防御。

---

## 5. [高] 导入无事务、无完整性门槛：空包也算成功，失败/覆盖会留下混合或半成品状态

**位置**：`fnirs_flow/exporters/package_importer.py:296-305`、`316-322`、`385-397`

**触发**：
- 空 zip，或只有 `derivatives/` 的包；
- `plan.json` 顶层是合法 JSON 的数组（不是对象），或后续 quarantine/relink 抛异常；
- 导入到已有 `compiled/` 的项目目录（API 的 `project_layout=True` 正是如此，见 `fnirs_flow/api/routers/packages.py:124`）；
- `data_root` 缺文件。

**实际后果**：
- 空 zip 返回 `extracted_files=[]` 且写 `import_metadata.json`（`read_only=True`），CLI 打印成功；
- 提取直接写最终 `outdir`，没有临时目录/回滚/`finally`；实测 plan 为 `[]` 时异常后目录留下 `plan.json`、`execution_dag.json`，但没有 `import_metadata.json`；
- 已有目标目录中不在新包里的旧文件不会被清除，旧 `compiled` 与新包混合；API 在 `store.update_flow()` 前抛 500，项目状态已被改写；
- `_relink_manifest` 返回的 `missing_paths` 被丢弃，所有数据文件缺失时仍设置 `relinked=True`（实测 `data_root` 为空目录也返回成功），问题延迟到 rerun 才暴露。

```python
outdir.mkdir(parents=True, exist_ok=True)
extract_dir = outdir / "compiled" if project_layout else outdir
extract_dir.mkdir(parents=True, exist_ok=True)
...
extracted_files = _extract_validated_members(zf, file_infos, extract_dir)
```

```python
if relink_data and data_root is not None:
    if manifest_path.exists():
        _relink_manifest(manifest, Path(data_root))
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        ...
        relinked = True
```

**最小修复**：先解压到 `outdir` 同级临时目录，完成 plan/dag 必需文件校验、quarantine、relink 后原子替换；异常 `finally` 清理；拒绝非空目标或显式清空 `compiled`；把 `missing_paths` 纳入返回值并在非空时失败（或至少 `relinked=False` 并打 warning）。

---

## 6. [中高] verifier 对“manifest 声明为必需、但压缩包中不存在”的文件判定 PASS

**位置**：`fnirs_flow/exporters/package_verifier.py:122-140`

**触发**：`manifest.json` 的 `files` 含 `plan.json`、`execution_dag.json`、`adapter_manifest.json`、`risk_register.json`、`reproducibility_manifest.json`，但 zip 里只有 `manifest.json`；哈希字段填任意值。

**实际后果**：必需文件检查只判断 `req_file not in manifest_files`，不判断 `zf.namelist()`；后续校验循环在 `file_path not in zf.namelist()` 时，若文件属于 required 分支则 `pass`（注释“Already reported as missing”，实际没有 report）。实测 5 个必需文件全部缺失、哈希 `deadbeef` 时，`verify_package` 返回 `valid=True, missing_files=[], checksum_mismatches=[], errors=[]`。用户/CI 会认为包完整。

```python
for req_file in required_files:
    result.checked_files.append(req_file)
    if req_file not in manifest_files:
        result.missing_files.append(req_file)
...
else:
    if file_path in required_files:
        # Already reported as missing
        pass
```

**最小修复**：必需文件必须同时存在于 `zf.namelist()`；缺失时加入 `missing_files` 和/或 `errors`，并令 `valid=False`；不要使用空 `pass` 分支。

---

## 7. [中] exporter 能产出自己的 verifier/importer 必然拒绝的包（>5000 成员、压缩比 >1000）

**位置**：`fnirs_flow/exporters/package_exporter.py:635-645`；限制常量/校验在 `fnirs_flow/exporters/package_policy.py:14`、`package_policy.py:62-74`

**触发**：`outdir/derivatives` 中有 5001 个极小文件；或存在 2 MiB 高度可压缩的 `.txt`（如全零矩阵）。

**实际后果**：`export_package` 只检查包大小、解压总大小、单成员大小，不检查 `MAX_PACKAGE_FILES` 和 `MAX_COMPRESSION_RATIO`。实测 5001 个 4 字节文件导出成功（632,599 字节），随后 `verify_package` 报 `Package contains too many files`、`import_package` 同样拒绝；2 MiB 全零文本导出为 2,943 字节的包，verify 报 `compression ratio is too high`。即导出成功但包不可验证/导入。

```python
with zipfile.ZipFile(package_path, "r") as zf:
    infos = zf.infolist()
    uncompressed_size = sum(info.file_size for info in infos)
exceeded = ""
if (package_path.stat().st_size > size_policy.max_package_bytes
        or uncompressed_size > size_policy.max_uncompressed_bytes):
```

**最小修复**：写完/关闭 zip 后调用与 verifier 相同的 `validate_archive_size`（含文件数、压缩比），失败则删除成品并给出同义错误；或在写入时预先统计成员数和压缩率。

---

## 8. [中] 导出非原子：失败会截断已有旧包并留下半包

**位置**：`fnirs_flow/exporters/package_exporter.py:438`、`package_exporter.py:651`

**触发**：`package_path` 已存在一份好的旧包；本次导出在 `add_portable_file` 中因 machine-local path、非 UTF-8 CSV、非法 JSON 等抛 `ValueError`，或磁盘/zip 写入中断。

**实际后果**：`ZipFile(package_path, "w")` 在开始时就截断旧包；异常路径没有任何 `try/finally` 删除半成品，只有“最终大小超限”这一种错误会 `unlink`。实测把目标预置为 `OLD-GOOD-PACKAGE`，导出因 CSV 含 `/Users/...` 抛错后，目标仍在但已变成 858 字节的半包；用户既失去旧包也得不到新包。

**最小修复**：写入同目录临时文件（如 `package_path.with_name(package_path.name + ".tmp")`），全部内容+manifest+大小校验成功后 `os.replace(tmp, package_path)`；`except BaseException` 删除临时文件；失败不触碰正式路径。

---

## 9. [中] trust_atom 无法信任“以 operation 作为 quarantine id”的 atom，导致包永久不可 rerun

**位置**：`fnirs_flow/exporters/package_importer.py:357-359` 与 `fnirs_flow/exporters/package_importer.py:484`

**触发**：`plan.json` 的 atom 没有 `atom_id`，但 operation 是自定义操作，`origin=imported` 或 `execution_trust_level=imported_custom`。

**实际后果**：导入时 `atom_id = atom.get("atom_id", operation)`，`quarantined_atoms` 记录的是 operation 名；`trust_atom` 循环只判断 `atom.get("atom_id") == atom_id`，找不到该 atom，返回 `{"error": "Atom not found: ..."}`。`rerun_package` 又因 metadata 中仍有 quarantine 记录而拒绝执行；`fork_package(unfork=True)` 按代码注释保留 quarantine 决策，无法解除，用户只能手工改 JSON。实测返回 `Atom not found`。

```python
atom_id = atom.get("atom_id", operation)
if atom_id not in import_metadata["quarantined_atoms"]:
    import_metadata["quarantined_atoms"].append(atom_id)
```

```python
for atom in _plan_atom_records(plan):
    if atom.get("atom_id") == atom_id:
```

**最小修复**：抽一个 canonical atom id 函数（`atom_id or operation or template_id`），导入、写入 plan/flow/DAG、`trust_atom`、metadata 清理全部使用同一函数；对旧包做一次 id 迁移。

---

## 10. [中] Inclusion audit 缺失计数用浮点回乘，出现 “Missing Age for 0/10” 假报

**位置**：`fnirs_flow/exporters/inclusion_audit.py:154`、`inclusion_audit.py:160`

**触发**：10 名受试者中 1 名缺 `age`（required 字段），`age` completeness = 0.9。

**实际后果**：`int((1.0 - 0.9) * 10)` 实际是 `int(0.9999999999999998) = 0`，风险消息写成 `Missing Age for 0/10 subjects`，同时 `subjects_with_missing_fields=1`，同一报告自相矛盾；不同 n 还会出现 off-by-one。字段 completeness 本身正确，只有风险消息的分子错误。

```python
completeness = result.field_completeness.get(field.field_id, 0.0)
if completeness < 1.0:
    ...
    missing = int((1.0 - completeness) * n)
    ...
    message=f"Missing {field.name} for {missing}/{n} subjects",
```

**最小修复**：直接用整数计数 `missing = n - field_counts[field.field_id]`，或在遍历 subject 时累计 per-field missing 数；不要从浮点 completeness 反推。

---

## 实测证据汇总

| # | 探针 | 结果 |
|---|---|---|
| 1 | 包内 `plan.json` + `./plan.json`，manifest 只声明前者 | verify valid=True（仅 warning）；import 后 plan 为恶意内容 |
| 1 | `plan.json` + `PLAN.json`（APFS 大小写不敏感） | 同样 verify PASS，import 后为恶意内容 |
| 2 | 自报 32 MiB 策略 + 12 MiB `.txt` | 默认 10 MiB 下仍导入成功；可放大到 8 GiB，文本成员被 `zf.read` 全读 |
| 3 | plan 空、DAG 中 `imported_custom` atom | `quarantined=[]`；`assert_atom_security` PASSED |
| 4 | data_manifest `subject="../../../Library/LaunchAgents"` | `_build_run_id` 后输出目录解析到 `outputs` 外 |
| 5 | 空 zip / plan=`[]` / 空 data_root | 空包成功并写 metadata；plan=`[]` 后残留文件无 metadata；缺失数据仍 `relinked=True` |
| 6 | 5 个 required 文件全缺失、哈希 `deadbeef` | verify valid=True、missing/errors 均为空 |
| 7 | 5001 个 4B 文件 / 2 MiB 全零 `.txt` | 导出成功；verify/import 分别报 too many files / ratio too high |
| 8 | 已有旧包 + 含绝对路径 CSV | 旧包被截断为 858 字节半包，异常抛出 |
| 9 | 无 atom_id 的 imported_custom atom | `trust_atom` 返回 `Atom not found` |
| 10 | 10 名受试者缺 1 个 age | 报告 `Missing Age for 0/10 subjects` |
