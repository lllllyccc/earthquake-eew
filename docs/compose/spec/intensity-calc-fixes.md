---
feature: intensity-calc-fixes
status: delivered
updated: 2026-08-25
branch: fix/intensity-calc-fixes
commits: 7a20e723117c2d6fbf7e754f4561e23794294173..5850ae83aa59d7bdaf77d4107ce1043a45e2ea3f
---

# 烈度计算高优先级修复（5 项）

## Report

**What was built** — 烈度引擎 5 项高优先级修复：衰减系数改为按**震中**构造区选取（目标点只做 Vs30 放大，网格整场统一 `zone_src`）；远场双判据硬置零改为连续 GB 映射 + `[FADE_I_MIN, NO_FEEL_INTENSITY]` 感知淡出，`truncated` 仅作诊断；破裂长度改用 Wells & Coppersmith (1994) **地下破裂长度 RLD** 系数并在 400 km 封顶；方向性 cos² 调制默认关闭（`DIRECTIONALITY_ENABLED=0`）；网格剪枝按 `PRUNE_INTENSITY`（默认对齐 `FADE_I_MIN`）+ 软土放大保守估算，与单点输出一致。新增 `perception_fade` / `_perception_fade_vec`，更新模块头与 `next-step-2026-08-25.md`（A0/A0b）。

**Verification** — `python tests/regression.py` PASS（全部通过，含 D1–D5 新用例；网格/单点 max|ΔI|=0.008）；`python tests/regression_wide.py` 仅 K 倒计时 FAIL=`No module named 'requests'`（PRE-EXISTING，与本次无关）；`python tests/test_source_fusion.py` PASS；`py_compile` OK。

**Journey log** —
- 破裂长度最初只改注释/默认式，审查指出分类型表仍是 SRL 量级；正断改为 RLD `(-1.14, 0.50)` 并补 M7 用例。
- `_perception_fade_vec` 首版在布尔掩码上广播出错 `(12,)(34,)`，改为 `out[mid]=…` 后网格路径才可用。
- 剪枝半径最初用基岩 Vs30，软土远场被误剪导致网格/单点差 0.36；改为 `site_factor(200)` + 1.15 倍余量后降到 0.008。
- `git worktree add` 被会话沙箱禁止，改在主检出开特性分支 `fix/intensity-calc-fixes`。
- `next-step*.md` 在 `.gitignore`，TODO 更新只在本地文件。

## [S1] Problem

上轮排查确认烈度计算存在 5 项高优先级问题，直接影响产品输出正确性与网格/单点一致性：

1. **衰减分区按目标点选系数**：`estimate_intensity` 用 `zone_for(target_lat, target_lng)` 选 GB 18306 系数，并在目标点分区边界做 40 km 混合。GB 分区描述的是**震源构造区**的衰减特性；跨界远场会用错先验。而 `_prune_radius` 已用震中分区，单点主路径与剪枝半径口径也不一致。
2. **远场双判据截断硬跳变**：`far_field and pga<PGA_FLOOR and pgv<PGV_FLOOR` 时产品模式把烈度置 0，截断半径处从 ~1.5 跳到 0；截断点 ia/iv 写伪值导致 `intensity_control=inconsistent` 噪声。
3. **破裂长度公式标签/系数不一致**：`RUPTURE_A/B=-2.44,0.59` 注释写「地下破裂长度」，实为 Wells & Coppersmith (1994) **地表破裂长度**（SRL）。有限断层几何与 R_rup 包络应使用地下破裂长度（RLD）。分类型表同样标 SRL 却用于破裂面几何。
4. **方向性 cos² 对称振幅调制无物理依据**：`F_dir=1+β·cos²(θ)` 在走向两侧同等放大，不是破裂方向性；等价于错误模型的双侧平均且幅度偏大。
5. **网格剪枝与单点阈值不一致**：网格在 `PRUNE_INTENSITY=1.5` 以下直接返回 0，单点可返回连续值，同一场源在 1.5 度边缘不一致。

## [S2] Design

### D1 分区：按震源（震中/破裂）选衰减系数

- 衰减关系分区由**震中位置**（及可选的策略 `ZONE` override）决定：`zone_src = zone_for(eq_lat, eq_lng, override=zone)`。
- 目标点不再决定衰减系数；目标点只贡献 Vs30 场地放大。
- 分区边界 40 km 平滑混合改为在**震中**处判定：若震中落在缓冲带，对两套系数在对数域按震中到边界距离 smoothstep 混合。单点与网格共用同一 `zone_src`（网格整场一个震中，天然一致）。
- 向量化路径 `zone_idx` 整场使用震源分区，不再逐点 `_zone_blend_params(target)`。
- 深源修正、远场标记等仍用 `r_used`；`_prune_radius` 继续用震中分区（与主路径对齐后消除现有口径分裂）。

### D2 远场截断：连续物理 + 感知淡出

- **删除**「双判据低于阈值 → 产品模式强制 I=0」的硬截断。
- PGA/PGV 始终按连续衰减与场地放大计算，GB/T 17742 映射始终在连续 pga/pgv 上执行（学术/产品同一套）。
- 产品层「无感」改为**强度空间感知淡出**（连续、无空间跳变）：
  - 设 `I_syn` 为 GB 合成烈度（未截断）。
  - 淡出下限 `FADE_I_MIN = 0.5`（可配置，默认 0.5），上限 `NO_FEEL_INTENSITY`（默认 1.5）。
  - `w = smoothstep01((I_syn - FADE_I_MIN) / (NO_FEEL_INTENSITY - FADE_I_MIN))`，`I_out = w * I_syn`（产品模式）。
  - 学术模式：`I_out = max(I_syn, INTENSITY_FLOOR)`，不淡出。
- `truncated` 标记改为**诊断语义**：`far_field and pga < PGA_FLOOR_CM_S2 and pgv < PGV_FLOOR_CM_S`（仍可配置、仍进日志），**不再改变 I_out**。
- ia/iv 在任何路径下均为 GB 公式真值（或 0 当 pga/pgv≤0），禁止写 -1/99 等伪值；`intensity_control` 仅由真实 ia/iv 关系计算。
- `calculate_intensity`（旧 API）与网格 `_vectorized_pipeline` 共用同一淡出，禁止另一套硬截断。
- `MAX_R_KM` 之外仍可返回 0（几何上无意义的超远场），保持现语义。

### D3 破裂长度：RLD 有限断层几何

- `RUPTURE_COEFS` 与默认 `RUPTURE_A/B` 改为 Wells & Coppersmith (1994) **地下破裂长度 RLD** 系数；注释与模块头文档同步为 RLD。
- 默认（未知破裂类型）使用 WC94 全类型 RLD；走滑/逆冲/正断使用对应 RLD 分类型式。
- 俯冲带系数仍缺省时回退全类型 RLD，但注释标明「未标定到 M9」，并保持 `subduction_interface` 占位。
- `envelope_factor` κ(M) 与 `rupture_length_km` 语义不变：包络长度 = κ·L_rup。
- 实现时以文献核对为准；若分类型 RLD 系数与记忆有出入，以 Wells & Coppersmith (1994) 表内数值为准写入，并在注释注明出处表号。

### D4 方向性：默认关闭 cos² 振幅调制

- `DIRECTIONALITY_ENABLED` 默认改为 `0`（环境变量仍可开）。
- `directionality_factor` 保留函数与 σ_dir 输出路径，但默认返回 `(1.0, 0.0)`。
- 沿走向的几何拉长已由 κ 包络线源承担，不再叠加振幅调制。
- 模块注释与论文口径同步：当前无破裂过程方向性，默认关闭；真方向性待破裂方向信息。

### D5 剪枝/单点一致

- 网格「不计算」只允许跳过**感知淡出后 w=0** 的点（即 `I_syn ≤ FADE_I_MIN` 的区域），或返回与单点相同的淡出结果 0；不得在 `1.0~1.5` 一带用「整格返回 0」制造与单点的差。
- `_prune_radius` 二分搜索改用与主路径相同的连续 `I_syn`（或淡出后的 I_out）降到 `FADE_I_MIN` 的半径，而不是 `PRUNE_INTENSITY` 硬阈值半径。
- `PRUNE_INTENSITY` 保留为计算剪枝的性能开关（默认对齐 `FADE_I_MIN`），但输出语义由 D2 淡出定义。
- 向量化路径必须应用与 `gb17742_intensity` + 感知淡出相同的公式；单点/网格逐点允许浮点微差，但不得存在结构性不一致（硬 0 vs 连续）。

### D6 通用契约

- 配置项新增/调整：`FADE_I_MIN`（float，env `EEW_FADE_I_MIN`，默认 0.5）；`DIRECTIONALITY_ENABLED` 默认 0；`RUPTURE_A/B` 语义改为 RLD 并更新默认值。
- 所有新配置进 `_ENGINE_CFG`（布尔走 `_BOOL_CFG_PARAMS`）。
- 输出字段保持兼容：`intensity`, `intensity_academic`, `truncated`, `pga_cm_s2`, `pgv_cm_s`, `intensity_control`, `no_feel` 等仍存在；`truncated` 不再强制 I=0。
- 回归：`tests/regression.py` 与 `tests/regression_wide.py` 中依赖「截断→I=0」的断言按 D2 语义更新；新增覆盖：
  1. 远场截断半径附近 I 连续（|ΔI|<0.5 于 2 km 步进）；
  2. 网格 vs 单点同点位 |ΔI|≤0.05（在原剪枝边缘采样）；
  3. 震中在分区 A、目标在分区 B 时衰减用 A（系数探针或 mock 对比）；
  4. `DIRECTIONALITY_ENABLED=0` 时 F_dir=1；开启时不出现走向两侧双倍同向放大（若保留实现需为单侧/边缘化）。
  5. `rupture_length_km` 与 WC94 RLD 参考值对照（M6/M7/M8 × 类型）。

## [S3] Out of Scope

- 中低优先级 13 项（JMA 震级换算、场地非线性切主链路、σ 闭环、soft-min 保守性、投影距离、GEM 破裂段截断、中国 PGV 样本、倒计时口径、跨源融合、补推等）——只写入 next-step 清单。
- 真破裂方向性/上盘下盘模型、俯冲带 M-L 专用关系、区域 GMPE 扩展。
- 预警推送链路（ws_server 触发滞回、Bark 重试）——D2 只保证引擎输出连续，触发层滞回不在本轮。
- 性能优化与 ML 残差。
- 不修改 PAPER 正文成稿（仅当公式与实现矛盾时在实现注释中引用条款）。

## Tasks

- [x] T1: next-step 清单更新 — 验收: `next-step-2026-08-25.md` 增补本轮 5 项修复条目与剩余 13 项待办，状态列与编号不与既有冲突 (covers: S1)
- [x] T2: D1 分区改为震源区 — 验收: `estimate_intensity`/网格向量路径均用 `zone_for(eq)`；跨界探针测试通过 (covers: S2 D1; depends: T1)
- [x] T3: D2 远场连续化与感知淡出 — 验收: 去掉硬置零；`FADE_I_MIN` 淡出；ia/iv 无伪值；连续性测试通过 (covers: S2 D2 D6; depends: T1)
- [x] T4: D3 破裂长度 RLD — 验收: 系数与注释改为 WC94 RLD；参考值测试通过 (covers: S2 D3; depends: T1)
- [x] T5: D4 方向性默认关闭 — 验收: 默认 F_dir=1；模块注释更新 (covers: S2 D4; depends: T1)
- [x] T6: D5 剪枝与单点一致 — 验收: `_prune_radius`/网格掩码与 D2 淡出对齐；网格 vs 单点一致性测试通过 (covers: S2 D5; depends: T3)
- [x] T7: 回归测试更新与全量跑通 — 验收: `tests/regression.py`、`tests/regression_wide.py` 更新语义后 PASS（允许列表中的 PRE-EXISTING 失败注明） (covers: S2 D6; depends: T2, T3, T4, T5, T6)
