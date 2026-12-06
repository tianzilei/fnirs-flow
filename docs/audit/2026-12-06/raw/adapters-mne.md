# fnirs-flow v1.3.0 适配器只读审计（MNE-NIRS / Cedalion）

- 仓库：`/Users/zileitian/Documents/GitHub/fnirs-flow`
- 范围（完整阅读）：`mne_nirs_adapter.py`、`mne_nirs_preprocessing.py`、`mne_nirs_analysis.py`、`mne_nirs_io.py`、`mne_nirs_steps.py`、`cedalion_adapter.py`、`cedalion_steps.py`、`cedalion_bindings.py`
- 环境：Python 3.10.22；MNE 1.12.1；mne-nirs 0.7.3；SciPy 1.15.3（项目 `.venv`）与 1.17.1（`.venv-atoms`）。Cedalion 未安装，涉及 Cedalion 的运行结论为静态审查。
- 方法：只读静态审查 + 小型运行探针（`HOME=$PWD/.tmp/home`）；未运行 pytest，未联网，未修改仓库（本报告除外）。

## 结论摘要

共 10 条真实缺陷：3 条高严重度（#1-#3：GLM 统计口径、SNR 数值稳定性、QC 采样率不一致），2 条中高（#4-#5：数据元信息丢失、短通道方法静默失效），5 条中/低严重度。最优先修复前三条；它们会让默认流程在无报错的情况下产生不可信统计量或 QC 结果。

| # | 严重度 | 位置 | 一句话问题 |
|---|--------|------|------------|
| 1 | 高 | `mne_nirs_analysis.py:224,304,331` | `noise_model="ar1"` 只被记录，拟合始终是 OLS |
| 2 | 高 | `mne_nirs_preprocessing.py:294-302` | `butter`+`filtfilt` 在 fs≥25 Hz 数值爆炸，SNR 可达数百 dB 或 `-inf` |
| 3 | 高 | `mne_nirs_preprocessing.py:343` | `detect_bad_channels` 内部固定 fs=10，与适配器按真实 fs 计算并报告的 SNR 不一致 |
| 4 | 中高 | `mne_nirs_adapter.py:49-56` | `RawArray` 重建丢失 annotations 与 `_fnirs_flow_acquisition`，可导致 MBLL 静默回退到 DPF=6.0 |
| 5 | 中高 | `mne_nirs_preprocessing.py:622-630` | 非 `linear` 的短通道回归方法静默不校正，但仍记录为已执行 |
| 6 | 中 | `mne_nirs_analysis.py:72-89` | 基线窗口越界的 trial 仍计入平均值（未做基线校正），且 zscore 可产生 NaN |
| 7 | 中 | `mne_nirs_preprocessing.py:582-584` | CBSI 公式错误：干净反相关信号会被拆成“HbO≈伪迹、HbR≈功能信号” |
| 8 | 中低 | `mne_nirs_adapter.py:421-425` | 报错信息称支持 `cbsi`，实际分支直接 raise；导入的 CBSI 流程无法执行 |
| 9 | 低 | `mne_nirs_adapter.py:61-73` | 所谓“内容哈希”只取首尾各 100 个样本，不同数据可得到同一 `sha256` |
| 10 | 低 | `cedalion_adapter.py:186-188` / `cedalion_steps.py:51-56` | 多 recording SNIRF 提示“set recording_index”，但适配器没有该参数，文件无法读取 |

---

## 1. 高：`noise_model` 被静默忽略，AR(1) 结果实为 OLS

**位置**：`fnirs_flow/adapters/mne_nirs_analysis.py:224`（参数），`:304`（OLS 求解），`:319-333`（原样回写 `noise_model`）

**触发条件**：任何经 `MneNirsAdapter.fit_first_level_glm` / `first_level_glm` 的 GLM。适配器与执行层默认值都是 `noise_model="ar1"`（`mne_nirs_adapter.py:916`、`execution/builtin_handlers.py:234`），节点模板未覆盖时即命中。

**实际后果**：函数从未读取 `noise_model` 来选择拟合/协方差；`std` 与 `t_stats` 全部来自 `np.linalg.lstsq` 的 OLS 结果，却在返回值和 provenance 中标记为 `ar1`。正自相关时 t 值显著膨胀，报告会给出过度显著的结果，且无任何警告。

我用 AR(1) ρ=0.78 的模拟数据验证（n=600，单条件+常数）：

- 适配器（标记 ar1）：beta=1.6889，t=12.255
- 正确的 Prais-Winsten AR(1)：beta=1.7089，t=5.259

t 值约膨胀 2.3 倍。仓库已有 `analysis/first_level_solvers.py` 的 AR(1) 实现，但此适配器未使用。

**最小修复**：对 `noise_model != "ols"` 调用 `fit_first_level(..., solver_requested=noise_model)`（逐通道），或实现 Prais-Winsten 并同步更新 SE；对未知 `noise_model` 立即 raise，不要回写未使用的标签。

**关键代码（≤5 行）**：
```python
scaled_betas = np.linalg.lstsq(X, scaled_data.T, rcond=None)[0].T
...
"noise_model": noise_model,
```

---

## 2. 高：SNR 的 IIR 滤波器数值失稳，常见采样率下输出无效

**位置**：`fnirs_flow/adapters/mne_nirs_preprocessing.py:294-302`（`butter` 返回 `ba`，`filtfilt` 使用该 `ba`）

**触发条件**：`compute_snr` 被 `compute_snr_qc` / `compute_advanced_qc` 以真实采样率调用，且 `fs` 约为 25 Hz 及以上（50 Hz、100 Hz 是常见 fNIRS 采样率），记录越长越严重。信号带低端 0.01 Hz 在 50 Hz 采样下归一化频率仅为 0.0004，4 阶带通的 transfer-function 系数条件数极差。

**实际后果**：`filtfilt` 输出可达 1e22–1e39，平方后溢出，`snr_values` 变为数百 dB 或 `-inf`。我实测 60 s 合成信号（0.1 Hz 信号 + 噪声）：

- fs=10 Hz：SNR≈29.0 dB
- fs=50 Hz：SNR≈472.9 dB
- fs=100 Hz：SNR≈808.2 dB

10 分钟、fs=50 Hz 时直接溢出为 `-inf`，所有通道都会在 `snr_check` 中失败。`compute_advanced_qc` 的 `snr_min` 也会写出 `-Infinity`（非严格 JSON）。这不是阈值问题，而是滤波器实现错误。

**最小修复**：改用二阶节：`butter(..., output="sos")` + `sosfiltfilt`，并按 SOS 的 padlen 规则调整 `min_samples`（如 `3*(2*n_sections+1)`）；补充 fs=10/19.53/50/100 的固定回归测试。

**关键代码（≤5 行）**：
```python
b_signal, a_signal = butter(4, [signal_band[0], signal_high], btype="band", fs=fs)
...
signal_filtered = filtfilt(b_signal, a_signal, data[ch, :])
noise_filtered = filtfilt(b_noise, a_noise, data[ch, :])
```

---

## 3. 高：`detect_bad_channels` 固定 fs=10，与报告的 SNR 不是同一套指标

**位置**：`fnirs_flow/adapters/mne_nirs_preprocessing.py:313`（签名无 fs）、`:343`（`compute_snr(data)` 用默认 `fs=10.0`）

**触发条件**：`MneNirsAdapter.compute_advanced_qc` 先以 `raw.info["sfreq"]` 计算 `snr_values`（`mne_nirs_adapter.py:558`），随后调用 `detect_bad_channels(data, ...)`；后者内部再次计算 SNR，但使用默认 10 Hz。任何非 10 Hz 采样的数据都会命中。

**实际后果**：返回的 `snr_values` 与 `bad_channel_mask` 来自不同滤波器/采样率；在高 fs 且受第 2 条影响时，可以直接出现“mask 判为好通道、报告 SNR 为 `-inf`”。我构造 fs=50 Hz、10 分钟、CV 仅 0.014 的信号：`compute_snr(data, fs=50)=[-inf]`，`detect_bad_channels` 的 `bad_mask=[False]`、`snr_bad=[False]`。此外 CV/SNR 被重复计算，未来参数无法统一。

**最小修复**：给 `detect_bad_channels` 增加 `fs`（或直接接收已算好的 `cv_values`/`snr_values`）参数，由适配器传入 `raw.info["sfreq"]`；删除内部重复计算。

**关键代码（≤5 行）**：
```python
snr_values = compute_snr(data)                         # 343: fs 默认 10.0
snr_values = compute_snr(data, fs=raw.info["sfreq"])   # adapter:558
```

---

## 4. 中高：`_copy_raw_with_data` 丢失 annotations 与采集元信息，可致 MBLL 静默使用错误 DPF

**位置**：`fnirs_flow/adapters/mne_nirs_adapter.py:49-56`（`:387/:398/:409/:420/:453/:736` 调用）

**触发条件**：在 OD 与 MBLL 之间使用 `wavelet`/`spline`/`ica`/`pca` 运动校正，或在这些步骤前使用短通道回归，且原始数据带有 `_fnirs_flow_acquisition`（采集/几何流程生成）。

**实际后果**：`mne.io.RawArray(new_data, info, ...)` 只保留 `info`，不复制 `raw.annotations`，也不复制 `raw._fnirs_flow_acquisition`（我已用 MNE 1.12.1 验证：annotations 数量 1→0，自定义属性消失）。若后续是 MBLL，`_execute_beer_lambert_law` 找不到 acquisition，就会走 `to_haemoglobin(..., ppf=context.parameters.get("ppf", 6.0))` 的回退路径，显式几何/波长 DPF 被静默丢弃，Hb 浓度幅值错误；短通道回归通常位于 MBLL 之后，不会触发该回退，但同样会丢失 annotations 与采集元信息。同仓库的 `mne_nirs_preprocessing.filter_raw` 已经在 `:187-190` 显式复制 annotations 和 acquisition，说明这是遗漏而非设计。

**最小修复**：在 `_copy_raw_with_data` 中复制 `raw.annotations.copy()`，并用 `deepcopy` 迁移 `_fnirs_flow_acquisition`（可参考 `filter_raw` 的 187-190 行）；补充“ICA→MBLL”元信息保持测试。

**关键代码（≤5 行）**：
```python
info = raw.info.copy()
new_raw = mne.io.RawArray(new_data, info, first_samp=raw.first_samp, verbose=False)
```

---

## 5. 中高：短通道回归的未知 `method` 静默不执行校正

**位置**：`fnirs_flow/adapters/mne_nirs_preprocessing.py:622-630`

**触发条件**：`method` 不是字符串 `"linear"`。真实路径包括：Homer3 `hmrR_tCCA` 导入时映射为 `short_channel_regression` 且 `default_params={"method": "tcca"}`（`homer3_import.py:115`）；或按本函数 docstring 写 `"ols"`（`:606` 宣称支持）或任意拼写错误。

**实际后果**：函数只处理 `if method == "linear"`，其他值直接进入 `cleaned_long[ch, :] = signal`，数据原样返回；但调用方 `MneNirsAdapter.apply_short_channel_regression` 仍记录 `method` 并注册 artifact/provenance，形成“已做短通道回归”的假记录。我实测 `linear` 改动量 0.649，`tcca` 与 `ols` 均为 0.0。这会把未去除的系统性生理噪声带入 GLM。

**最小修复**：在入口白名单校验（`linear`/`ols` 可映射到同一实现，`tcca` 要么实现，要么明确 `NotImplementedError`）；导入映射到不支持的方法时应在编译期失败，而不是运行期静默通过。

**关键代码（≤5 行）**：
```python
if method == "linear":
    ...
cleaned_long[ch, :] = signal   # 其他 method 也原样写回
```

---

## 6. 中：block averaging 对越界基线/响应窗口静默混合或丢弃 trial

**位置**：`fnirs_flow/adapters/mne_nirs_analysis.py:72-89`（zscore 分支 `:83-86`）

**触发条件**：首个事件靠近记录开头，默认 `baseline_window=(-5, 0)` 导致 `bl_start < 0`；末尾事件响应窗口超出记录；或 `baseline_correction="zscore"` 且基线为常值（std=0）。

**实际后果**：

- 响应窗口越界的 trial 在第 72 行被静默跳过，没有 rejected/overflow 计数；
- 响应窗口有效但基线越界的 trial 仍被 `epochs.append(epoch)` 并计入 `n_valid_trials`，只是没有做基线校正，导致同一平均值混入不同基线口径；
- zscore 基线 std 为 0 时产生 `inf/nan`；我实测常值基线得到 `average=[nan, nan, ...]`，无异常抛出。

**最小修复**：要求 baseline 窗口完整落在数据内，否则跳过并在返回值中增加 rejected 原因计数；或将 baseline 可用性写入 artifact；zscore 前检查 `baseline_std > 0`；校验 window 起止顺序。

**关键代码（≤5 行）**：
```python
if bl_start >= 0 and bl_end <= data.shape[1]:
    ...
epochs.append(epoch)
n_valid_trials += 1
```

---

## 7. 中：CBSI 公式错误，功能信号被放到 HbR/伪迹上

**位置**：`fnirs_flow/adapters/mne_nirs_preprocessing.py:582-584`

**触发条件**：调用 `MneNirsAdapter.apply_cbsi_correction` 或直接调用 `cbsi_motion_correction`（HbO/HbR 配对输入）。

**实际后果**：标准 CBSI 应利用 HbO 与 HbR 的负相关：`HbO'=(HbO-αHbR)/2`，`HbR'=-HbO'/α`。当前实现却把两项都取正相关形式。我用 `hbo=f+a, hbr=-f/α+a`（α≈1.2）验证：校正后 HbO 与真实功能成分 f 的相关系数仅 0.015（应接近 1），HbR 反而携带功能信号；结果相当于把功能响应移到 HbR/伪迹，后续 GLM 的激活符号和位置都会错。同一仓库 `scientific_handlers.py:332-334` 使用的也是 `(hbo - alpha*hbr)/2` + `-out/alpha` 形式，和本函数不一致。

**最小修复**：改为标准形式 `corrected_hbo=(hbo-alpha*hbr)/2`、`corrected_hbr=-corrected_hbo/alpha`；同时校验两输入通道数一致、通道顺序配对一致，并对 α=0/NaN 做防护。

**关键代码（≤5 行）**：
```python
corrected_hbo[ch, :] = (hbo[ch, :] + alpha * hbr[ch, :]) / 2
corrected_hbr[ch, :] = (hbo[ch, :] - alpha * hbr[ch, :]) / 2
```

---

## 8. 中低：`cbsi` 在错误信息中声明支持，实际分支直接失败

**位置**：`fnirs_flow/adapters/mne_nirs_adapter.py:421-425`

**触发条件**：调用 `apply_motion_correction(raw, method="cbsi")`；或导入 Homer3/AnalyzIR 的 `hmrR_MotionCorrectCBSI`（导入为 `operation="motion_correction"`、`method="cbsi"`）。

**实际后果**：`elif method == "cbsi"` 立即 `raise ValueError`，错误信息建议改用 `apply_cbsi_correction()`，但执行调度器没有调用后者的路径；同时同一错误信息的 “Supported” 列表又包含 `cbsi`。因此 CBSI 既经 `motion_correction` 不可用，也没有从该 op 进入配对 HbO/HbR 校正的入口，导入的合法流程直接失败。

**最小修复**：在 `apply_motion_correction` 内对 `cbsi` 拆出 HbO/HbR 并调用 `apply_cbsi_correction`；或在注册层把导入的 CBSI atom 映射到独立的 `cbsi` op（科学 handler），并从支持列表中移除自相矛盾的声明。

**关键代码（≤5 行）**：
```python
elif method == "cbsi":
    raise ValueError("CBSI requires separate HbO/HbR signals. Use apply_cbsi_correction() instead.")
...
f"Unknown motion correction method: {method}. Supported: tddr, wavelet, spline, ica, pca, cbsi"
```

---

## 9. 低：`_compute_raw_hash` 只哈希首尾各 100 样本，可碰撞

**位置**：`fnirs_flow/adapters/mne_nirs_adapter.py:61-73`

**触发条件**：数据长度 >200 样本，且中间段发生变化（例如通道插值、事件窗修正、局部伪迹处理），首尾 100 样本不变。

**实际后果**：artifact 的 `sha256` 字段相同，无法区分不同数据。我构造两个 2×1000 数组，仅把第 500 个样本改成 999，两者都得到 `2b330ff6fd0ad983`。此外该字段只保留 16 个十六进制字符（64 bit），并非完整 SHA-256；任何基于该字段的完整性/去重/复现校验都会失效。

**最小修复**：对完整 `raw.get_data()` 字节（加上 ch_names/times/shape）做 SHA-256，保存完整 64 位十六进制；如确需短 id，另设 `content_hash_short` 字段并说明取样策略。

**关键代码（≤5 行）**：
```python
sample = np.concatenate([data[:, :100], data[:, -100:]]) if data.shape[1] > 200 else data
data_bytes = sample.tobytes()
```

---

## 10. 低：多 recording SNIRF 在 Cedalion 适配器中没有入口

**位置**：`fnirs_flow/adapters/cedalion_adapter.py:186-188`；`fnirs_flow/adapters/cedalion_steps.py:51-56`

**触发条件**：SNIRF 文件包含多个 recording（Cedalion `read_snirf` 返回列表，lower-level 已显式支持 `recording_index`）。

**实际后果**：`CedalionAdapter.read_run(filepath)` 只传 filepath，`read_snirf` 在 `len(recordings) != 1` 时抛出 “SNIRF file contains N recordings; set recording_index explicitly”；但适配器方法没有 `recording_index` 参数，执行层 `_execute_read_run` 也只传 filepath，用户没有任何办法设置。合法文件经 Cedalion 后端完全无法读取，错误信息指向一个不可达的参数。

**最小修复**：给 `CedalionAdapter.read_run` 增加 `recording_index: int | None = None` 并透传到 `read_snirf`；同时在 `_execute_read_run` 的参数字典中传递该参数。若暂不支持，应改为明确的“多 recording 不支持，请拆分文件”，而不是提示设置不存在的参数。

**关键代码（≤5 行）**：
```python
recording = read_snirf(str(filepath))
...
if len(recordings) != 1:
    raise ValueError(... "set recording_index explicitly")
```

---

## 验证记录（关键探针）

1. AR(1)：适配器 `noise_model="ar1"` 的 beta/t 与 OLS 完全一致；正确 AR(1) 为 beta 1.7089、t 5.259，rho=0.783。
2. SNR：fs=10/50/100 Hz 分别为约 29.0/472.9/808.2 dB；10 分钟 fs=50 Hz 为 `-inf`；项目 `.venv`（SciPy 1.15.3）与 `.venv-atoms`（SciPy 1.17.1）均可复现。
3. QC 采样率：fs=50 Hz、CV=0.014 的信号，`detect_bad_channels` 的 `bad_mask=[False]`，而真实 fs 的 `compute_snr=[-inf]`。
4. 元信息：`mne.io.RawArray` 后 annotations 从 1 变为 0，`_fnirs_flow_acquisition` 属性消失；TDDR 路径保留，说明损失来自 `_copy_raw_with_data`。
5. 短通道：`linear` 改动量 0.649，`tcca`/`ols` 均为 0.0；调用方仍记录 method 并注册 artifact。
6. block averaging：常值基线 + zscore 得到 `nan` 平均值；早于基线窗口的 trial 仍被计入。
7. CBSI：反相关合成信号校正后 HbO 与真实功能成分相关 0.015（目标≈1）。
8. Hash：仅改中间一个样本的两个 Raw 得到相同 `2b330ff6fd0ad983`。

## 安全与边界

- 动态导入：`cedalion_capabilities._detect_supported_operations` 与 `operations.py` 均为固定模块白名单，未发现用户可控的 `import_module` 路径。
- 文件路径：适配器接受调用方给出的 SNIRF/扫描文件路径，这是工具的设计输入；artifact 文件名直接拼接 subject/session/task/run 标签，非法字符会导致 `FileNotFoundError`，但我未能构造出实际逃逸 `outdir` 的路径（缺目录），因此未列入前 10。建议仍对 BIDS 实体做白名单校验。
- Cedalion 未安装，第 10 条与 Cedalion 包装器行为为静态结论；未运行 pytest；仅执行过一次只读 `git status`，未做任何 git 变更或历史操作。
