# -*- coding: utf-8 -*-
"""
地震烈度计算引擎（GB 18306-2015 四分区衰减 + GB/T 17742-2020 仪器烈度）

管线：
  1) 物理先验（Prior）: GB 18306-2015《中国地震动参数区划图》衰减关系（俞言祥等）
       lgY = A + B*M + C*lg(R + D*exp(E*M))
       Y 单位: PGA=cm/s^2, PGV=cm/s；分区: 东部强震区/中强地震区/新疆区/青藏区；
       按震级分段（M<=6.5 / M>6.5），长轴/短轴两组系数。
       官方适用范围 M=4.5~8.0（中强地震区 4.5~7.0）、R=0~200km、基岩场地。
  2) 远场策略（外推+连续感知淡出）: R>FAR_FIELD_KM 时继续用同一公式外推衰减；
       产品模式在 [FADE_I_MIN, NO_FEEL_INTENSITY] 内 smoothstep 淡出到无感(0)，
       双判据 (PGA/PGV floor) 仅作 far-field 诊断标记 truncated，不再强制置零。
  3) 震源模型双模式（M>=7）: 点源（R=震中距）或线源（R_rup=点到破裂线段最短距离）。
       破裂长度默认 Wells-Coppersmith(1994) 地下破裂长度 RLD: log10(RLD)=0.59*M-2.42；
       走向来自区域断层方向库（data/faults.json 可扩展），未命中时回退径向近似
       R_rup = max(0, R - L/2)（保守不漏报）。
  4) 近场饱和: M>=SATURATION_MAG(7.5) 时 PGA clamp 到 1.2g（1176 cm/s²）。
  5) 场地效应: Vs30 -> NEHRP 类 PGA 放大系数（弱震动线性段，对数连续插值）。
  6) 动态剪枝: M<7 圆形剪枝；M>=7 沿破裂走向膨胀矩形剪枝；
       低于 PRUNE_INTENSITY(默认=FADE_I_MIN) 的点不参与计算并返回 0（与感知淡出对齐）。
  7) ML 残差（二期预留）: models/intensity_residual.onnx 存在时用 onnxruntime 修正
       lg(PGA) 残差；文件不存在时残差=0，纯物理预测。
  8) 国标映射: GB/T 17742-2020 附录A
       I_A = 3.17*lg(PGA[m/s^2]) + 6.59
       I_V = 3.00*lg(PGV[m/s])   + 9.77
       |I_A - I_V| <= 1.0 -> 取平均；否则核查后取较大值。

分区边界说明：GB 18306-2015 未公开机器可读的衰减关系分区边界，本模块内置
近似多边形（以地震区/带为参考），可在策略配置中用 ZONE 字段手动覆盖
（例如 {"ZONE": "青藏区"}），也欢迎按实测结果微调 ZONE_POLYGONS。
"""

import math
import os
import json
import threading
import time

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:
    np = None
    _HAS_NUMPY = False


# ==================== 可调参数 ====================
FAR_FIELD_KM = float(os.environ.get("EEW_FAR_FIELD_KM", "200"))      # 模型标定上限，之外为外推区
PGA_FLOOR_CM_S2 = float(os.environ.get("EEW_PGA_FLOOR_CM_S2", "0.5"))  # 外推截断阈值
PGV_FLOOR_CM_S = float(os.environ.get("EEW_PGV_FLOOR_CM_S", "0.2"))   # 外推截断 PGV 阈值（与 PGA 双判据）
MAX_R_KM = float(os.environ.get("EEW_MAX_R_KM", "1000"))             # 超过该距离直接无感
DEFAULT_VS30 = float(os.environ.get("EEW_DEFAULT_VS30", "500"))      # 缺省 Vs30（基岩，与先验一致）

# ---- 多源不确定度 σ 合成 ----
MAG_SIGMA = float(os.environ.get("EEW_MAG_SIGMA", "0.2"))             # 震级误差 σ（速报口径）
R_SIGMA_KM = float(os.environ.get("EEW_R_SIGMA_KM", "15"))            # 震源距/深度误差 σ（km）
SIGMA_SITE_MAP = {
    "local_borehole": 0.10, "global_model": 0.15, "geomorphology_proxy": 0.20,
    "default_fallback": 0.30, "user_override": 0.10,
}
SIGMA_SOURCE_MAP = {
    "point": 0.15, "line": 0.20, "line_azimuth": 0.25, "line_radial": 0.35,
}
SIGMA_EXTRA_DEEP = float(os.environ.get("EEW_SIGMA_EXTRA_DEEP", "0.10"))   # 深源附加不确定度
SIGMA_EXTRA_FAR = float(os.environ.get("EEW_SIGMA_EXTRA_FAR", "0.15"))     # 远场外推附加不确定度
SIGMA_MAX = float(os.environ.get("EEW_SIGMA_MAX", "1.5"))                  # σ 合成上限
SIGMA_M_EARLY = float(os.environ.get("EEW_SIGMA_M_EARLY", "0.35"))    # 第 1 报震级 σ
SIGMA_M_MID = float(os.environ.get("EEW_SIGMA_M_MID", "0.25"))        # 第 2~3 报震级 σ
SIGMA_M_LATE = float(os.environ.get("EEW_SIGMA_M_LATE", "0.15"))      # 第 4 报以后震级 σ
SIGMA_M_FINAL = float(os.environ.get("EEW_SIGMA_M_FINAL", "0.10"))    # 最终报震级 σ
R_SIGMA_DEEP_ADD = float(os.environ.get("EEW_R_SIGMA_DEEP_ADD", "10"))   # 深源定位 σ 附加
R_SIGMA_FAR_ADD = float(os.environ.get("EEW_R_SIGMA_FAR_ADD", "5"))      # 远场定位 σ 附加
R_SIGMA_EARLY_ADD = float(os.environ.get("EEW_R_SIGMA_EARLY_ADD", "5"))  # 早期报定位 σ 附加
PGV_SITE_AMP = float(os.environ.get("EEW_PGV_SITE_AMP", "1"))        # 是否启用 PGV 独立场地放大
FAULT_CANDIDATE_MAX_GRID = int(os.environ.get("EEW_FAULT_CANDIDATE_MAX_GRID", "5"))  # 网格候选上限
SOURCE_MIX_CONSERVATIVE = float(os.environ.get("EEW_SOURCE_MIX_CONSERVATIVE", "0.4"))
# 多候选地震动混合的保守权重：β·lgY_mix + (1−β)·lgY_worst。
# β=1 纯概率期望；β=0.4 默认偏保守（40% 期望 + 60% 最坏候选），兼顾"宁过勿漏"。
PGV_CORR = float(os.environ.get("EEW_PGV_CORR", "1"))          # 是否启用 PGV 分段残差修正
PGV_CORR_SCALE = float(os.environ.get("EEW_PGV_CORR_SCALE", "1.0"))  # 修正量整体缩放（0=关）
PGV_CORR_MODE = os.environ.get("EEW_PGV_CORR_MODE", "model")   # table(查表)|model(残差模型)|off
PGV_MODEL_PATH = os.environ.get("EEW_PGV_MODEL_PATH",
                                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                             "data", "pgv_residual_model.json"))
# PGV 对数残差分段修正 δ(R_eff)，来自实测台站残差分解（reports/pgv-residual-2026-08-02.md）：
# 近场段（<60km）为线源几何假象主导，不做上调；中国/尼泊尔样本不足，修正量为 0。
# 格式: {区域: [(r_lo, r_hi, δ), ...]}
PGV_CORR_TABLE = {
    # 数值取残差分解的一半（保守半修正）：消除主要系统偏差同时避免过冲
    # （如东京盆地站点全修正会从 6.2 抬到 7.2，超过观测上限）。
    "JP": [(0.0, 60.0, 0.0), (60.0, 100.0, 0.0), (100.0, 200.0, 0.10),
           (200.0, 400.0, 0.25), (400.0, 1e9, 0.20)],
    "TR": [(0.0, 60.0, 0.0), (60.0, 100.0, 0.0), (100.0, 200.0, 0.20),
           (200.0, 400.0, 0.25), (400.0, 1e9, 0.20)],
    # CN：station_obs_cn.json 35809 条（tools/fit_cn_pgv_correction.py，半修正）
    # 近场与 JP/TR 同口径置 0：负 δ 随距离回升会压过衰减斜率，破坏 I(R) 单调；
    # 100km 外随距离转为低估（上调）；M>=7 远场 Δ≈+0.36
    "CN": [(0.0, 60.0, 0.0), (60.0, 100.0, 0.0), (100.0, 200.0, 0.04),
           (200.0, 400.0, 0.12), (400.0, 1e9, 0.24)],
}
MECH_FUSION_P = float(os.environ.get("EEW_MECH_FUSION_P", "0.7"))       # 机制解融合权重（1=唯一覆盖旧行为）
MECH_CONFLICT_DEG = float(os.environ.get("EEW_MECH_CONFLICT_DEG", "30"))  # 机制解与 GEM 走向冲突阈值
# ---- 场地非线性（强震动软土折减）：F_nl = ((PGA_rock+C)/C)^(-γ(Vs30)) ----
# γ 随 Vs30 对数插值（越软越强折减）；PGV 折减约为 PGA 的一半（速度型非线性弱于加速度型）。
# 模式 shadow=仅影子输出不改主链路（默认，用于数据积累）；apply=作用于主链路；off=关闭
SITE_NL_MODE = os.environ.get("EEW_SITE_NL_MODE", "shadow")
SITE_NL_C = float(os.environ.get("EEW_SITE_NL_C", "40.0"))     # J-SHIS 拟合（n=106770）
SITE_NL_C_PGV = float(os.environ.get("EEW_SITE_NL_C_PGV", "30.0"))  # PGV 口径参考幅值 cm/s
SITE_NL_GAMMA_VS = [100.0, 200.0, 500.0, 760.0, 1500.0]
SITE_NL_GAMMA = [0.20, 0.20, 0.10, 0.02, 0.02]
SITE_NL_GAMMA_PGV_RATIO = 0.5
# ---- 区域 GMPE 适配层（数据驱动拟合，默认关闭）----
# data/gmpe_regional.json 由 tools/fit_regional_gmpe.py 基于台站对照库拟合生成
# （JP/TR 各自的 a+b*M+c*lg(R+D*e^{E*M}) 系数与残差 σ）。开启后非 CN 事件用
# 拟合系数替代 GB 外推（并停用对应区域的 PGV 分段修正，防双重补偿），CN 不受影响。
# A/B 证据（reports/regional-gmpe-ab.md）：JP bias -0.172→-0.082、TR PGV +0.366→-0.050。
GMPE_REGIONAL_ENABLED = os.environ.get("EEW_GMPE_REGIONAL", "1").strip().lower() in ("1", "true", "yes", "on")
GMPE_REGIONAL_PATH = os.environ.get("EEW_GMPE_REGIONAL_PATH",
                                    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                 "data", "gmpe_regional.json"))
GMPE_REGIONAL_MIN_N = int(os.environ.get("EEW_GMPE_MIN_N", "30"))
PGA_SAT_MODE = os.environ.get("EEW_PGA_SAT_MODE", "clamp")              # 近场饱和模式: clamp|tanh
SIGMA_ATT_MODE = os.environ.get("EEW_SIGMA_ATT_MODE", "zone")           # σ_att 模式: zone|lgprop|max|calib
SIGMA_LG_PGA = 0.236   # GB18306 表注 lg(PGA) 对数标准差
SIGMA_LG_PGV = 0.271   # GB18306 表注 lg(PGV) 对数标准差

# ---- 震源几何 / 近场饱和 / 剪枝 ----
WEIGHT_M_MIN = float(os.environ.get("EEW_WEIGHT_M_MIN", "6.0"))   # 点源→线源权重起始震级
WEIGHT_M_MAX = float(os.environ.get("EEW_WEIGHT_M_MAX", "7.5"))   # 完全线源震级
ENVELOPE_FACTOR = float(os.environ.get("EEW_ENVELOPE_FACTOR", "2.0"))   # 破裂包络因子（最坏情况单向/双向）
RUPTURE_A = float(os.environ.get("EEW_RUPTURE_A", "-2.42"))              # Wells-Coppersmith(1994) 全类型地下破裂长度 RLD:
RUPTURE_B = float(os.environ.get("EEW_RUPTURE_B", "0.59"))               # log10(RLD)=B*M+A, km；有限断层几何用 RLD 而非地表 SRL
ABSORPTION_D = float(os.environ.get("EEW_ABSORPTION_D", "0.0"))          # 高频介质吸收项 -D*Rhyp（默认关）
PGA_MAX_CM_S2 = float(os.environ.get("EEW_PGA_MAX_CM_S2", "1176"))       # 近场 PGA 物理上限 1.2g
SATURATION_MAG = float(os.environ.get("EEW_SATURATION_MAG", "7.5"))      # 启用近场饱和的最低震级
PRUNE_INTENSITY = float(os.environ.get("EEW_PRUNE_INTENSITY", "0.5"))    # 计算剪枝阈值（默认对齐 FADE_I_MIN）
NO_FEEL_INTENSITY = float(os.environ.get("EEW_NO_FEEL_INTENSITY", "1.5"))# 低于此标记为“无感”
INTENSITY_FLOOR = float(os.environ.get("EEW_INTENSITY_FLOOR", "0.0"))    # 烈度物理下限（不改策略阈值）
DEEP_MARK_MIN = float(os.environ.get("EEW_DEEP_MARK_MIN", "30"))          # 深源不确定度标记起点
DEEP_MARK_MAX = float(os.environ.get("EEW_DEEP_MARK_MAX", "120"))         # 深源不确定度标记终点（超过视为确定深源）
DEEP_CORR_MIN = float(os.environ.get("EEW_DEEP_CORR_MIN", "60"))          # 深源主修正区间起点
DEEP_CORR_MAX = float(os.environ.get("EEW_DEEP_CORR_MAX", "100"))         # 深源主修正区间终点
JMA_LARGE_MAG = float(os.environ.get("EEW_JMA_LARGE_MAG", "8.0"))         # JMA 大震 Mj→Mw 上修起点
JMA_LARGE_OFFSET = float(os.environ.get("EEW_JMA_LARGE_OFFSET", "0.3"))   # JMA 大震上修量（经验近似）
ZONE_BUFFER_KM = float(os.environ.get("EEW_ZONE_BUFFER_KM", "40"))        # 分区边界缓冲混合宽度
MAG_JUMP_TOLERANCE = float(os.environ.get("EEW_MAG_JUMP_TOLERANCE", "0.2"))      # 震级上修采用阈值
MAG_DOWNGRADE_TOLERANCE = float(os.environ.get("EEW_MAG_DOWNGRADE_TOLERANCE", "0.3"))  # 震级下调确认阈值
FAULT_RADIUS_KM = float(os.environ.get("EEW_FAULT_RADIUS_KM", "100"))            # GEM 断层候选搜索半径（km）
FAULT_CANDIDATE_MAX = int(os.environ.get("EEW_FAULT_CANDIDATE_MAX", "5"))      # 参与概率加权的断层候选数
FAULT_PROB_SIGMA_KM = float(os.environ.get("EEW_FAULT_PROB_SIGMA_KM", "40"))     # 距离似然 sigma（km）
FAULT_MIN_PROB = float(os.environ.get("EEW_FAULT_MIN_PROB", "0.05"))          # 分配概率下限
FAULT_RUP_POWER = float(os.environ.get("EEW_FAULT_RUP_POWER", "4"))          # 多候选 R_rup soft-min 融合幂指数
SUBDUCTION_PRIOR_MAG = float(os.environ.get("EEW_SUBDUCTION_PRIOR_MAG", "7.0"))   # 俯冲带先验启用震级
SUBDUCTION_PRIOR_BOOST = float(os.environ.get("EEW_SUBDUCTION_PRIOR_BOOST", "20.0"))  # 俯冲逆冲候选先验倍率
KAPPA_MIN = float(os.environ.get("EEW_KAPPA_MIN", "2.0"))                        # 包络系数 κ 下限（用户确认 2.0）
KAPPA_MAX = float(os.environ.get("EEW_KAPPA_MAX", "2.5"))                        # 特大地震包络系数上限
# 学术模式：关闭产品层人为控制（远场无感置零、最坏候选抬升），
# 烈度按 GB/T 17742-2020 原始映射并取无感下限 1.0；默认关闭（产品模式）
ACADEMIC_INTENSITY = os.environ.get("EEW_ACADEMIC_INTENSITY", "0") in ("1", "true", "yes", "on")
KAPPA_M_MIN = float(os.environ.get("EEW_KAPPA_M_MIN", "6.5"))                    # κ(M) 过渡起始震级
KAPPA_M_MAX = float(os.environ.get("EEW_KAPPA_M_MAX", "8.5"))                    # κ(M) 过渡终点震级
AZIMUTH_SIGMA_DEG = float(os.environ.get("EEW_AZIMUTH_SIGMA_DEG", "15"))         # 方位不确定度（度），用于径向兜底线源
AZIMUTH_SAMPLES = int(os.environ.get("EEW_AZIMUTH_SAMPLES", "7"))                # 方位兜底采样数（含中心）
MECH_MATCH_DIST_KM = float(os.environ.get("EEW_MECH_MATCH_DIST_KM", "50"))       # 机制解更新匹配容差（km）
MECH_MATCH_TIME_S = float(os.environ.get("EEW_MECH_MATCH_TIME_S", "600"))      # 机制解更新匹配容差（秒，10min）
MECH_MATCH_MAG = float(os.environ.get("EEW_MECH_MATCH_MAG", "0.5"))          # 机制解更新匹配容差（0.5 级）
DIRECTIONALITY_ENABLED = os.environ.get("EEW_DIRECTIONALITY_ENABLED", "0") != "0"
# 感知淡出下限：产品模式在 [FADE_I_MIN, NO_FEEL_INTENSITY] 内 smoothstep 淡出到 0（连续，无截断跳变）
FADE_I_MIN = float(os.environ.get("EEW_FADE_I_MIN", "0.5"))

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VS30_BIN = os.environ.get("EEW_VS30_FILE", os.path.join(_BASE_DIR, "data", "vs30_china.bin"))
VS30_META = os.environ.get("EEW_VS30_META", os.path.join(_BASE_DIR, "data", "vs30_china.json"))
VS30_BOREHOLE_BIN = os.environ.get("EEW_VS30_BOREHOLE_FILE", os.path.join(_BASE_DIR, "data", "vs30_borehole.bin"))
VS30_BOREHOLE_META = os.environ.get("EEW_VS30_BOREHOLE_META", os.path.join(_BASE_DIR, "data", "vs30_borehole.json"))
ML_MODEL = os.environ.get("EEW_ML_MODEL", os.path.join(_BASE_DIR, "models", "intensity_residual.onnx"))
ENGINE_CONFIG_PATH = os.environ.get("EEW_ENGINE_CONFIG", os.path.join(_BASE_DIR, "engine_config.json"))


# ==================== 引擎参数配置（engine_config.json，环境变量优先） ====================
_ENGINE_CFG = {
    "FAR_FIELD_KM": ("FAR_FIELD_KM", "EEW_FAR_FIELD_KM"),
    "PGA_FLOOR_CM_S2": ("PGA_FLOOR_CM_S2", "EEW_PGA_FLOOR_CM_S2"),
    "PGV_FLOOR_CM_S": ("PGV_FLOOR_CM_S", "EEW_PGV_FLOOR_CM_S"),
    "MAG_SIGMA": ("MAG_SIGMA", "EEW_MAG_SIGMA"),
    "R_SIGMA_KM": ("R_SIGMA_KM", "EEW_R_SIGMA_KM"),
    "SIGMA_EXTRA_DEEP": ("SIGMA_EXTRA_DEEP", "EEW_SIGMA_EXTRA_DEEP"),
    "SIGMA_EXTRA_FAR": ("SIGMA_EXTRA_FAR", "EEW_SIGMA_EXTRA_FAR"),
    "SIGMA_MAX": ("SIGMA_MAX", "EEW_SIGMA_MAX"),
    "PRUNE_INTENSITY": ("PRUNE_INTENSITY", "EEW_PRUNE_INTENSITY"),
    "NO_FEEL_INTENSITY": ("NO_FEEL_INTENSITY", "EEW_NO_FEEL_INTENSITY"),
    "FADE_I_MIN": ("FADE_I_MIN", "EEW_FADE_I_MIN"),
    "INTENSITY_FLOOR": ("INTENSITY_FLOOR", "EEW_INTENSITY_FLOOR"),
    "ZONE_BUFFER_KM": ("ZONE_BUFFER_KM", "EEW_ZONE_BUFFER_KM"),
    "MAG_JUMP_TOLERANCE": ("MAG_JUMP_TOLERANCE", "EEW_MAG_JUMP_TOLERANCE"),
    "MAG_DOWNGRADE_TOLERANCE": ("MAG_DOWNGRADE_TOLERANCE", "EEW_MAG_DOWNGRADE_TOLERANCE"),
    "FAULT_RADIUS_KM": ("FAULT_RADIUS_KM", "EEW_FAULT_RADIUS_KM"),
    "FAULT_CANDIDATE_MAX": ("FAULT_CANDIDATE_MAX", "EEW_FAULT_CANDIDATE_MAX"),
    "FAULT_PROB_SIGMA_KM": ("FAULT_PROB_SIGMA_KM", "EEW_FAULT_PROB_SIGMA_KM"),
    "FAULT_MIN_PROB": ("FAULT_MIN_PROB", "EEW_FAULT_MIN_PROB"),
    "FAULT_RUP_POWER": ("FAULT_RUP_POWER", "EEW_FAULT_RUP_POWER"),
    "SUBDUCTION_PRIOR_MAG": ("SUBDUCTION_PRIOR_MAG", "EEW_SUBDUCTION_PRIOR_MAG"),
    "SUBDUCTION_PRIOR_BOOST": ("SUBDUCTION_PRIOR_BOOST", "EEW_SUBDUCTION_PRIOR_BOOST"),
    "KAPPA_MIN": ("KAPPA_MIN", "EEW_KAPPA_MIN"),
    "KAPPA_MAX": ("KAPPA_MAX", "EEW_KAPPA_MAX"),
    "KAPPA_M_MIN": ("KAPPA_M_MIN", "EEW_KAPPA_M_MIN"),
    "KAPPA_M_MAX": ("KAPPA_M_MAX", "EEW_KAPPA_M_MAX"),
    "AZIMUTH_SIGMA_DEG": ("AZIMUTH_SIGMA_DEG", "EEW_AZIMUTH_SIGMA_DEG"),
    "AZIMUTH_SAMPLES": ("AZIMUTH_SAMPLES", "EEW_AZIMUTH_SAMPLES"),
    "MECH_MATCH_DIST_KM": ("MECH_MATCH_DIST_KM", "EEW_MECH_MATCH_DIST_KM"),
    "MECH_MATCH_TIME_S": ("MECH_MATCH_TIME_S", "EEW_MECH_MATCH_TIME_S"),
    "MECH_MATCH_MAG": ("MECH_MATCH_MAG", "EEW_MECH_MATCH_MAG"),
    "PGV_SITE_AMP": ("PGV_SITE_AMP", "EEW_PGV_SITE_AMP"),
    "SIGMA_M_EARLY": ("SIGMA_M_EARLY", "EEW_SIGMA_M_EARLY"),
    "SIGMA_M_MID": ("SIGMA_M_MID", "EEW_SIGMA_M_MID"),
    "SIGMA_M_LATE": ("SIGMA_M_LATE", "EEW_SIGMA_M_LATE"),
    "SIGMA_M_FINAL": ("SIGMA_M_FINAL", "EEW_SIGMA_M_FINAL"),
    "R_SIGMA_DEEP_ADD": ("R_SIGMA_DEEP_ADD", "EEW_R_SIGMA_DEEP_ADD"),
    "R_SIGMA_FAR_ADD": ("R_SIGMA_FAR_ADD", "EEW_R_SIGMA_FAR_ADD"),
    "R_SIGMA_EARLY_ADD": ("R_SIGMA_EARLY_ADD", "EEW_R_SIGMA_EARLY_ADD"),
    "FAULT_CANDIDATE_MAX_GRID": ("FAULT_CANDIDATE_MAX_GRID", "EEW_FAULT_CANDIDATE_MAX_GRID"),
    "SOURCE_MIX_CONSERVATIVE": ("SOURCE_MIX_CONSERVATIVE", "EEW_SOURCE_MIX_CONSERVATIVE"),
    "ACADEMIC_INTENSITY": ("ACADEMIC_INTENSITY", "EEW_ACADEMIC_INTENSITY"),
    "PGV_CORR": ("PGV_CORR", "EEW_PGV_CORR"),
    "PGV_CORR_SCALE": ("PGV_CORR_SCALE", "EEW_PGV_CORR_SCALE"),
    "PGV_CORR_MODE": ("PGV_CORR_MODE", "EEW_PGV_CORR_MODE"),
    "MECH_FUSION_P": ("MECH_FUSION_P", "EEW_MECH_FUSION_P"),
    "MECH_CONFLICT_DEG": ("MECH_CONFLICT_DEG", "EEW_MECH_CONFLICT_DEG"),
    "PGA_SAT_MODE": ("PGA_SAT_MODE", "EEW_PGA_SAT_MODE"),
    "SIGMA_ATT_MODE": ("SIGMA_ATT_MODE", "EEW_SIGMA_ATT_MODE"),
    "SITE_NL_MODE": ("SITE_NL_MODE", "EEW_SITE_NL_MODE"),
    "SITE_NL_C": ("SITE_NL_C", "EEW_SITE_NL_C"),
    "GMPE_REGIONAL_ENABLED": ("GMPE_REGIONAL_ENABLED", "EEW_GMPE_REGIONAL"),
}


# 整型参数：配置文件加载时按 int 转换（float 会导致切片/range 运行期 TypeError）
_INT_CFG_PARAMS = {"FAULT_CANDIDATE_MAX", "FAULT_CANDIDATE_MAX_GRID", "AZIMUTH_SAMPLES"}
# 开关型参数：接受 0/1/true/false/on/off（与对应环境变量取值口径一致）
_BOOL_CFG_PARAMS = {"PGV_SITE_AMP", "PGV_CORR", "ACADEMIC_INTENSITY", "GMPE_REGIONAL_ENABLED"}


def apply_config(cfg=None):
    """从 engine_config.json（或传入 dict）覆盖引擎可调参数；已设置的环境变量优先。"""
    if cfg is None:
        cfg = {}
        if os.path.exists(ENGINE_CONFIG_PATH):
            try:
                with open(ENGINE_CONFIG_PATH, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception as e:
                print("[intensity_engine] engine_config.json 加载失败: %s" % e)
    if not isinstance(cfg, dict):
        return
    for key, (gname, env) in _ENGINE_CFG.items():
        if env in os.environ:
            continue
        if key not in cfg:
            continue
        val = cfg[key]
        try:
            if gname in ("PGA_SAT_MODE", "SIGMA_ATT_MODE", "PGV_CORR_MODE", "SITE_NL_MODE"):
                globals()[gname] = str(val)
            elif key in _BOOL_CFG_PARAMS:
                if isinstance(val, str):
                    globals()[gname] = val.strip().lower() in ("1", "true", "yes", "on")
                else:
                    globals()[gname] = bool(float(val))
            elif key in _INT_CFG_PARAMS:
                globals()[gname] = int(round(float(val)))
            else:
                globals()[gname] = float(val)
        except (TypeError, ValueError):
            print("[intensity_engine] 参数 %s 非法: %r" % (key, val))


def engine_params():
    """当前生效参数快照（用于面板展示/日志）。"""
    return {key: globals()[gname] for key, (gname, _env) in _ENGINE_CFG.items()}


# ==================== 分区定义 ====================
ZONE_EAST = "东部强震区"
ZONE_MODERATE = "中强地震区"
ZONE_XINJIANG = "新疆区"
ZONE_QINGZANG = "青藏区"

# 近似边界多边形（lng, lat 顺序点，逆时针；最后一个点闭合）。参考 GB18306-2015
# 衰减关系分区图（以地震区/带为基本单元）粗略勾勒，非官方发布数据。
ZONE_POLYGONS = {
    ZONE_XINJIANG: [
        (73.5, 49.5), (87.5, 49.5), (91.0, 48.0), (96.0, 43.5),
        (92.5, 40.0), (90.5, 39.5), (87.5, 37.0), (83.5, 36.0),
        (79.5, 36.8), (76.5, 38.2), (74.0, 40.5), (73.5, 49.5),
    ],
    ZONE_QINGZANG: [
        (78.0, 27.0), (78.0, 28.5), (80.0, 29.0), (84.0, 28.5),
        (88.0, 28.0), (92.0, 27.8), (94.5, 27.2), (96.5, 26.5),
        (97.5, 25.0), (98.2, 23.5), (99.0, 22.5), (100.0, 21.8),
        (101.5, 21.2), (102.0, 22.0), (102.5, 23.2), (102.8, 24.2),
        (102.2, 25.2), (101.8, 26.0), (101.3, 27.3), (100.6, 28.2),
        (100.0, 29.0), (99.2, 30.2), (98.8, 31.5), (99.5, 32.5),
        (101.0, 33.0), (102.0, 33.8), (103.0, 34.5), (103.5, 35.5),
        (102.5, 36.5), (101.0, 37.5), (99.8, 38.8), (98.5, 40.0),
        (96.0, 40.5), (94.0, 39.5), (92.0, 39.0), (90.5, 38.5),
        (88.5, 38.3), (86.5, 38.0), (84.5, 37.2), (82.5, 36.2),
        (80.5, 35.0), (78.5, 33.8), (78.0, 32.0), (78.0, 29.0),
    ],
    ZONE_EAST: [  # 华北 + 东南沿海两个独立多边形，分别判定
        [(105.5, 41.8), (110.0, 42.5), (114.0, 41.5), (118.0, 41.0),
         (121.0, 40.0), (122.5, 38.5), (122.0, 36.5), (120.5, 35.0),
         (118.5, 34.0), (117.0, 33.5), (115.0, 33.0), (113.0, 32.5),
         (110.5, 32.0), (108.0, 31.5), (106.0, 32.0), (105.0, 33.5),
         (104.5, 35.0), (105.0, 36.5), (105.5, 38.0), (105.0, 39.5),
         (105.5, 41.8)],
        [(109.0, 18.0), (108.5, 18.6), (109.0, 19.5), (110.5, 20.2),
         (112.5, 20.5), (114.5, 21.0), (116.0, 21.5), (117.5, 22.0),
         (119.0, 22.5), (120.0, 23.5), (121.0, 25.0), (121.5, 26.5),
         (120.5, 26.0), (119.5, 25.0), (118.5, 24.5), (117.0, 24.0),
         (115.5, 23.5), (114.0, 23.5), (112.0, 23.2), (110.5, 22.5),
         (109.5, 21.8), (108.8, 21.0), (109.0, 20.5), (109.0, 18.0)],
    ],
}


# ==================== GB18306-2015 系数（表4 PGA / 表5 PGV，长轴/短轴） ====================
# 结构: 分区 -> (PGA, PGV) -> {"long": (A, B, A_hi, B_hi, C, D, E), "short": ...}
# 索引: 0=A, 1=B (M<=6.5); 2=A_hi, 3=B_hi (M>6.5); 4=C, 5=D, 6=E
_LOW, _LOW_B = 0, 1
_HI, _HI_B = 2, 3
_C, _D, _E = 4, 5, 6

_COEF = {
    ZONE_EAST: {
        "PGA": {
            "long":  (1.979, 0.671, 3.533, 0.432, -2.315, 2.088, 0.399),
            "short": (1.176, 0.660, 2.753, 0.418, -2.004, 0.944, 0.447),
        },
        "PGV": {
            "long":  (-0.363, 0.791, 1.437, 0.513, -2.103, 2.088, 0.399),
            "short": (-1.147, 0.788, 0.712, 0.502, -1.825, 0.944, 0.447),
        },
    },
    ZONE_MODERATE: {
        "PGA": {
            "long":  (2.417, 0.498, 3.706, 0.298, -2.079, 2.802, 0.295),
            "short": (1.715, 0.471, 2.690, 0.321, -1.723, 1.295, 0.331),
        },
        "PGV": {
            "long":  (0.093, 0.621, 1.640, 0.382, -1.889, 2.802, 0.295),
            "short": (-0.589, 0.601, 0.671, 0.407, -1.559, 1.295, 0.331),
        },
    },
    ZONE_XINJIANG: {
        "PGA": {
            "long":  (1.791, 0.720, 3.403, 0.472, -2.389, 1.772, 0.424),
            "short": (0.983, 0.713, 2.610, 0.463, -2.118, 0.825, 0.465),
        },
        "PGV": {
            "long":  (-0.547, 0.840, 1.310, 0.554, -2.181, 1.772, 0.424),
            "short": (-1.351, 0.843, 0.569, 0.549, -1.945, 0.825, 0.465),
        },
    },
    ZONE_QINGZANG: {
        "PGA": {
            "long":  (2.387, 0.645, 3.807, 0.411, -2.416, 2.647, 0.366),
            "short": (1.003, 0.609, 2.457, 0.388, -1.854, 0.612, 0.457),
        },
        "PGV": {
            "long":  (-0.064, 0.766, 1.714, 0.491, -2.205, 2.647, 0.366),
            "short": (-1.301, 0.741, 0.443, 0.474, -1.696, 0.612, 0.457),
        },
    },
}

# 分区烈度衰减标准差 σ（GB18306-2015 表1），用于输出不确定性
ZONE_SIGMA = {
    ZONE_EAST: 0.5826,
    ZONE_MODERATE: 0.5200,
    ZONE_XINJIANG: 0.5924,
    ZONE_QINGZANG: 0.6636,
}


# ==================== 基础函数 ====================
def calculate_distance(lat1, lng1, lat2, lng2):
    """球面大圆距离（km），Haversine"""
    rad_lat1, rad_lng1, rad_lat2, rad_lng2 = map(math.radians, [lat1, lng1, lat2, lng2])
    d_lat = rad_lat2 - rad_lat1
    d_lng = rad_lng2 - rad_lng1
    a = math.sin(d_lat / 2) ** 2 + math.cos(rad_lat1) * math.cos(rad_lat2) * math.sin(d_lng / 2) ** 2
    return 2 * math.asin(math.sqrt(a)) * 6371


def _point_in_poly(lat, lng, poly):
    """射线法判断点是否在多边形内（poly: [(lng,lat),...]）"""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > lat) != (yj > lat)) and (lng < (xj - xi) * (lat - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def zone_for(lat, lng, override=None):
    """返回地震动衰减分区；override 为 None 或合法分区名。"""
    if override:
        if override in _COEF:
            return override
        raise ValueError("未知分区: %r（可选: %s）" % (override, "/".join(_COEF)))
    if _point_in_poly(lat, lng, ZONE_POLYGONS[ZONE_XINJIANG]):
        return ZONE_XINJIANG
    if _point_in_poly(lat, lng, ZONE_POLYGONS[ZONE_QINGZANG]):
        return ZONE_QINGZANG
    if any(_point_in_poly(lat, lng, p) for p in ZONE_POLYGONS[ZONE_EAST]):
        return ZONE_EAST
    return ZONE_MODERATE


# ==================== 区域断层方向库 + 线源模型 ====================
# 条目: (名称, lat_min, lat_max, lng_min, lng_max, 走向/方位角°北偏东)
# 示例走向为近似值，可用 data/faults.json 追加/覆盖；未命中时回退“径向线源”保守近似。
FAULT_STRIKES_DEFAULT = [
    ("龙门山断裂带", 30.0, 34.0, 102.5, 105.8, 45.0),
    ("鲜水河断裂带", 29.0, 32.5, 100.0, 102.5, 135.0),
    ("安宁河-则木河断裂", 26.0, 29.5, 101.5, 103.2, 10.0),
    ("小江断裂带", 23.0, 26.5, 102.5, 104.5, 10.0),
    ("红河断裂带", 22.0, 26.0, 100.0, 103.5, 135.0),
]
_fault_db = None          # 旧版 6 元组方框库（向后兼容，最后兜底）
_gem_faults = None        # GEM 全球活动断层（折线几何）
_mech_overrides = []      # 已注册的震源机制解（USGS 延迟更新）
_MECH_LOCK = threading.Lock()

# 破裂长度系数注册表（log10(RLD)=B*M+A，km）——有限断层几何用**地下破裂长度 RLD**：
# Wells & Coppersmith (1994) 表2 RLD：走滑/逆冲/正断分类型式；
# 未知破裂类型用默认 RUPTURE_A/B 全类型 RLD。俯冲带系数未核实原文前占位不启用。
# 注：WC94 未标定到 M9，超大震需封顶（见 rupture_length_km）。
RUPTURE_COEFS = {
    "strike_slip": {"A": -2.57, "B": 0.62},
    "reverse": {"A": -0.76, "B": 0.45},
    "normal": {"A": -1.14, "B": 0.50},
    # Blaser et al. (2010) 俯冲带系数尚未核实原文，暂占位不启用
    "subduction_interface": None,
    "subduction_intraslab": None,
}
GEM_FAULT_FILE = os.environ.get("EEW_GEM_FAULT_FILE", os.path.join(_BASE_DIR, "data", "faults_gem.json"))
GEM_LOCAL_FAULT_FILE = os.environ.get("EEW_GEM_LOCAL_FAULT_FILE", os.path.join(_BASE_DIR, "data", "faults_local.json"))


def _gem_fault_paths():
    """按文件名顺序加载 data/faults_gem*.json 多区域断层（中国、欧洲/土耳其等），
    本地覆盖文件 faults_local.json 最后加载（可追加/覆盖）。"""
    paths = []
    try:
        for fn in sorted(os.listdir(os.path.join(_BASE_DIR, "data"))):
            if fn.startswith("faults_gem") and fn.endswith(".json"):
                p = os.path.join(_BASE_DIR, "data", fn)
                if p not in paths:
                    paths.append(p)
    except OSError:
        pass
    if GEM_FAULT_FILE not in paths and os.path.exists(GEM_FAULT_FILE):
        paths.append(GEM_FAULT_FILE)
    if GEM_LOCAL_FAULT_FILE not in paths and os.path.exists(GEM_LOCAL_FAULT_FILE):
        paths.append(GEM_LOCAL_FAULT_FILE)
    return paths


def _parse_triplet(v):
    """解析 GEM 的 (值,最小值,最大值) 三元组字符串/数值，返回主值或 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().strip("()[]").replace(" ", "")
    try:
        parts = [float(x) for x in s.split(",") if x]
        return parts[0] if parts else None
    except ValueError:
        return None


def _load_gem_faults():
    """加载 GEM 全球活动断层（data/faults_gem.json，可被 faults_local.json 追加/覆盖）。
    预计算每条断层的包围盒与线段集；折线点统一为 (lat, lng)。"""
    global _gem_faults
    if _gem_faults is not None:
        return _gem_faults
    faults = []
    for path in _gem_fault_paths():
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("faults", data) if isinstance(data, dict) else data
            for it in items:
                if not isinstance(it, dict):
                    continue
                tr = it.get("trace") or []
                pts = []
                for p in tr:
                    if isinstance(p, (list, tuple)) and len(p) >= 2:
                        try:
                            pts.append((float(p[1]), float(p[0])))
                        except (TypeError, ValueError):
                            continue
                if len(pts) < 2:
                    continue
                lats = [p[0] for p in pts]
                lngs = [p[1] for p in pts]
                fid = str(it.get("id") or ("gem_%d" % (len(faults) + 1)))
                faults.append({
                    "id": fid,
                    "name": str(it.get("name") or it.get("id") or fid),
                    "slip_type": str(it.get("slip_type") or ""),
                    "dip": _parse_triplet(it.get("dip")),
                    "rake": _parse_triplet(it.get("rake")),
                    "slip_rate": _parse_triplet(it.get("slip_rate")),
                    "trace": pts,
                    "bbox": (min(lats), max(lats), min(lngs), max(lngs)),
                    "segments": [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)],
                })
        except Exception as e:
            print("[intensity_engine] 断层库加载失败 %s: %s" % (path, e))
    _gem_faults = faults
    return _gem_faults


def _load_fault_db():
    """旧版 6 元组方框库（名称, lat1, lat2, lng1, lng2, 走向），保留向后兼容。"""
    global _fault_db
    if _fault_db is not None:
        return _fault_db
    db = list(FAULT_STRIKES_DEFAULT)
    p = os.path.join(_BASE_DIR, "data", "faults.json")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                extra = json.load(f)
            if isinstance(extra, list):
                for item in extra:
                    if isinstance(item, (list, tuple)) and len(item) == 6:
                        db.append(tuple(item))
        except Exception as e:
            print("[intensity_engine] faults.json 加载失败: %s" % e)
    _fault_db = db
    return _fault_db


def strike_for(lat, lng):
    """旧版方框库走向查询；未命中返回 (None, None)。仅供向后兼容。"""
    for name, la1, la2, lo1, lo2, strike in _load_fault_db():
        if la1 <= lat <= la2 and lo1 <= lng <= lo2:
            return float(strike), name
    return None, None


def _pt_to_polyline_km(lat, lng, pts, eq_lat, eq_lng):
    """点到折线的最小距离（km）；同时返回最近线段的局地走向（°北偏东）。
    逐线段用中点纬度做局部等距投影，避免长迹线单点 kx 误差。"""
    lat0, lng0 = eq_lat, eq_lng
    ex_raw, ey_raw = (lng - lng0), (lat - lat0)
    best = float("inf")
    best_strike = None
    for i in range(len(pts) - 1):
        (la1, ln1), (la2, ln2) = pts[i], pts[i + 1]
        kx = 111.32 * math.cos(math.radians(0.5 * (la1 + la2)))
        ax, ay = (ln1 - lng0) * kx, (la1 - lat0) * 111.32
        bx, by = (ln2 - lng0) * kx, (la2 - lat0) * 111.32
        ex, ey = ex_raw * kx, ey_raw * 111.32
        dx, dy = bx - ax, by - ay
        denom = dx * dx + dy * dy
        if denom > 0:
            t = ((ex - ax) * dx + (ey - ay) * dy) / denom
            t = max(0.0, min(1.0, t))
            cx, cy = ax + t * dx, ay + t * dy
            d = math.hypot(ex - cx, ey - cy)
        else:
            d = math.hypot(ex - ax, ey - ay)
        if d < best:
            best = d
            best_strike = math.degrees(math.atan2(dx, dy)) % 360.0
    return best, best_strike


def _nearest_fault_strike(eq_lat, eq_lng, radius_km=300.0):
    """径向兜底时取区域最近断层走向作为方位先验；找不到返回 None（纯径向）。"""
    dlat = radius_km / 111.32
    dlng = radius_km / (111.32 * math.cos(math.radians(eq_lat)))
    best_d, best_strike = float("inf"), None
    for f in _load_gem_faults():
        bmin_lat, bmax_lat, bmin_lng, bmax_lng = f["bbox"]
        if bmax_lat < eq_lat - dlat or bmin_lat > eq_lat + dlat:
            continue
        if bmax_lng < eq_lng - dlng or bmin_lng > eq_lng + dlng:
            continue
        d, st = _pt_to_polyline_km(eq_lat, eq_lng, f["trace"], eq_lat, eq_lng)
        if d < best_d:
            best_d, best_strike = d, st
    return best_strike


def register_focal_mechanism(lat, lng, time_epoch, mag, strike, dip=None, rake=None,
                             source="usgs", event_id=None, name=""):
    """注册一次震源机制解（USGS 延迟更新）。按事件ID去重，同事件更新则替换。
    仅保留最近 2 小时内的条目。"""
    global _mech_overrides
    entry = {
        "id": event_id, "name": name or ("机制解 %s" % (event_id or "")),
        "lat": float(lat), "lng": float(lng), "time": float(time_epoch),
        "mag": float(mag), "strike": float(strike) % 360.0,
        "dip": float(dip) if dip is not None else None,
        "rake": float(rake) if rake is not None else None,
        "source": source, "registered": time.time(),
    }
    with _MECH_LOCK:
        _mech_overrides = [o for o in _mech_overrides if o["time"] >= time.time() - 2 * 3600]
        if event_id:
            _mech_overrides = [o for o in _mech_overrides if o.get("id") != event_id]
        _mech_overrides.append(entry)
        if len(_mech_overrides) > 200:
            _mech_overrides = _mech_overrides[-200:]


def match_focal_mechanism(lat, lng, time_epoch=None, mag=None):
    """按 50km / 10min / 0.5级 容差匹配已注册机制解；返回最佳匹配项或 None。"""
    t = float(time_epoch) if time_epoch is not None else time.time()
    best, best_score = None, None
    with _MECH_LOCK:
        for o in _mech_overrides:
            if o["time"] < time.time() - 2 * 3600:
                continue
            if abs(o["time"] - t) > MECH_MATCH_TIME_S:
                continue
            d = calculate_distance(lat, lng, o["lat"], o["lng"])
            if d > MECH_MATCH_DIST_KM:
                continue
            if mag is not None and abs(float(mag) - o["mag"]) > MECH_MATCH_MAG:
                continue
            score = d / 100.0 + abs(o["time"] - t) / 3600.0
            if best_score is None or score < best_score:
                best_score, best = score, o
    return best


def _rupture_class(slip_type):
    st = (slip_type or "").lower()
    if "strike" in st or "sinistral" in st or "dextral" in st:
        return "strike_slip"
    if "reverse" in st or "thrust" in st:
        return "reverse"
    if "normal" in st:
        return "normal"
    if "subduction" in st or "interface" in st or "intraslab" in st:
        return "subduction_interface"
    return None


# Cheng et al. (2020) SRL 91:248-261 大陆 RLD（log10(RLD)=a+b*Mw, km）
# 走滑双线性（Mw=6.7）+ 东西分界 105°E；逆冲用文中 Bls10 大陆逆冲式
# 注：原文西/东支截距在 Mw=6.7 与小震支不连续（36→41/40 km）。此处保持斜率、
# 将截距重锚到小震支在 6.7 的值，保证破裂长度随震级连续（EEW 刚性约束）。
CHENG_RLD = {
    "ss_small": (-2.26, 0.57),
    "ss_west": (-3.00, 0.68),   # 原文 -2.94，重锚连续
    "ss_east": (-0.65, 0.33),   # 基文 -0.61，重锚连续
    "ss_all": (-2.45, 0.61),
    "all": (-2.67, 0.63),
    "reverse": (-2.17, 0.54),
    "normal": (-1.14, 0.50),
}
CHENG_EW_LON = 105.0
CHENG_SS_BREAK_M = 6.7
RUPTURE_RELATION = os.environ.get("EEW_RUPTURE_RELATION", "cheng2020")  # cheng2020|wc94


def _cheng_rld_km(mag, slip_type=None, lon=None):
    m = float(mag)
    cls = _rupture_class(slip_type)
    if cls == "strike_slip":
        if m < CHENG_SS_BREAK_M:
            a, b = CHENG_RLD["ss_small"]
        elif lon is not None and float(lon) >= CHENG_EW_LON:
            a, b = CHENG_RLD["ss_east"]
        elif lon is not None:
            a, b = CHENG_RLD["ss_west"]
        else:
            a, b = CHENG_RLD["ss_all"]
    elif cls in ("reverse", "subduction_interface"):
        a, b = CHENG_RLD["reverse"]
    elif cls == "normal":
        a, b = CHENG_RLD["normal"]
    else:
        a, b = CHENG_RLD["all"]
    return 10.0 ** (a + b * m)


def rupture_length_km(mag, slip_type=None, lon=None):
    """地下破裂长度 RLD（km）。默认 Cheng et al. (2020) 中国大陆关系；
    EEW_RUPTURE_RELATION=wc94 时用 WC94 RLD。M 外推封顶 400 km。"""
    m = float(mag)
    if RUPTURE_RELATION == "wc94":
        cls = _rupture_class(slip_type)
        coef = RUPTURE_COEFS.get(cls) if cls else None
        if coef:
            return min(10.0 ** (coef["B"] * m + coef["A"]), 400.0)
        return min(10.0 ** (RUPTURE_B * m + RUPTURE_A), 400.0)
    return min(_cheng_rld_km(m, slip_type, lon), 400.0)


def envelope_factor(mag):
    """包络系数 κ(M)：M<=KAPPA_M_MIN 恒为 KAPPA_MIN（2.0）；
    KAPPA_M_MIN~KAPPA_M_MAX smoothstep 过渡到 KAPPA_MAX；之后恒为 KAPPA_MAX。"""
    m = float(mag)
    if m <= KAPPA_M_MIN:
        return float(KAPPA_MIN)
    if m >= KAPPA_M_MAX:
        return float(KAPPA_MAX)
    t = (m - KAPPA_M_MIN) / (KAPPA_M_MAX - KAPPA_M_MIN)
    s = 3.0 * t * t - 2.0 * t * t * t
    return KAPPA_MIN + (KAPPA_MAX - KAPPA_MIN) * s


def _fault_search_radius(mag):
    """候选断层搜索半径（km）：M>=7 时按破裂长度放宽（特大地震震中常距断层
    迹线数十至上百公里，如俯冲带），上限 300km；小震用默认 FAULT_RADIUS_KM。"""
    if mag is None:
        return FAULT_RADIUS_KM
    m = float(mag)
    if m < 7.0:
        return FAULT_RADIUS_KM
    return max(FAULT_RADIUS_KM, min(300.0, rupture_length_km(m) * 0.5 + 60.0))


def candidates_for(eq_lat, eq_lng, time_epoch=None, mag=None):
    """获取震中附近断层候选（GEM + USGS 机制解高权重融合），按概率降序。
    机制解命中时不再唯一覆盖，而是以 p=MECH_FUSION_P（默认 0.7）作为高权重
    候选与 GEM 候选融合（MECH_FUSION_P>=1 或 GEM 无候选时退化为唯一覆盖），
    避免机制解误差/余震误匹配覆盖正确断层先验；is_override 标记机制解来源。
    返回 list[dict]: fault_id/name/strike/dip/rake/slip_type/distance_km/prob/is_override"""
    ov = match_focal_mechanism(eq_lat, eq_lng, time_epoch, mag)
    cands = []
    r_km = _fault_search_radius(mag)
    dlat = r_km / 111.32
    dlng = r_km / (111.32 * math.cos(math.radians(eq_lat)))
    for f in _load_gem_faults():
        bmin_lat, bmax_lat, bmin_lng, bmax_lng = f["bbox"]
        if bmax_lat < eq_lat - dlat or bmin_lat > eq_lat + dlat:
            continue
        if bmax_lng < eq_lng - dlng or bmin_lng > eq_lng + dlng:
            continue
        d, st = _pt_to_polyline_km(eq_lat, eq_lng, f["trace"], eq_lat, eq_lng)
        if d <= r_km and st is not None:
            cands.append({
                "fault_id": f["id"], "name": f["name"], "strike": st,
                "dip": f.get("dip"), "rake": f.get("rake"),
                "slip_type": f.get("slip_type", ""),
                "distance_km": d, "prob": 0.0, "is_override": False,
                "slip_rate": f.get("slip_rate"), "trace": f["trace"],
            })
    # GEM 无候选时不再提前返回：若机制解已匹配，走下方融合分支退化为唯一覆盖
    if not cands and ov is None:
        return []
    scored = []
    for c in cands:
        like = math.exp(-(c["distance_km"] ** 2) / (2.0 * FAULT_PROB_SIGMA_KM ** 2))
        prior = 1.0
        sr = c.get("slip_rate")
        if sr is not None and sr > 0:
            prior = min(3.0, 1.0 + math.log10(1.0 + sr))
        # 板块边界先验：M>=7 时俯冲逆冲（Subduction_Thrust）候选显著加权——
        # 特大地震在俯冲带主要是巨型逆冲（Megathrust）破裂，而非附近小规模陆上断裂
        if mag is not None and float(mag) >= SUBDUCTION_PRIOR_MAG and \
                "subduction" in str(c.get("slip_type", "")).lower():
            prior *= SUBDUCTION_PRIOR_BOOST
        scored.append((like * prior, c))
    scored.sort(key=lambda x: -x[0])
    top = scored[:FAULT_CANDIDATE_MAX]
    total = sum(s for s, _ in top)
    out = []
    for s, c in top:
        p = s / total if total > 0 else 0.0
        if p < FAULT_MIN_PROB:
            continue
        c = dict(c)
        c["prob"] = p
        out.append(c)
    tot = sum(c["prob"] for c in out)
    if tot > 0:
        for c in out:
            c["prob"] /= tot
    if ov is not None:
        mech_cand = {
            "fault_id": ov.get("id") or "usgs_mech",
            "name": ov.get("name") or "USGS机制解",
            "strike": ov["strike"],
            "dip": ov.get("dip"),
            "rake": ov.get("rake"),
            "slip_type": "mechanism",
            "distance_km": 0.0,
            "prob": 1.0,
            "is_override": True,
        }
        p_mech = min(max(MECH_FUSION_P, 0.0), 1.0)
        if p_mech >= 1.0 or not out:
            return [mech_cand]
        scale = (1.0 - p_mech) / sum(c["prob"] for c in out)
        merged = [mech_cand] + [dict(c, prob=c["prob"] * scale) for c in out]
        merged = merged[:FAULT_CANDIDATE_MAX]
        m_tot = sum(c["prob"] for c in merged)
        if m_tot > 0:
            for c in merged:
                c["prob"] /= m_tot
        return merged
    return out


def _weighted_strike(cands):
    """候选概率加权走向（轴向数据圆周平均，折半到 [0,180) 消除 ±180° 歧义：
    走向 249° 与 69° 是同一线段，不应互相抵消）。"""
    sx = sum(c["prob"] * math.sin(math.radians(2.0 * (c["strike"] % 180.0))) for c in cands)
    sy = sum(c["prob"] * math.cos(math.radians(2.0 * (c["strike"] % 180.0))) for c in cands)
    return (math.degrees(math.atan2(sx, sy)) / 2.0) % 180.0 if cands else None


def _source_weight(mag):
    """点源→线源连续权重（smoothstep，端点一阶导为 0，无折角）。
    M<=WEIGHT_M_MIN: 0（纯点源）；M>=WEIGHT_M_MAX: 1（完全线源）。"""
    if mag <= WEIGHT_M_MIN:
        return 0.0
    if mag >= WEIGHT_M_MAX:
        return 1.0
    t = (mag - WEIGHT_M_MIN) / (WEIGHT_M_MAX - WEIGHT_M_MIN)
    return 3.0 * t * t - 2.0 * t * t * t


def normalize_magnitude(mag, source=""):
    """按数据源归一化震级口径，返回 (数值, 类型标签)。
    规则（经验近似，可按需要调整）：
      - USGS: Mw 直用
      - JMA/P2P: 速报 Mj；Mj > EEW_JMA_LARGE_MAG 时上修 EEW_JMA_LARGE_OFFSET（近似 Mw）
      - CENC/wolfx: 速报震级，默认不换算
    """
    s = (source or "").lower()
    m = float(mag)
    if "usgs" in s:
        return m, "mw"
    if "p2p" in s or "jma" in s:
        if m > JMA_LARGE_MAG:
            return min(m + JMA_LARGE_OFFSET, 9.5), "mj->mw(近似+%.1f)" % JMA_LARGE_OFFSET
        return m, "mj"
    return m, "速报(未换算)"


def _seg_endpoints(eq_lat, eq_lng, half_len_km, strike):
    """破裂线段两端点（走向方位角°北偏东，围绕震中对称）。"""
    az = math.radians(strike)
    dlat = half_len_km * math.cos(az) / 111.32
    dlng = half_len_km * math.sin(az) / (111.32 * math.cos(math.radians(eq_lat)))
    return (eq_lat + dlat, eq_lng + dlng), (eq_lat - dlat, eq_lng - dlng)


def _bearing_deg(lat1, lng1, lat2, lng2):
    """正向方位角（度，北偏东），从 (lat1,lng1) 到 (lat2,lng2)。"""
    dlng = math.radians(lng2 - lng1)
    lat1r, lat2r = math.radians(lat1), math.radians(lat2)
    y = math.sin(dlng) * math.cos(lat2r)
    x = math.cos(lat1r) * math.sin(lat2r) - math.sin(lat1r) * math.cos(lat2r) * math.cos(dlng)
    return math.degrees(math.atan2(y, x)) % 360.0


def directionality_factor(bearing_deg, strike_deg, mag):
    """方向性振幅调制因子 F_dir = 1 + β(M)·cos²(θ)。
    θ = 站点方位角 - 断层走向；β(M): M<6.5→0, M7→0.06, M7.5→0.12, M8→0.18。
    返回 (F_dir, sigma_dir) 其中 σ_dir = β·|cos(θ)| 计入 σ_source。"""
    if not DIRECTIONALITY_ENABLED or strike_deg is None:
        return 1.0, 0.0
    m = float(mag)
    if m < 6.5:
        return 1.0, 0.0
    if m >= 8.5:
        beta = 0.18
    elif m >= 8.0:
        beta = 0.12 + 0.06 * (m - 8.0) / 0.5
    elif m >= 7.5:
        beta = 0.06 + 0.06 * (m - 7.5) / 0.5
    else:
        beta = 0.06 * (m - 6.5) / 1.0
    theta = math.radians((bearing_deg - strike_deg) % 360.0)
    cos2 = math.cos(theta) ** 2
    f_dir = 1.0 + beta * cos2
    sigma_dir = beta * abs(math.cos(theta))
    return f_dir, sigma_dir


def dist_to_segment_km(lat, lng, eq_lat, eq_lng, length_km, strike):
    """点到破裂线段的最短距离（km）。局部等距投影（≤300km 线段精度足够）。"""
    a, b = _seg_endpoints(eq_lat, eq_lng, length_km / 2.0, strike)
    lat0, lng0 = eq_lat, eq_lng
    kx = 111.32 * math.cos(math.radians(lat0))
    ax, ay = (a[1] - lng0) * kx, (a[0] - lat0) * 111.32
    bx, by = (b[1] - lng0) * kx, (b[0] - lat0) * 111.32
    px, py = (lng - lng0) * kx, (lat - lat0) * 111.32
    dx, dy = bx - ax, by - ay
    if dx == 0.0 and dy == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(px - cx, py - cy)


def _dist_to_segment_vec(lats, lngs, eq_lat, eq_lng, length_km, strike):
    """向量化点到线段距离（numpy），供网格批处理。零长线段退化为点距。"""
    a, b = _seg_endpoints(eq_lat, eq_lng, length_km / 2.0, strike)
    lat0, lng0 = eq_lat, eq_lng
    kx = 111.32 * math.cos(math.radians(lat0))
    ax, ay = (a[1] - lng0) * kx, (a[0] - lat0) * 111.32
    bx, by = (b[1] - lng0) * kx, (b[0] - lat0) * 111.32
    px = (lngs - lng0) * kx
    py = (lats - lat0) * 111.32
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 0.0:
        return np.hypot(px - ax, py - ay)
    t = np.clip(((px - ax) * dx + (py - ay) * dy) / denom, 0.0, 1.0)
    cx = ax + t * dx
    cy = ay + t * dy
    return np.hypot(px - cx, py - cy)


def _radial_rup_km(lat, lng, eq_lat, eq_lng, dist, envelope, strike0=None):
    """无断层命中时的兜底 R_rup：
    - 有方位先验 strike0：在 strike0±AZIMUTH_SIGMA_DEG 内采样 AZIMUTH_SAMPLES 个方位，
      取点到各候选破裂线段的最短距离（方位不确定度椭圆，降低纯径向的过度保守）；
    - 无方位先验：退化为最保守的纯径向 max(0, R - envelope/2)。"""
    if strike0 is None:
        return max(0.0, dist - envelope / 2.0)
    n = max(3, AZIMUTH_SAMPLES)
    half = (n - 1) / 2.0
    best = float("inf")
    for i in range(n):
        az = (strike0 + AZIMUTH_SIGMA_DEG * (i - half) / half) % 360.0
        best = min(best, dist_to_segment_km(lat, lng, eq_lat, eq_lng, envelope, az))
    return best


def _radial_rup_vec(lats, lngs, eq_lat, eq_lng, dist, envelope, strike0=None):
    """向量化版径向兜底（网格批处理）。"""
    if strike0 is None:
        return np.maximum(0.0, dist - envelope / 2.0)
    n = max(3, AZIMUTH_SAMPLES)
    half = (n - 1) / 2.0
    best = np.full(dist.shape, np.inf)
    for i in range(n):
        az = (strike0 + AZIMUTH_SIGMA_DEG * (i - half) / half) % 360.0
        best = np.minimum(best, _dist_to_segment_vec(lats, lngs, eq_lat, eq_lng, envelope, az))
    return best


def _polyline_dist_vec(lats, lngs, pts, eq_lat, eq_lng):
    """网格点到折线的最小距离（numpy 向量化，按线段展开；逐段中点纬度投影）。"""
    lat0, lng0 = eq_lat, eq_lng
    py = (lats - lat0) * 111.32
    lng_off = lngs - lng0
    best = np.full(lats.shape, np.inf)
    for i in range(len(pts) - 1):
        (la1, ln1), (la2, ln2) = pts[i], pts[i + 1]
        kx = 111.32 * math.cos(math.radians(0.5 * (la1 + la2)))
        ax, ay = (ln1 - lng0) * kx, (la1 - lat0) * 111.32
        bx, by = (ln2 - lng0) * kx, (la2 - lat0) * 111.32
        px = lng_off * kx
        dx, dy = bx - ax, by - ay
        denom = dx * dx + dy * dy
        if denom <= 0:
            d = np.hypot(px - ax, py - ay)
        else:
            t = np.clip(((px - ax) * dx + (py - ay) * dy) / denom, 0.0, 1.0)
            d = np.hypot(px - (ax + t * dx), py - (ay + t * dy))
        best = np.minimum(best, d)
    return best


def _clip_trace_to_envelope(pts, eq_lat, eq_lng, envelope_km):
    """将断层迹线裁剪为以「震中最近点」为中心、总长约 envelope_km 的破裂段。
    避免 GEM 长迹线未参与破裂的远端把 R_rup 拉到 0（小震贴长断层会严重高估烈度）。"""
    if not pts or len(pts) < 2 or envelope_km <= 0:
        return pts
    # 折线累计弧长（km，逐段中点纬度投影）
    seg_len = []
    cum = [0.0]
    for i in range(len(pts) - 1):
        (la1, ln1), (la2, ln2) = pts[i], pts[i + 1]
        kx = 111.32 * math.cos(math.radians(0.5 * (la1 + la2)))
        dx = (ln2 - ln1) * kx
        dy = (la2 - la1) * 111.32
        seg_len.append(math.hypot(dx, dy))
        cum.append(cum[-1] + seg_len[-1])
    total = cum[-1]
    if total <= 0:
        return pts[:2]
    # 找震中在折线上投影的最近点弧长位置 s0
    lat0, lng0 = eq_lat, eq_lng
    best_s, best_d = 0.0, float("inf")
    for i in range(len(pts) - 1):
        (la1, ln1), (la2, ln2) = pts[i], pts[i + 1]
        kx = 111.32 * math.cos(math.radians(0.5 * (la1 + la2)))
        ax, ay = (ln1 - lng0) * kx, (la1 - lat0) * 111.32
        bx, by = (ln2 - lng0) * kx, (la2 - lat0) * 111.32
        px, py = 0.0, 0.0  # 震中为原点
        dx, dy = bx - ax, by - ay
        denom = dx * dx + dy * dy
        if denom <= 0:
            t, d = 0.0, math.hypot(px - ax, py - ay)
        else:
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denom))
            d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
        if d < best_d:
            best_d = d
            best_s = cum[i] + t * seg_len[i]
    half = envelope_km / 2.0
    s_lo, s_hi = max(0.0, best_s - half), min(total, best_s + half)
    if s_hi - s_lo < 1.0:
        return [pts[0], pts[-1]] if total < 1.0 else pts[:2]

    def _pt_at(s):
        # 二分找 s 所在段并插值
        lo, hi = 0, len(cum) - 1
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if cum[mid] <= s:
                lo = mid
            else:
                hi = mid
        i = lo
        seg = seg_len[i] if i < len(seg_len) else 0.0
        t = 0.0 if seg <= 0 else (s - cum[i]) / seg
        t = max(0.0, min(1.0, t))
        (la1, ln1), (la2, ln2) = pts[i], pts[i + 1]
        return (la1 + t * (la2 - la1), ln1 + t * (ln2 - ln1))

    out = [_pt_at(s_lo)]
    for i in range(len(cum)):
        if s_lo < cum[i] < s_hi:
            out.append(pts[i])
    out.append(_pt_at(s_hi))
    # 去重相邻近重复点
    dedup = [out[0]]
    for p in out[1:]:
        if abs(p[0] - dedup[-1][0]) > 1e-9 or abs(p[1] - dedup[-1][1]) > 1e-9:
            dedup.append(p)
    return dedup if len(dedup) >= 2 else pts[:2]


def _fault_rup_km(lat, lng, eq_lat, eq_lng, cands, envelope):
    """概率加权 R_rup（soft-min，单点）：
    每个候选取「截断后迹线距」（无迹线时用包络线段距），
    再按候选概率做 p-范数软化取小——接近物理意义的“最近破裂距离”。"""
    p = max(1.0, FAULT_RUP_POWER)
    total = 0.0
    for c in cands:
        r_env = dist_to_segment_km(lat, lng, eq_lat, eq_lng, envelope, c["strike"])
        tr = c.get("trace")
        if tr:
            tr_clip = _clip_trace_to_envelope(tr, eq_lat, eq_lng, envelope)
            r_trace, _st = _pt_to_polyline_km(lat, lng, tr_clip, eq_lat, eq_lng)
            r_i = min(r_env, r_trace)
        else:
            r_i = r_env
        if r_i <= 0.0:
            return 0.0
        total += c["prob"] * (r_i ** (-p))
    return total ** (-1.0 / p) if total > 0 else 0.0


def _fault_rup_vec(lats, lngs, eq_lat, eq_lng, cands, envelope):
    """概率加权 R_rup（soft-min，网格向量化）。"""
    p = max(1.0, FAULT_RUP_POWER)
    total = np.zeros(lats.shape)
    for c in cands:
        r_env = _dist_to_segment_vec(lats, lngs, eq_lat, eq_lng, envelope, c["strike"])
        tr = c.get("trace")
        if tr:
            tr_clip = _clip_trace_to_envelope(tr, eq_lat, eq_lng, envelope)
            r_trace = _polyline_dist_vec(lats, lngs, tr_clip, eq_lat, eq_lng)
            r_i = np.minimum(r_env, r_trace)
        else:
            r_i = r_env
        r_i = np.maximum(r_i, 1e-9)
        total = total + c["prob"] * (r_i ** (-p))
    return total ** (-1.0 / p)


def deep_regional_blend(region, depth):
    """区域 GMPE 的深度混合权重 s：0=完全区域拟合（浅源），1=完全 GB（深源）。
    过渡带 DEEP_CORR_MIN~MAX（60~100km）smoothstep；非区域事件恒 1（纯 GB）。"""
    if regional_gmpe(region, "PGA") is None:
        return 1.0
    d = float(depth)
    if d <= DEEP_CORR_MIN:
        return 0.0
    if d >= DEEP_CORR_MAX:
        return 1.0
    t = (d - DEEP_CORR_MIN) / (DEEP_CORR_MAX - DEEP_CORR_MIN)
    return 3.0 * t * t - 2.0 * t * t * t


def attenuation_pga_pgv(zone, mag, epicentral_km, axis="long", region=None, depth=None):
    """GB18306-2015 表4/表5：返回 (PGA cm/s^2, PGV cm/s)。
    R 为震中距（km），M 为面波震级。
    区域适配：region=JP/TR 且存在拟合系数时按拟合曲线计算；depth 提供时在深源
    过渡带（60~100km）与 GB 输出按 smoothstep 平滑混合（拟合库均为浅源样本，
    深源向 GB 退避），避免深度门控处跳变。"""
    r = max(1.0, float(epicentral_km))
    rc_p = regional_gmpe(region, "PGA", axis=axis) if region else None
    rc_v = regional_gmpe(region, "PGV", axis=axis) if region else None
    s_deep = deep_regional_blend(region, depth) if (region and depth is not None) else (0.0 if region else 1.0)
    if s_deep >= 1.0:
        rc_p = rc_v = None
    pga_c = _COEF[zone]["PGA"][axis]
    pgv_c = _COEF[zone]["PGV"][axis]
    if mag <= 6.5:
        a_p, b_p = pga_c[_LOW], pga_c[_LOW_B]
        a_v, b_v = pgv_c[_LOW], pgv_c[_LOW_B]
    else:
        a_p, b_p = pga_c[_HI], pga_c[_HI_B]
        a_v, b_v = pgv_c[_HI], pgv_c[_HI_B]
    rp = r + pga_c[_D] * math.exp(pga_c[_E] * mag)
    rv = r + pgv_c[_D] * math.exp(pgv_c[_E] * mag)
    lg_pga = a_p + b_p * mag + pga_c[_C] * math.log10(rp)
    lg_pgv = a_v + b_v * mag + pgv_c[_C] * math.log10(rv)
    if rc_p is not None:
        rp2 = r + rc_p["D"] * math.exp(rc_p["E"] * mag)
        lg_reg = rc_p["a"] + rc_p["b"] * mag + rc_p["c"] * math.log10(rp2)
        lg_pga = (1.0 - s_deep) * lg_reg + s_deep * lg_pga
    if rc_v is not None:
        rv2 = r + rc_v["D"] * math.exp(rc_v["E"] * mag)
        lg_reg = rc_v["a"] + rc_v["b"] * mag + rc_v["c"] * math.log10(rv2)
        lg_pgv = (1.0 - s_deep) * lg_reg + s_deep * lg_pgv
    return 10 ** lg_pga, 10 ** lg_pgv


# ==================== Vs30 场地效应（分级回退） ====================
_vs30_cache = {}   # path -> (meta, array)
_borehole_cache = {}


def _load_uint16_grid(bin_path, meta_path, cache):
    """加载预处理 Vs30 网格（uint16 LE, 0=无数据）。纯标准库，不依赖 numpy。"""
    if bin_path in cache:
        return cache[bin_path]
    if not (os.path.exists(bin_path) and os.path.exists(meta_path)):
        return (None, None)  # 不缓存失败结果，文件出现后下次调用可自动加载
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        import array
        with open(bin_path, "rb") as f:
            arr = array.array("H")  # uint16 little-endian
            arr.frombytes(f.read())
        n = meta.get("nrows", 0) * meta.get("ncols", 0)
        if len(arr) != n:
            raise ValueError("vs30 网格尺寸与元数据不符")
        cache[bin_path] = (meta, arr)
    except Exception as e:
        print("[intensity_engine] Vs30 加载失败，回退默认值 %s: %s" % (DEFAULT_VS30, e))
        return (None, None)
    return cache[bin_path]


def _load_vs30():
    """全球模型（USGS 地形代理）网格。"""
    return _load_uint16_grid(VS30_BIN, VS30_META, _vs30_cache)


def _load_borehole():
    """实测钻孔约束网格（2024 版，优先层）。"""
    return _load_uint16_grid(VS30_BOREHOLE_BIN, VS30_BOREHOLE_META, _borehole_cache)


# 地貌分类回退（全球网格缺失时按地貌区给典型值，标注 geomorphology_proxy）
_GEOMORPH_PROXY = [
    # (名称, lat_min, lat_max, lng_min, lng_max, 典型Vs30 m/s)
    ("四川盆地", 28.0, 33.5, 103.0, 107.0, 260.0),
    ("华北平原", 34.0, 41.0, 113.0, 121.0, 300.0),
    ("关中平原", 34.0, 35.5, 107.5, 110.5, 320.0),
    ("云贵高原", 21.0, 27.5, 100.0, 106.0, 480.0),
    ("黄土高原", 35.0, 40.0, 104.0, 113.0, 500.0),
    ("青藏高原", 26.0, 36.0, 78.0, 102.0, 650.0),
]


def _geomorph_vs30(lat, lng):
    for name, la1, la2, lo1, lo2, v in _GEOMORPH_PROXY:
        if la1 <= lat <= la2 and lo1 <= lng <= lo2:
            return float(v), name
    return None, None


def _grid_value(meta, arr, lat, lng):
    if meta is None or arr is None:
        return None
    col = int(round((lng - meta["min_lng"]) / meta["res"]))
    row = int(round((lat - meta["min_lat"]) / meta["res"]))
    if not (0 <= row < meta["nrows"] and 0 <= col < meta["ncols"]):
        return None
    v = arr[row * meta["ncols"] + col]
    return float(v) if v > 0 else None


def vs30_at_detailed(lat, lng):
    """分级回退取 Vs30，返回 (vs30, source)：
    local_borehole -> global_model -> geomorphology_proxy -> default_fallback"""
    for loader, source in ((_load_borehole, "local_borehole"), (_load_vs30, "global_model")):
        meta, arr = loader()
        v = _grid_value(meta, arr, lat, lng)
        if v is not None:
            return v, source
    v, _name = _geomorph_vs30(lat, lng)
    if v is not None:
        return v, "geomorphology_proxy"
    return DEFAULT_VS30, "default_fallback"


def vs30_at(lat, lng):
    """兼容旧接口：仅返回 Vs30 数值（分级回退）。"""
    v, _src = vs30_at_detailed(lat, lng)
    return v


def site_factor(vs30):
    """Vs30 -> PGA 场地放大系数（NEHRP/Borcherdt 类，弱震动线性段，log 线性插值）。
    参考点: 1500->0.80, 760->1.00, 360->1.20, 180->1.60, 100->2.50"""
    pts = [(1500, 0.80), (760, 1.00), (360, 1.20), (180, 1.60), (100, 2.50)]
    vs30 = max(80.0, min(2000.0, float(vs30)))
    for i in range(len(pts) - 1):
        v_hi, f_hi = pts[i]
        v_lo, f_lo = pts[i + 1]
        if v_lo <= vs30 <= v_hi:
            t = (math.log(v_hi) - math.log(vs30)) / (math.log(v_hi) - math.log(v_lo))
            return f_hi + t * (f_lo - f_hi)
    return 0.8 if vs30 >= 1500 else 2.5


def site_factor_pgv(vs30):
    """Vs30 -> PGV 独立场地放大系数（与 PGA 分离；软土 PGV 放大更强，方向性见
    next-step0802 建议表，数值待实测标定；EEW_PGV_SITE_AMP=0 时退回与 PGA 相同）。
    参考点: 1500->0.85, 760->1.00, 360->1.30, 180->1.80, 100->2.80"""
    if not PGV_SITE_AMP:
        return site_factor(vs30)
    pts = [(1500, 0.85), (760, 1.00), (360, 1.30), (180, 1.80), (100, 2.80)]
    vs = max(80.0, min(2000.0, float(vs30)))
    for i in range(len(pts) - 1):
        v_hi, f_hi = pts[i]
        v_lo, f_lo = pts[i + 1]
        if v_lo <= vs <= v_hi:
            t = (math.log(v_hi) - math.log(vs)) / (math.log(v_hi) - math.log(v_lo))
            return f_hi + t * (f_lo - f_hi)
    return 0.85 if vs >= 1500 else 2.8


def _site_factor_vec(vs30s):
    """向量化场地放大系数（与 site_factor 相同的 log 线性插值）"""
    vs = np.clip(np.asarray(vs30s, dtype=np.float64), 80.0, 2000.0)
    return np.interp(np.log(vs), np.log([100.0, 180.0, 360.0, 760.0, 1500.0]),
                     [2.5, 1.6, 1.2, 1.0, 0.8])


def _site_factor_pgv_vec(vs30s):
    """向量化 PGV 场地放大系数（与 site_factor_pgv 相同的 log 线性插值）"""
    if not PGV_SITE_AMP:
        return _site_factor_vec(vs30s)
    vs = np.clip(np.asarray(vs30s, dtype=np.float64), 80.0, 2000.0)
    return np.interp(np.log(vs), np.log([100.0, 180.0, 360.0, 760.0, 1500.0]),
                     [2.8, 1.8, 1.3, 1.0, 0.85])


# ==================== 场地非线性折减（A2） ====================
def site_nonlinear_gamma(vs30):
    """γ(Vs30)：越软折减越强，分段线性插值。"""
    v = min(max(float(vs30), SITE_NL_GAMMA_VS[0]), SITE_NL_GAMMA_VS[-1])
    xs = SITE_NL_GAMMA_VS
    for i in range(len(xs) - 1):
        if v <= xs[i + 1]:
            t = (v - xs[i]) / (xs[i + 1] - xs[i])
            return SITE_NL_GAMMA[i] + t * (SITE_NL_GAMMA[i + 1] - SITE_NL_GAMMA[i])
    return SITE_NL_GAMMA[-1]


def site_nonlinear_factor(rock_cm_s2, vs30, pgv=False):
    """强震动场地非线性折减 F_nl = ((A_rock+C)/C)^(-γ(Vs30))。
    A→0 时 F→1（弱震动线性极限）；软土+强震动时 F<1（土体非线性饱和）。
    PGV 使用独立参考幅值 SITE_NL_C_PGV（量纲 cm/s，典型值小于 PGA 一个量级）
    且 γ 取 PGA 的 SITE_NL_GAMMA_PGV_RATIO 倍。SITE_NL_MODE=off 时恒 1。"""
    if SITE_NL_MODE == "off":
        return 1.0
    a = max(float(rock_cm_s2), 0.0)
    g = site_nonlinear_gamma(vs30)
    c = SITE_NL_C_PGV if pgv else SITE_NL_C
    if pgv:
        g *= SITE_NL_GAMMA_PGV_RATIO
    if a <= 0.0 or g <= 0.0:
        return 1.0
    return ((a + c) / c) ** (-g)


def _site_nonlinear_factor_vec(rock_arr, vs30s, pgv=False):
    if SITE_NL_MODE == "off":
        return np.ones(np.asarray(rock_arr).shape, dtype=np.float64)
    a = np.maximum(np.asarray(rock_arr, dtype=np.float64), 0.0)
    vs = np.clip(np.asarray(vs30s, dtype=np.float64), SITE_NL_GAMMA_VS[0], SITE_NL_GAMMA_VS[-1])
    g = np.interp(vs, SITE_NL_GAMMA_VS, SITE_NL_GAMMA)
    c = SITE_NL_C_PGV if pgv else SITE_NL_C
    if pgv:
        g = g * SITE_NL_GAMMA_PGV_RATIO
    return ((a + c) / c) ** (-g)


# ==================== GB/T 17742-2020 仪器烈度 ====================
def perception_fade(i_syn, fade_min=None, fade_max=None):
    """产品层感知淡出：I_syn 在 [a,b] 内 smoothstep 淡出到 0。
    a=fade_min 或 FADE_I_MIN；b=fade_max 或 NO_FEEL_INTENSITY。学术路径不调用。"""
    a = FADE_I_MIN if fade_min is None else float(fade_min)
    b = NO_FEEL_INTENSITY if fade_max is None else float(fade_max)
    if a > b:
        a, b = b, a
    if i_syn <= a:
        return 0.0
    if i_syn >= b:
        return float(i_syn)
    t = (i_syn - a) / (b - a)
    w = t * t * (3.0 - 2.0 * t)
    return w * float(i_syn)


def _perception_fade_vec(i_syn, fade_min=None, fade_max=None):
    """perception_fade 的 numpy 向量化版本。"""
    a = FADE_I_MIN if fade_min is None else float(fade_min)
    b = NO_FEEL_INTENSITY if fade_max is None else float(fade_max)
    if a > b:
        a, b = b, a
    i_syn = np.asarray(i_syn, dtype=np.float64)
    out = np.where(i_syn >= b, i_syn, 0.0)
    mid = (i_syn > a) & (i_syn < b)
    if np.any(mid):
        t = (i_syn[mid] - a) / (b - a)
        w = t * t * (3.0 - 2.0 * t)
        out = out.copy()
        out[mid] = w * i_syn[mid]
    return out


def gb17742_intensity(pga_cms2, pgv_cms):
    """PGA[cm/s^2]、PGV[cm/s] -> 仪器烈度 (0~12)"""
    pga = max(pga_cms2 / 100.0, 1e-9)  # m/s^2
    pgv = max(pgv_cms / 100.0, 1e-9)   # m/s
    ia = 3.17 * math.log10(pga) + 6.59
    iv = 3.00 * math.log10(pgv) + 9.77
    # I_A、I_V 是同一烈度的两个估计：等权平均为最小方差组合，且因权重不随距离变化，
    # 保持 I(R) 单调。|Δ|>1 时标准写「核查后取大」，自动取大会在阈值处跳 0.5 度、
    # 并随距离偏向 max 破坏单调；IA/IV 仍原样返回供 intensity_control 诊断。
    intensity = (ia + iv) / 2.0
    return max(0.0, min(12.0, intensity)), ia, iv


def exceed_prob(intensity, sigma, threshold):
    """P(I >= threshold) = 1 - Φ((threshold - I)/σ)，正态近似。"""
    if sigma is None or sigma <= 0:
        return 1.0 if intensity >= threshold else 0.0
    z = (float(threshold) - float(intensity)) / float(sigma)
    return 0.5 * (1.0 - math.erf(z / math.sqrt(2.0)))


def _quick_intensity(mag, r_km, zone, amp, axis="long", depth=0.0, amp_pgv=None):
    """不确定性偏导数用的轻量烈度重算（跳过边界混合/ML残差/截断，仅线性化用途）。"""
    amp_pgv = amp if amp_pgv is None else amp_pgv
    pga_r, pgv_r = attenuation_pga_pgv(zone, float(mag), float(r_km), axis=axis)
    if ABSORPTION_D:
        rhyp = math.sqrt(r_km * r_km + depth * depth)
        absorb = 10.0 ** (-ABSORPTION_D * rhyp)
        pga_r *= absorb
        pgv_r *= absorb
    pga = pga_r * amp
    pgv = pgv_r * amp_pgv
    if float(mag) >= SATURATION_MAG:
        pga = (PGA_MAX_CM_S2 * math.tanh(pga / PGA_MAX_CM_S2)
               if PGA_SAT_MODE == "tanh" else min(pga, PGA_MAX_CM_S2))
    intensity, _, _ = gb17742_intensity(pga, pgv)
    return intensity


def sigma_mag_used(report_no=None, is_final=False):
    """按报次/最终报返回震级 σ：无报次信息时用速报默认 MAG_SIGMA。"""
    if is_final:
        return SIGMA_M_FINAL
    if report_no is None:
        return MAG_SIGMA
    if report_no <= 1:
        return SIGMA_M_EARLY
    if report_no <= 3:
        return SIGMA_M_MID
    return SIGMA_M_LATE


def sigma_r_km(r_km, depth=0.0, report_no=None):
    """按场景返回震源距 σ_R（km）：深源/远场/早期报附加，钳位 [5, 40]。"""
    sr = R_SIGMA_KM
    if float(depth) >= 120.0:
        sr += R_SIGMA_DEEP_ADD
    if r_km > FAR_FIELD_KM:
        sr += R_SIGMA_FAR_ADD
    if report_no is not None and report_no <= 1:
        sr += R_SIGMA_EARLY_ADD
    return max(5.0, min(40.0, sr))


# ==================== σ 实测标定（tools/calibrate_sigma.py 产物查表） ====================
_SIGMA_CALIB = None
_SIGMA_CALIB_PATH = os.environ.get("EEW_SIGMA_CALIB",
                                   os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                "data", "sigma_calibration.json"))


def _load_sigma_calib():
    global _SIGMA_CALIB
    if _SIGMA_CALIB is not None:
        return _SIGMA_CALIB
    try:
        with open(_SIGMA_CALIB_PATH, "r", encoding="utf-8") as f:
            _SIGMA_CALIB = json.load(f)
    except Exception:
        _SIGMA_CALIB = {"buckets": []}
    return _SIGMA_CALIB


def sigma_att_calibrated(zone, r_km, vs30=None, min_n=8):
    """查实测标定表：按 (分区, 距离段, Vs30 段) 取样本最多的合格桶。
    返回 (sigma_I, n)；无命中返回 (None, 0)。"""
    best = None
    for b in _load_sigma_calib().get("buckets", []):
        if b.get("zone") != zone:
            continue
        if not (float(b["r_lo"]) <= float(r_km) < float(b["r_hi"])):
            continue
        if vs30 is not None and not (float(b["vs_lo"]) <= float(vs30) < float(b["vs_hi"])):
            continue
        if int(b.get("n", 0)) < min_n:
            continue
        if best is None or int(b.get("n", 0)) > int(best.get("n", 0)):
            best = b
    if best is None:
        return None, 0
    return float(best["sigma_I"]), int(best["n"])


def _sigma_total(mag, r_km, zone, vs30_source, source_model, deep_event, far_field,
                 amp, axis="long", depth=0.0, sigma_att=None, report_no=None,
                 is_final=False, amp_pgv=None, sigma_source_cand=0.0, vs30=None):
    """多源不确定度 σ 合成（一阶误差传播）：
    σ_I² = σ_att² + (∂I/∂M·σM)² + (∂I/∂R·σR)² + σ_site² + σ_source² + σ_extra²
    返回 (σ_total, components_dict)。
    SIGMA_ATT_MODE="calib" 时优先使用实测标定桶（sigma_att_calibrated），
    未命中再回退 zone/lgprop/max 链。"""
    sigma_att_zone = sigma_att if sigma_att is not None else ZONE_SIGMA.get(zone, 0.6)
    sigma_att_lg = max(3.17 * SIGMA_LG_PGA, 3.00 * SIGMA_LG_PGV)
    if SIGMA_ATT_MODE == "lgprop":
        sigma_att = sigma_att_lg
    elif SIGMA_ATT_MODE == "max":
        sigma_att = max(sigma_att_zone, sigma_att_lg)
    else:
        sigma_att = sigma_att_zone
    if SIGMA_ATT_MODE == "calib":
        c_sig, _c_n = sigma_att_calibrated(zone, r_km, vs30)
        if c_sig is not None:
            sigma_att = c_sig
    m = float(mag)
    d_m = 0.05
    amp_pgv = amp if amp_pgv is None else amp_pgv
    i_hi = _quick_intensity(m + d_m, r_km, zone, amp, axis, depth, amp_pgv=amp_pgv)
    i_lo = _quick_intensity(m - d_m, r_km, zone, amp, axis, depth, amp_pgv=amp_pgv)
    d_idm = (i_hi - i_lo) / (2.0 * d_m)
    d_r = 5.0
    i_rp = _quick_intensity(m, r_km + d_r, zone, amp, axis, depth, amp_pgv=amp_pgv)
    i_rm = _quick_intensity(m, max(0.0, r_km - d_r), zone, amp, axis, depth, amp_pgv=amp_pgv)
    d_idr = (i_rp - i_rm) / (2.0 * d_r)
    sig_m = sigma_mag_used(report_no, is_final)
    sig_r = sigma_r_km(r_km, depth, report_no)
    sig_model = SIGMA_SOURCE_MAP.get(source_model, 0.25)
    sig_source = math.sqrt(sig_model * sig_model + float(sigma_source_cand) ** 2)
    comps = {
        "att": round(sigma_att, 3),
        "mag": round(abs(d_idm) * sig_m, 3),
        "dist": round(abs(d_idr) * sig_r, 3),
        "site": round(SIGMA_SITE_MAP.get(vs30_source, 0.30), 3),
        "source": round(sig_source, 3),
        "extra": round((SIGMA_EXTRA_DEEP if deep_event else 0.0) +
                       (SIGMA_EXTRA_FAR if far_field else 0.0), 3),
    }
    total = math.sqrt(sum(v * v for v in comps.values()))
    return min(total, SIGMA_MAX), comps


def engine_health():
    """引擎数据依赖健康检查（面板/降级监控用）。"""
    h = {}
    try:
        b_meta, _b_arr = _load_borehole()
        h["vs30_borehole"] = bool(b_meta)
    except Exception:
        h["vs30_borehole"] = False
    try:
        g_meta, _g_arr = _load_vs30()
        h["vs30_global"] = bool(g_meta)
    except Exception:
        h["vs30_global"] = False
    try:
        h["faults"] = len(_load_gem_faults())
    except Exception:
        h["faults"] = 0
    h["ml_model"] = os.path.exists(ML_MODEL)
    return h


# ==================== ML 残差钩子（二期） ====================
_ml_session = None


def _ml_residual(mag, rhyp_km, vs30, depth_km):
    """对 lg(PGA) 的残差修正；无模型时返回 0（纯物理预测）。
    模型约定: onnx 输入 [M, Rhyp, Vs30, Depth]，输出标量残差。
    会话创建/推理失败时降级为 0 并缓存失败状态，避免每次请求重复抛异常。"""
    global _ml_session
    if not os.path.exists(ML_MODEL):
        return 0.0
    if _ml_session is False:   # 此前已失败过，直接降级
        return 0.0
    try:
        import numpy as np
        import onnxruntime as ort
        if _ml_session is None:
            _ml_session = ort.InferenceSession(ML_MODEL, providers=["CPUExecutionProvider"])
        x = np.array([[mag, rhyp_km, vs30 if vs30 else DEFAULT_VS30, depth_km]], dtype=np.float32)
        out = _ml_session.run(None, {_ml_session.get_inputs()[0].name: x})[0]
        return float(np.asarray(out).ravel()[0])
    except Exception as e:
        print("[intensity_engine] ML 残差模型不可用，已降级为纯物理预测: %s" % e)
        _ml_session = False
        return 0.0


# ==================== 分区边界缓冲混合 ====================
_ZONE_CODES = {ZONE_EAST: 0, ZONE_MODERATE: 1, ZONE_XINJIANG: 2, ZONE_QINGZANG: 3}
_CODE_ZONES = {v: k for k, v in _ZONE_CODES.items()}
_zone_blend_cache = None


def _build_zone_blend():
    """构建 0.1° 分区 + 边界距离 + 邻区网格（lazy，一次性）。
    返回 (zone_code, dist_km, neighbor_code, lats, lngs) 或 None（无 numpy）。"""
    global _zone_blend_cache
    if _zone_blend_cache is not None:
        return _zone_blend_cache
    if not _HAS_NUMPY:
        return None
    res = 0.1
    lat1, lat2, lng1, lng2 = 18.0, 54.0, 73.0, 135.0
    lats = np.arange(lat1, lat2, res) + res / 2.0
    lngs = np.arange(lng1, lng2, res) + res / 2.0
    LATS, LNGS = np.meshgrid(lats, lngs, indexing="ij")
    codes = np.full(LATS.shape, _ZONE_CODES[ZONE_MODERATE], dtype=np.int8)
    for name, polys in _zone_polys_list():
        mask = np.zeros(LATS.shape, dtype=bool)
        for poly in polys:
            mask |= _pip_vectorized(LATS.ravel(), LNGS.ravel(), poly).reshape(LATS.shape)
        codes[mask] = _ZONE_CODES[name]
    cell_km = res * 111.0
    K = int(math.ceil(ZONE_BUFFER_KM / cell_km)) + 1
    dist = np.full(LATS.shape, np.inf, dtype=np.float32)
    neigh = np.zeros(LATS.shape, dtype=np.int8)
    for dy in range(-K, K + 1):
        for dx in range(-K, K + 1):
            d = math.hypot(dy * cell_km, dx * cell_km)
            if d > ZONE_BUFFER_KM + cell_km * 1.5:
                continue
            sc = np.roll(np.roll(codes, -dy, axis=0), -dx, axis=1)
            diff = sc != codes
            better = diff & (d < dist)
            dist[better] = d
            neigh[better] = sc[better]
    _zone_blend_cache = (codes, dist, neigh, lats, lngs)
    return _zone_blend_cache


def _zone_blend_params(lat, lng):
    """返回 (zone_name, self_weight, neighbor_name)；无混合时 self_weight=1.0。"""
    g = _build_zone_blend()
    if g is None:
        return zone_for(lat, lng), 1.0, None
    codes, dist, neigh, lats, lngs = g
    dlat = lats[1] - lats[0]
    row = int(round((lat - lats[0]) / dlat))
    col = int(round((lng - lngs[0]) / dlat))
    if not (0 <= row < codes.shape[0] and 0 <= col < codes.shape[1]):
        return zone_for(lat, lng), 1.0, None
    z = codes[row, col]
    d = float(dist[row, col])
    n = int(neigh[row, col])
    if d < ZONE_BUFFER_KM and n != z:
        t = max(0.0, min(1.0, d / ZONE_BUFFER_KM))
        w = 0.5 + 0.5 * (3.0 * t * t - 2.0 * t * t * t)
        return _CODE_ZONES[int(z)], w, _CODE_ZONES[n]
    return _CODE_ZONES[int(z)], 1.0, None


def _smoothstep01(x):
    """clamp 到 [0,1] 的 smoothstep"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    return 3.0 * x * x - 2.0 * x * x * x


def jitter_accept(prev_mag, new_mag, reports, is_final=False):
    """震级更新抖动控制：
    - 早期报（<=3 报）、最终报、上修 >= MAG_JUMP_TOLERANCE、下调 <= -MAG_DOWNGRADE_TOLERANCE 一律采用；
    - 否则抑制（返回 False，保持旧震级），避免烈度来回跳变。
    返回 (是否采用, 原因)。"""
    dm = float(new_mag) - float(prev_mag)
    if is_final:
        return True, "final"
    if reports <= 3:
        return True, "early"
    if dm >= MAG_JUMP_TOLERANCE:
        return True, "upgrade"
    if dm <= -MAG_DOWNGRADE_TOLERANCE:
        return True, "downgrade"
    return False, "jitter"


def event_region(lat, lng):
    """事件构造区粗分类（用于 PGV 分段残差修正的区域键）。
    优先判定日本/土耳其/尼泊尔，再判定中国大陆，其余为 other。
    仅作统计修正用途，非正式构造分区。"""
    la, ln = float(lat), float(lng)
    if 30.0 <= la <= 46.5 and 129.0 <= ln <= 146.5:
        return "JP"
    if 35.5 <= la <= 42.5 and 26.0 <= ln <= 45.0:
        return "TR"
    if 26.0 <= la <= 31.0 and 78.0 <= ln <= 90.0:
        return "NP"
    if 18.0 <= la <= 54.0 and 73.0 <= ln <= 135.0:
        return "CN"
    return "other"


_pgv_model = None
_event_pgv_bias = {}       # event_key -> δ_event（lgPGV 事件级残差修正，影子模式）
_EVENT_PGV_LOCK = threading.Lock()


def _load_pgv_model():
    """加载 data/pgv_residual_model.json（fit_pgv_model.py 产物）；失败返回 None。"""
    global _pgv_model
    if _pgv_model is not None:
        return _pgv_model
    if not os.path.exists(PGV_MODEL_PATH):
        return None
    try:
        with open(PGV_MODEL_PATH, "r", encoding="utf-8") as f:
            _pgv_model = json.load(f)
    except Exception:
        _pgv_model = None
    return _pgv_model


# ==================== 区域 GMPE 适配层（A1，数据驱动） ====================
_gmpe_regional = None

def _load_gmpe_regional():
    """加载区域拟合系数；未开启或文件缺失返回 {"regions": {}}。"""
    global _gmpe_regional
    if not GMPE_REGIONAL_ENABLED:
        return {"regions": {}}
    if _gmpe_regional is not None:
        return _gmpe_regional
    try:
        with open(GMPE_REGIONAL_PATH, "r", encoding="utf-8") as f:
            _gmpe_regional = json.load(f)
        if not isinstance(_gmpe_regional, dict) or "regions" not in _gmpe_regional:
            _gmpe_regional = {"regions": {}}
    except Exception:
        _gmpe_regional = {"regions": {}}
    return _gmpe_regional


def regional_gmpe(region, im_type="PGA", axis="long"):
    """区域拟合系数查询：返回 {a,b,c,D,E} 或 None。
    CN/other/未拟合区域/样本不足（n<GMPE_REGIONAL_MIN_N）一律 None（回退 GB 分区）。"""
    if region in (None, "CN", "other"):
        return None
    if axis != "long":
        axis = "long"   # 拟合产物仅长轴口径；短轴场景回退 GB（实际链路均用长轴）
    im = ((_load_gmpe_regional().get("regions") or {}).get(region) or {}).get(im_type) or {}
    coef = im.get(axis)
    if not coef or int(im.get("n", 0)) < GMPE_REGIONAL_MIN_N:
        return None
    return coef


def regional_sigma(region, im_type="PGA"):
    """区域拟合残差 σ（lg 单位）；未拟合返回 None。"""
    if region in (None, "CN", "other"):
        return None
    im = ((_load_gmpe_regional().get("regions") or {}).get(region) or {}).get(im_type) or {}
    s = im.get("sigma")
    return float(s) if s else None


def regional_region_for(region, depth=None):
    """区域拟合的区域过滤（CN/other → None）。深度混合见 deep_regional_blend。"""
    if region in (None, "CN", "other"):
        return None
    return region


def register_event_pgv_bias(event_key, delta_lg_pgv):
    """注册事件级 PGV 残差修正 δ_event（影子模式）：
    真实事件早期台站 PGV 实测到达后，用 mean(obs−pred) 标定并注册，
    之后同一事件其余目标点的预测自动叠加该修正。
    delta=0 或 event_key 为空时清除对应注册项。"""
    if not event_key:
        return
    d = float(delta_lg_pgv) if delta_lg_pgv is not None else 0.0
    with _EVENT_PGV_LOCK:
        if abs(d) < 1e-9:
            _event_pgv_bias.pop(event_key, None)
        else:
            _event_pgv_bias[event_key] = d


def clear_event_pgv_bias(event_key=None):
    """清除事件级 PGV 修正（event_key=None 时全部清除，测试/会话切换用）。"""
    with _EVENT_PGV_LOCK:
        if event_key:
            _event_pgv_bias.pop(event_key, None)
        else:
            _event_pgv_bias.clear()


def event_pgv_bias(event_key):
    """返回已注册的事件级 PGV 修正 δ_event（无注册返回 0）。"""
    if not event_key:
        return 0.0
    with _EVENT_PGV_LOCK:
        return float(_event_pgv_bias.get(event_key, 0.0))


def pgv_correction(region, r_eff_km, depth=0.0, vs30=500.0):
    """PGV 对数域残差修正 δ（单点）：δ>0 表示预测偏低需上调 PGV。
    模式：model=OLS 残差模型（data/pgv_residual_model.json，JP/TR；其余区域回退查表）；
    table=区域×距离分段查表（含 CN）。近场段（<gate）线源几何假象段可为负（下调）；
    深源事件（h>=60km）不适用。"""
    if not PGV_CORR or float(depth) >= 60.0:
        return 0.0
    mode = PGV_CORR_MODE
    r = float(r_eff_km)
    if mode == "model":
        m = _load_pgv_model()
        if not m or region not in ("JP", "TR"):
            mode = "table"
        else:
            gate = float(m.get("gate_km", 100.0))
            if r < gate:
                return 0.0
            c = m["coef"]
            d = float(c.get("intercept", 0.0))
            d += float(c.get("JP", 0.0)) if region == "JP" else float(c.get("TR", 0.0))
            d += float(c.get("L(log10 R/100)", 0.0)) * max(0.0, math.log10(max(r, 10.0) / gate))
            d += float(c.get("S(log10 Vs30/500)", 0.0)) * math.log10(max(float(vs30), 80.0) / 500.0)
            return d * PGV_CORR_SCALE * float(m.get("scale_default", 1.0))
    if mode == "off":
        return 0.0
    table = PGV_CORR_TABLE.get(region)
    if not table:
        return 0.0
    return _pgv_corr_table_interp(table, r) * PGV_CORR_SCALE


def _pgv_corr_table_interp(table, r):
    """分段 δ 的线性插值（节点取各段边界），避免硬台阶造成距离非连续。"""
    if r <= table[0][0]:
        return float(table[0][2])
    for i in range(len(table) - 1):
        r_lo, _hi0, d0 = table[i]
        r_hi, _hi1, d1 = table[i + 1]
        if r <= r_hi:
            if r_hi <= r_lo:
                return float(d1)
            t = (r - r_lo) / (r_hi - r_lo)
            return float(d0) + t * (float(d1) - float(d0))
    return float(table[-1][2])


def pgv_correction_vec(region, r_eff_arr, depth=0.0, vs30s=None):
    """网格向量化 PGV 残差修正（与 pgv_correction 相同口径、相同参数顺序：
    (region, R, depth, vs30)。此前参数顺序不一致且表模式分段边界少算一段，
    导致 r>400km 时与单点版结果不同。"""
    import numpy as np
    out = np.zeros(np.asarray(r_eff_arr).shape, dtype=np.float64)
    if not PGV_CORR or float(depth) >= 60.0:
        return out
    if vs30s is None:
        vs30s = 500.0
    mode = PGV_CORR_MODE
    if mode == "model":
        m = _load_pgv_model()
        if m and region in ("JP", "TR"):
            gate = float(m.get("gate_km", 100.0))
            c = m["coef"]
            r = np.maximum(np.asarray(r_eff_arr, dtype=np.float64), 10.0)
            l = np.maximum(0.0, np.log10(r / gate))
            s = np.log10(np.maximum(np.asarray(vs30s, dtype=np.float64), 80.0) / 500.0)
            d = float(c.get("intercept", 0.0))
            d += float(c.get("JP", 0.0)) if region == "JP" else float(c.get("TR", 0.0))
            out = d + float(c.get("L(log10 R/100)", 0.0)) * l \
                + float(c.get("S(log10 Vs30/500)", 0.0)) * s
            out = np.where(np.asarray(r_eff_arr) < gate, 0.0, out)
            out = out * PGV_CORR_SCALE * float(m.get("scale_default", 1.0))
            return out
        mode = "table"
    if mode == "off":
        return out
    table = PGV_CORR_TABLE.get(region)
    if table:
        # 与单点 _pgv_corr_table_interp 同口径：分段线性插值（避免硬台阶导致网格/单点不一致）
        nodes = np.array([r_lo for r_lo, _r_hi, _d in table], dtype=np.float64)
        vals = np.array([d for _r_lo, _r_hi, d in table], dtype=np.float64)
        out = np.interp(np.asarray(r_eff_arr, dtype=np.float64), nodes, vals) * PGV_CORR_SCALE
    return out


# ==================== 主入口 ====================
def estimate_intensity(mag, eq_lat, eq_lng, depth, target_lat, target_lng,
                       zone=None, vs30=None, axis="long", mag_ms=None, event_time=None,
                       report_no=None, is_final=False, region=None, event_key=None,
                       academic=None):
    """单点烈度评估。

    参数:
        mag        : 震级（面波震级；EEW 通常为近震/矩震级，近似使用）
        eq_lat/lng : 震中坐标
        depth      : 震源深度 km（用于残差特征与深度标记；R 用震中距）
        target_*   : 评估点坐标
        zone       : 手动指定分区（None=按多边形判定；或 "东部强震区" 等）
        vs30       : 手动指定 Vs30（None=查网格，网格缺失用默认值）
        axis       : "long"/"short"，默认长轴（俞言祥建议：震中距近似用长轴）
        mag_ms     : 可选面波震级（缺省用 mag）
        event_time : 事件发生时间（epoch 秒），用于匹配 USGS 机制解（50km/10min/0.5级）
        report_no  : 可选报次（σ_M/σ_R 动态化；None=速报默认 0.2/15km）
        is_final   : 是否最终报（σ_M 取最终报小值 0.10）

    震源模型（连续权重 + 破裂包络）：
      - M <= 6.0：纯点源，用震中距 R。
      - 6.0 < M < 7.5：smoothstep 权重 w(M) 混合 R_eff = w·R_rup + (1−w)·R。
      - M >= 7.5：完全线源，用 R_rup（点到破裂线段距离）。
      断层候选来自 GEM 全球活动断层（多候选概率加权，机制解命中时覆盖）；
      包络系数 κ(M) 下限 2.0、M>=8.5 到 2.5（smoothstep 过渡）；
      未命中断层时按区域断层走向做方位不确定度椭圆兜底，无先验则纯径向。
    深源修正（连续过渡）：60~100km 主修正区间，30~120km 为深源不确定度标记区间。
    """
    academic = ACADEMIC_INTENSITY if academic is None else bool(academic)
    dist = calculate_distance(eq_lat, eq_lng, target_lat, target_lng)
    rhyp = math.sqrt(dist ** 2 + depth ** 2)
    m = float(mag_ms if mag_ms is not None else mag)

    # 分区（含边界缓冲混合）与 Vs30（分级回退）
    if zone:
        zone_used = zone_for(eq_lat, eq_lng, override=zone)
        zone_blend, zone_neighbor = 1.0, None
    else:
        zone_used, zone_blend, zone_neighbor = _zone_blend_params(eq_lat, eq_lng)
    if vs30:
        vs30_used = float(vs30)
        vs30_source = "user_override"
    else:
        vs30_used, vs30_source = vs30_at_detailed(target_lat, target_lng)
    amp = site_factor(vs30_used)
    region_used = region or event_region(eq_lat, eq_lng)

    ml_res = _ml_residual(m, rhyp, vs30_used, float(depth))

    # ---- 震源模型：连续权重(点源→线源) + GEM 多候选概率加权 + 破裂包络 ----
    source_model = "point"
    r_pt = dist                          # 点源项用震中距（GB18306 输入口径）
    r_line = dist
    rupture = 0.0
    envelope = 0.0
    kappa = float(ENVELOPE_FACTOR)
    strike = None
    fault_name = None
    fault_candidates = []
    mechanism_used = None
    w = _source_weight(m)
    amp_pgv = site_factor_pgv(vs30_used) if PGV_SITE_AMP else amp
    cand_r_list = None      # 逐候选有效距离（含深源修正）
    cand_probs = None
    sigma_source_cand = 0.0
    source_conflict = False
    r_used = dist
    if w > 0.0:
        cands = candidates_for(eq_lat, eq_lng, time_epoch=event_time, mag=m)
        fault_candidates = cands
        top = cands[0] if cands else None
        slip_type = top.get("slip_type") if top else None
        rupture = rupture_length_km(m, slip_type=slip_type, lon=eq_lng)
        kappa = envelope_factor(m)
        envelope = rupture * kappa   # 包络 = κ(M) 倍破裂长度（覆盖单向/双向最坏情况）
        if cands:
            strike = _weighted_strike(cands)
            fault_name = top["name"]
            mechanism_used = bool(top.get("is_override"))
            source_model = "line"
            # 机制解与 GEM 走向冲突检测（仅机制解候选存在且融合了 GEM 候选时）
            source_conflict = False
            ov_c = [c for c in cands if c.get("is_override")]
            gem_c = [c for c in cands if not c.get("is_override")]
            if ov_c and gem_c:
                s_g = _weighted_strike(gem_c)
                if s_g is not None:
                    diff = abs((ov_c[0]["strike"] - s_g) % 180.0)
                    source_conflict = min(diff, 180.0 - diff) > MECH_CONFLICT_DEG
            cand_probs = [c["prob"] for c in cands]
            r_cands = []
            for c in cands:
                r_env = dist_to_segment_km(target_lat, target_lng, eq_lat, eq_lng,
                                           envelope, c["strike"])
                tr = c.get("trace")
                if tr:
                    tr_clip = _clip_trace_to_envelope(tr, eq_lat, eq_lng, envelope)
                    r_trace, _st = _pt_to_polyline_km(target_lat, target_lng, tr_clip,
                                                      eq_lat, eq_lng)
                    # 包络段与截断迹线是同一破裂的两种几何模型：取紧（偏保守），但两者均有界
                    r_cands.append(min(r_env, r_trace))
                else:
                    r_cands.append(r_env)
            cand_r_list = [w * ri + (1.0 - w) * r_pt for ri in r_cands]
        else:
            strike0 = _nearest_fault_strike(eq_lat, eq_lng)
            r_line = _radial_rup_km(target_lat, target_lng, eq_lat, eq_lng, dist, envelope, strike0)
            source_model = "line_azimuth" if strike0 is not None else "line_radial"
            r_used = w * r_line + (1.0 - w) * r_pt

    # 深源修正（连续过渡；逐候选修正，60~100km 主修正区间；30~120km 为不确定度标记）
    deep_event = depth >= DEEP_MARK_MIN
    _s = _smoothstep01((depth - DEEP_CORR_MIN) / (DEEP_CORR_MAX - DEEP_CORR_MIN)) \
        if depth > DEEP_CORR_MIN else 0.0
    if cand_r_list is not None:
        if _s > 0.0:
            cand_r_list = [r + _s * (math.sqrt(r * r + depth * depth) - r)
                           for r in cand_r_list]
        r_used = sum(p * r for p, r in zip(cand_probs, cand_r_list))
    elif _s > 0.0:
        rhyp_att = math.sqrt(r_used * r_used + depth * depth)
        r_used = r_used + _s * (rhyp_att - r_used)
    # 区域拟合与深度混合权重
    region_eff = regional_region_for(region_used)
    s_deep = deep_regional_blend(region_eff, depth) if region_eff else 1.0
    pgv_delta = pgv_correction(region_used, r_used, float(depth), vs30=vs30_used)
    # 区域 PGV 拟合与分段修正互斥：按深度混合权重缩放（浅源 s=0 拟合接管归零，深源 s=1 GB+分段修正）
    pgv_delta *= s_deep
    pgv_bias_event = event_pgv_bias(event_key)
    pgv_delta += pgv_bias_event

    if r_used > MAX_R_KM:
        sigma, sigma_components = _sigma_total(m, r_used, zone_used, vs30_source, source_model,
                                               deep_event, True, amp, axis=axis,
                                               depth=float(depth),
                                               sigma_att=ZONE_SIGMA.get(zone_used, 0.6),
                                               report_no=report_no, is_final=is_final,
                                               amp_pgv=amp_pgv, sigma_source_cand=sigma_source_cand,
                                               vs30=vs30_used)
        return _result(dist, rhyp, zone_used, vs30_used, amp, ml_res,
                       1.0 if academic else 0.0, 0.0, 0.0, 0.0, 0.0,
                       far_field=r_used > FAR_FIELD_KM, truncated=True,
                       r_used=r_used, source_model=source_model, rupture=rupture,
                       envelope=envelope, strike=strike, fault_name=fault_name, deep_event=deep_event,
                       w=w, vs30_source=vs30_source, zone_blend=zone_blend, zone_neighbor=zone_neighbor,
                       mag_val=m, kappa=kappa, fault_candidates=fault_candidates,
                       mechanism_used=mechanism_used, sigma_total=sigma,
                       sigma_components=sigma_components, amp_pgv=amp_pgv,
                       sigma_source_candidates=sigma_source_cand,
                       sigma_m=sigma_mag_used(report_no, is_final),
                       sigma_r=sigma_r_km(r_used, float(depth), report_no),
                       region=region_used, pgv_correction=pgv_delta,
                       source_conflict=source_conflict, pgv_bias_event=pgv_bias_event,
                       academic=academic, pga_academic=0.0, pgv_academic=0.0,
                       intensity_academic=1.0)

    # ---- 逐候选地震动概率加权：lgY_mix = Σ p_i·lgY_i（候选数=1 时退化为线源） ----
    if cand_r_list is not None:
        lg_pga_self = 0.0
        lg_pgv_self = 0.0
        lg_pga_max = -1e9
        lg_pgv_max = -1e9
        i_mix_exp = 0.0
        i_vals = []
        for p_i, r_i in zip(cand_probs, cand_r_list):
            pga_i, pgv_i = attenuation_pga_pgv(zone_used, m, r_i, axis=axis, region=region_eff,
                                               depth=depth)
            lgp = math.log10(max(pga_i, 1e-9))
            lgv = math.log10(max(pgv_i, 1e-9))
            lg_pga_self += p_i * lgp
            lg_pgv_self += p_i * lgv
            lg_pga_max = max(lg_pga_max, lgp)
            lg_pgv_max = max(lg_pgv_max, lgv)
            pga_i_s = pga_i * amp
            pgv_i_s = pgv_i * amp_pgv
            if m >= SATURATION_MAG:
                pga_i_s = (PGA_MAX_CM_S2 * math.tanh(pga_i_s / PGA_MAX_CM_S2)
                           if PGA_SAT_MODE == "tanh" else min(pga_i_s, PGA_MAX_CM_S2))
            i_i, _, _ = gb17742_intensity(pga_i_s, pgv_i_s)
            i_mix_exp += p_i * i_i
            i_vals.append((p_i, i_i))
        sigma_source_cand = math.sqrt(sum(p * (i - i_mix_exp) ** 2 for p, i in i_vals))
        # 保守混合：β·期望值 + (1−β)·最坏候选（对数域），避免概率摊平削弱近场最不利情况；
        # 学术模式下 β=1（纯概率期望），去掉产品层“宁过勿漏”的最坏候选抬升
        mix_beta = 1.0 if academic else SOURCE_MIX_CONSERVATIVE
        if mix_beta < 1.0:
            lg_pga_self = mix_beta * lg_pga_self + (1.0 - mix_beta) * lg_pga_max
            lg_pgv_self = mix_beta * lg_pgv_self + (1.0 - mix_beta) * lg_pgv_max
        pga_rock = 10.0 ** lg_pga_self
        pgv_rock = 10.0 ** lg_pgv_self
    else:
        pga_rock, pgv_rock = attenuation_pga_pgv(zone_used, m, r_used, axis=axis,
                                                 region=region_eff, depth=depth)
        lg_pga_self = math.log10(max(pga_rock, 1e-9))
        lg_pgv_self = math.log10(max(pgv_rock, 1e-9))
    # 分区边界缓冲混合（对数域混合；候选场景按邻区逐候选重算再混合）
    if zone_blend < 1.0 and zone_neighbor:
        if cand_r_list is not None:
            lg_pga_n = lg_pgv_n = 0.0
            for p_i, r_i in zip(cand_probs, cand_r_list):
                pga_n, pgv_n = attenuation_pga_pgv(zone_neighbor, m, r_i, axis=axis)
                lg_pga_n += p_i * math.log10(max(pga_n, 1e-9))
                lg_pgv_n += p_i * math.log10(max(pgv_n, 1e-9))
        else:
            pga_n, pgv_n = attenuation_pga_pgv(zone_neighbor, m, r_used, axis=axis)
            lg_pga_n = math.log10(max(pga_n, 1e-9))
            lg_pgv_n = math.log10(max(pgv_n, 1e-9))
        lg_pga_self = zone_blend * lg_pga_self + (1.0 - zone_blend) * lg_pga_n
        lg_pgv_self = zone_blend * lg_pgv_self + (1.0 - zone_blend) * lg_pgv_n
        pga_rock = 10.0 ** lg_pga_self
        pgv_rock = 10.0 ** lg_pgv_self
    # 高频介质吸收项 -D*Rhyp（默认关闭，D=0）
    if ABSORPTION_D:
        absorb = 10.0 ** (-ABSORPTION_D * rhyp)
        pga_rock *= absorb
        pgv_rock *= absorb
    # PGV 分段残差修正（区域×距离查表，对数域上调）
    if pgv_delta:
        pgv_rock *= 10.0 ** pgv_delta
    # 方向性振幅调制（A4）：cos²(θ) 椭圆等值线，走向前方抬升
    _f_dir = 1.0
    _sigma_dir = 0.0
    if strike is not None and source_model in ("line", "line_azimuth"):
        _bearing = _bearing_deg(eq_lat, eq_lng, target_lat, target_lng)
        _f_dir, _sigma_dir = directionality_factor(_bearing, strike, m)
        if _f_dir != 1.0:
            pga_rock *= _f_dir
            pgv_rock *= _f_dir
    # 场地放大：PGA/PGV 分别作用（PGV 独立放大系数，可配置关闭）
    pga = pga_rock * amp
    pgv = pgv_rock * amp_pgv
    # 场地非线性折减（A2）：输入为岩石参考值（衰减输出、未含场地项）。
    # shadow 模式只产出影子字段不改变主链路；apply 模式才作用于正式值。
    site_nl_f_pga = site_nonlinear_factor(pga_rock, vs30_used, pgv=False)
    site_nl_f_pgv = site_nonlinear_factor(pgv_rock, vs30_used, pgv=True)
    pga_nl_shadow = pga * site_nl_f_pga
    pgv_nl_shadow = pgv * site_nl_f_pgv
    if SITE_NL_MODE == "apply":
        pga, pgv = pga_nl_shadow, pgv_nl_shadow
    # 近场 PGA 物理饱和（M >= SATURATION_MAG 时 clamp 到 1.2g）
    if m >= SATURATION_MAG:
        pga = (PGA_MAX_CM_S2 * math.tanh(pga / PGA_MAX_CM_S2)
               if PGA_SAT_MODE == "tanh" else min(pga, PGA_MAX_CM_S2))

    # ML 残差修正 lg(PGA)（二期，默认 0）
    if ml_res != 0.0:
        pga = max(1e-6, pga * (10 ** ml_res))

    far_field = r_used > FAR_FIELD_KM
    # 诊断标记：双判据仅作 far-field 弱动诊断，不再强制 I=0（连续感知淡出见 perception_fade）
    truncated = far_field and pga < PGA_FLOOR_CM_S2 and pgv < PGV_FLOOR_CM_S
    pga_phys, pgv_phys = pga, pgv
    # 远场双判据仅作诊断标记，不再强制置零（连续感知淡出见 perception_fade）

    intensity, ia, iv = gb17742_intensity(pga, pgv)
    if not academic:
        intensity = perception_fade(intensity)
    # 学术烈度：保留物理外推值（不置零），无感按国标仪器烈度下限 1.0
    intensity_academic, ia_ac, iv_ac = gb17742_intensity(pga_phys, pgv_phys)
    intensity_academic = max(1.0, intensity_academic)
    if academic:
        intensity, ia, iv = intensity_academic, ia_ac, iv_ac
        pga, pgv = pga_phys, pgv_phys
    reg_active = regional_gmpe(region_eff, "PGA", axis=axis) is not None
    if reg_active:
        reg_sig = regional_sigma(region_eff)
        sigma_att_eff = reg_sig if reg_sig is not None else ZONE_SIGMA.get(zone_used, 0.6)
        sigma_att_eff = (1.0 - s_deep) * sigma_att_eff + s_deep * ZONE_SIGMA.get(zone_used, 0.6)
    else:
        sigma_att_eff = ZONE_SIGMA.get(zone_used, 0.6)
    sigma_source_cand = math.sqrt(sigma_source_cand ** 2 + _sigma_dir ** 2)
    sigma, sigma_components = _sigma_total(m, r_used, zone_used, vs30_source, source_model,
                                           deep_event, far_field, amp, axis=axis,
                                           depth=float(depth),
                                           sigma_att=sigma_att_eff,
                                           report_no=report_no, is_final=is_final,
                                           amp_pgv=amp_pgv, sigma_source_cand=sigma_source_cand,
                                           vs30=vs30_used)
    return _result(dist, rhyp, zone_used, vs30_used, amp, ml_res,
                   intensity, ia, iv, pga, pgv, far_field=far_field, truncated=truncated,
                   r_used=r_used, source_model=source_model, rupture=rupture,
                   envelope=envelope, strike=strike, fault_name=fault_name, deep_event=deep_event,
                   w=w, vs30_source=vs30_source, zone_blend=zone_blend, zone_neighbor=zone_neighbor,
                   mag_val=m, kappa=kappa, fault_candidates=fault_candidates,
                   mechanism_used=mechanism_used, sigma_total=sigma,
                   sigma_components=sigma_components, amp_pgv=amp_pgv,
                   sigma_source_candidates=sigma_source_cand,
                   sigma_m=sigma_mag_used(report_no, is_final),
                   sigma_r=sigma_r_km(r_used, float(depth), report_no),
                   region=region_used, pgv_correction=pgv_delta,
                   source_conflict=source_conflict, pgv_bias_event=pgv_bias_event,
                   academic=academic, pga_academic=pga_phys, pgv_academic=pgv_phys,
                   intensity_academic=intensity_academic,
                   site_nl_mode=SITE_NL_MODE, site_nl_pga=site_nl_f_pga,
                   site_nl_pgv=site_nl_f_pgv, pga_nl=pga_nl_shadow, pgv_nl=pgv_nl_shadow)


def _result(dist, rhyp, zone_used, vs30_used, amp, ml_res,
            intensity, ia, iv, pga, pgv, far_field=False, truncated=False,
            r_used=None, source_model="point", rupture=0.0, envelope=0.0,
            strike=None, fault_name=None, deep_event=False,
            w=0.0, vs30_source="default_fallback", zone_blend=1.0, zone_neighbor=None, mag_val=0.0,
            kappa=2.0, fault_candidates=None, mechanism_used=None,
            sigma_total=None, sigma_components=None, amp_pgv=None,
            sigma_source_candidates=0.0, sigma_m=None, sigma_r=None,
             region=None, pgv_correction=0.0, source_conflict=False, pgv_bias_event=0.0,
             academic=False, pga_academic=None, pgv_academic=None, intensity_academic=None,
             site_nl_mode=None, site_nl_pga=None, site_nl_pgv=None, pga_nl=None, pgv_nl=None):
    pga_academic = pga if pga_academic is None else pga_academic
    pgv_academic = pgv if pgv_academic is None else pgv_academic
    intensity_academic = intensity if intensity_academic is None else intensity_academic
    sigma = sigma_total if sigma_total is not None else ZONE_SIGMA.get(zone_used, 0.6)
    sigma_components = dict(sigma_components or {}) if sigma_components else {
        "att": round(ZONE_SIGMA.get(zone_used, 0.6), 3), "mag": 0.0, "dist": 0.0,
        "site": 0.0, "source": 0.0, "extra": 0.0,
    }
    no_feel = intensity < NO_FEEL_INTENSITY
    intensity = max(INTENSITY_FLOOR, min(12.0, intensity))
    r_final = r_used if r_used is not None else dist
    p_ge_6 = exceed_prob(intensity, sigma, 6.0)
    p_ge_7 = exceed_prob(intensity, sigma, 7.0)
    p_ge_3 = exceed_prob(intensity, sigma, 3.0)
    p_ge_4 = exceed_prob(intensity, sigma, 4.0)
    p_ge_5 = exceed_prob(intensity, sigma, 5.0)
    # 烈度合成控制诊断：PGA/PGV 谁主导（|d|>2 标记不一致）
    d_iv = ia - iv
    if abs(d_iv) > 2.0:
        intensity_control = "inconsistent"
    elif d_iv > 1.0:
        intensity_control = "PGA_control"
    elif d_iv < -1.0:
        intensity_control = "PGV_control"
    elif abs(d_iv) <= 0.5:
        intensity_control = "mixed"
    else:
        intensity_control = "weakly_mixed"
    degraded = []
    if vs30_source == "default_fallback":
        degraded.append("vs30_fallback")
    if source_model == "line_radial":
        degraded.append("source_radial")
    elif source_model == "line_azimuth":
        degraded.append("source_azimuth")
    degraded = degraded or None
    chain = ("M=%.1f zone=%s%s vs30=%.0f(%s) src=%s w=%.2f k=%.2f R=%.1f Reff=%.1f "
             "L=%.0f env=%.0f PGA=%.2f PGV=%.2f sig=%.2f deep=%d tr=%d P3=%.2f P5=%.2f "
             "ctrl=%s sM=%.2f sR=%.0f reg=%s pgvC=%+.2f conf=%d -> I=%.2f±%.2f%s%s") % (
        float(mag_val), zone_used, ("+" + zone_neighbor) if zone_neighbor else "",
        vs30_used, vs30_source, source_model, w, kappa, dist, r_final,
        rupture, envelope, pga, pgv, sigma, 1 if deep_event else 0,
        1 if truncated else 0, p_ge_3, p_ge_5, intensity_control,
        sigma_m if sigma_m is not None else MAG_SIGMA,
        sigma_r if sigma_r is not None else R_SIGMA_KM,
        region if region else "-",
        pgv_correction,
        1 if source_conflict else 0,
        intensity, sigma,
        (" fault=" + fault_name) if fault_name else "",
        (" deg=" + ",".join(degraded)) if degraded else "")
    return {
        "intensity": round(intensity, 2),
        "intensity_academic": round(intensity_academic, 2),
        "ia": round(ia, 2),
        "iv": round(iv, 2),
        "pga_cm_s2": round(pga, 4),
        "pgv_cm_s": round(pgv, 4),
        "pga_academic": round(pga_academic, 4),
        "pgv_academic": round(pgv_academic, 4),
        "academic": bool(academic),
        "site_nl_mode": site_nl_mode if site_nl_mode is not None else SITE_NL_MODE,
        "site_nl_pga": round(site_nl_pga, 4) if site_nl_pga is not None else None,
        "site_nl_pgv": round(site_nl_pgv, 4) if site_nl_pgv is not None else None,
        "pga_cm_s2_nl": round(pga_nl, 4) if pga_nl is not None else None,
        "pgv_cm_s_nl": round(pgv_nl, 4) if pgv_nl is not None else None,
        "zone": zone_used,
        "zone_blend": round(zone_blend, 3),
        "zone_neighbor": zone_neighbor,
        "vs30": round(vs30_used, 1),
        "vs30_source": vs30_source,
        "amp_factor": round(amp, 3),
        "amp_pga": round(amp, 3),
        "amp_pgv": round(amp_pgv, 3) if amp_pgv is not None else round(amp, 3),
        "dist_km": round(dist, 1),
        "rhyp_km": round(rhyp, 1),
        "r_used_km": round(r_final, 1),
        "source_model": source_model,
        "weight_line": round(w, 3),
        "rupture_km": round(rupture, 1),
        "envelope_km": round(envelope, 1),
        "envelope_factor": round(kappa, 3),
        "strike": strike,
        "fault_name": fault_name,
        "fault_candidates": [
            {"name": c.get("name"), "strike": round(c["strike"], 1),
             "distance_km": round(c["distance_km"], 1), "prob": round(c["prob"], 3),
             "slip_type": c.get("slip_type"), "is_override": bool(c.get("is_override"))}
            for c in (fault_candidates or [])
        ],
        "mechanism_used": bool(mechanism_used),
        "deep_event": deep_event,
        "sigma": sigma,
        "sigma_components": sigma_components,
        "sigma_m": sigma_m if sigma_m is not None else MAG_SIGMA,
        "sigma_r": sigma_r if sigma_r is not None else R_SIGMA_KM,
        "sigma_source_candidates": round(sigma_source_candidates, 3),
        "region": region,
        "pgv_correction": round(pgv_correction, 3),
        "pgv_bias_event": round(pgv_bias_event, 3),
        "source_conflict": bool(source_conflict),
        "intensity_control": intensity_control,
        "p_ge_3": round(p_ge_3, 3),
        "p_ge_4": round(p_ge_4, 3),
        "p_ge_5": round(p_ge_5, 3),
        "p_ge_6": round(p_ge_6, 3),
        "p_ge_7": round(p_ge_7, 3),
        "degraded": degraded,
        "intensity_range": [
            round(max(0.0, intensity - sigma), 2),
            round(min(12.0, intensity + sigma), 2),
        ],
        "no_feel": no_feel,
        "far_field": far_field,
        "truncated": truncated,
        "ml_residual": round(ml_res, 4),
        "chain": chain,
    }


def calculate_intensity(mag, distance, depth=0):
    """向后兼容包装：只给 (震级, 距离, 深度)，按中强地震区长轴 + 默认 Vs30 计算。
    新代码请优先使用 estimate_intensity()（带坐标才能正确分区/查 Vs30）。"""
    zone = ZONE_MODERATE
    pga_rock, pgv_rock = attenuation_pga_pgv(zone, float(mag), float(distance))
    amp = site_factor(DEFAULT_VS30)
    pga = pga_rock * amp
    pgv = pgv_rock * amp
    if float(mag) >= SATURATION_MAG:
        pga = min(pga, PGA_MAX_CM_S2)
    intensity, _, _ = gb17742_intensity(pga, pgv)
    return max(INTENSITY_FLOOR, min(12.0, perception_fade(intensity)))


def _prune_radius(mag, eq_lat, eq_lng, depth):
    """剪枝半径（km）：该半径处合成烈度衰减到 FADE_I_MIN（感知淡出起点）以下。
    与 perception_fade 对齐，保证网格剪枝边界与单点连续输出一致。
    用震中所在分区 + 默认 Vs30 保守估算（只用于界定计算范围，不影响结果）。"""
    zone = zone_for(eq_lat, eq_lng)
    m = float(mag)

    def _f(r):
        pga_rock, pgv_rock = attenuation_pga_pgv(zone, m, r)
        if ABSORPTION_D:
            rhyp = math.sqrt(r * r + depth * depth)
            pga_rock *= 10.0 ** (-ABSORPTION_D * rhyp)
            pgv_rock *= 10.0 ** (-ABSORPTION_D * rhyp)
        # 用软土放大估算剪枝半径（比默认基岩更保守），避免软土远场被误剪
        amp = site_factor(200.0)
        pga = pga_rock * amp
        pgv = pgv_rock * amp
        if m >= SATURATION_MAG:
            pga = min(pga, PGA_MAX_CM_S2)
        intensity, _, _ = gb17742_intensity(pga, pgv)
        return intensity

    lo, hi = 0.0, 3000.0
    if _f(hi) > PRUNE_INTENSITY:
        return hi
    for _ in range(28):
        mid = (lo + hi) / 2.0
        if _f(mid) > PRUNE_INTENSITY:
            lo = mid
        else:
            hi = mid
    return lo * 1.15


def prune_bounds(mag, eq_lat, eq_lng, depth, pad_deg=0.3, event_time=None):
    """动态剪枝边界 (lat1, lng1, lat2, lng2)：
      - M<=6：以震中为圆心的方形（圆形剪枝）。
      - M>6 且有断层候选：沿概率加权破裂包络线段两端膨胀的矩形框（避免汶川式 300km 极灾区被圆形误杀）。
      - M>6 无候选：方位椭圆/径向线源，仍用圆形但半径加半包络长。
    """
    rmax = _prune_radius(mag, eq_lat, eq_lng, depth)
    m = float(mag)
    reach = rmax + pad_deg * 111.32
    if _source_weight(m) > 0.0:
        cands = candidates_for(eq_lat, eq_lng, time_epoch=event_time, mag=m)
        top = cands[0] if cands else None
        slip_type = top.get("slip_type") if top else None
        rupture = rupture_length_km(m, slip_type=slip_type, lon=eq_lng)
        envelope = rupture * envelope_factor(m)
        strike = _weighted_strike(cands) if cands else None
        if strike is not None:
            a, b = _seg_endpoints(eq_lat, eq_lng, envelope / 2.0, strike)
            lats = [a[0], b[0]]
            lngs = [a[1], b[1]]
            dlat = reach / 111.32
            dlng = reach / (111.32 * math.cos(math.radians(eq_lat)))
            return (min(lats) - dlat, min(lngs) - dlng, max(lats) + dlat, max(lngs) + dlng)
        reach += envelope / 2.0
    d = reach / 111.32
    dl = reach / (111.32 * math.cos(math.radians(eq_lat)))
    return (eq_lat - d, eq_lng - dl, eq_lat + d, eq_lng + dl)


# ==================== 网格化批量计算 ====================
def grid_intensity(mag, eq_lat, eq_lng, depth, lat1, lng1, lat2, lng2,
                   res_km=5.0, zone=None, vs30_grid=None, event_time=None, event_key=None,
                   academic=None):
    """网格化批量烈度（NumPy 向量化；numpy 缺失时回退纯 Python 循环）。
    返回 (numpy 2D 数组 [rows][cols], dict 元信息)。
    中心点纬度跨度固定为 res_km 对应的度数，经度按纬度缩放，保证网格近似等距。
    """
    if not _HAS_NUMPY:
        return _grid_intensity_py(mag, eq_lat, eq_lng, depth, lat1, lng1, lat2, lng2,
                                  res_km, zone, event_time, event_key=event_key,
                                  academic=academic)
    academic = ACADEMIC_INTENSITY if academic is None else bool(academic)

    lat_step = res_km / 111.0
    lng_step = res_km / (111.0 * math.cos(math.radians((lat1 + lat2) / 2.0))) if abs(lat1 + lat2) < 180 else res_km / 111.0
    lat1, lat2 = min(lat1, lat2), max(lat1, lat2)
    lng1, lng2 = min(lng1, lng2), max(lng1, lng2)
    lats = np.arange(lat1, lat2 + 1e-9, lat_step)
    lngs = np.arange(lng1, lng2 + 1e-9, lng_step)
    LATS, LNGS = np.meshgrid(lats, lngs, indexing="ij")
    flat_lats = LATS.ravel()
    flat_lngs = LNGS.ravel()

    # 向量化 haversine
    phi1 = np.radians(eq_lat); phi2 = np.radians(flat_lats)
    dphi = phi2 - phi1
    dlng = np.radians(flat_lngs - eq_lng)
    a = np.sin(dphi / 2) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlng / 2) ** 2
    dist = 2 * np.arcsin(np.sqrt(a)) * 6371

    # ---- 震源模型（连续权重+包络）/ 动态剪枝：计算有效距离 r_used 与参与网格的掩码 ----
    m = float(mag)
    r_used = dist
    src_model = "point"
    region_used = event_region(eq_lat, eq_lng)
    w = _source_weight(m)
    cands = []
    top = None
    cand_r_list = []
    cand_probs = []
    _s_deep = _smoothstep01((depth - DEEP_CORR_MIN) / (DEEP_CORR_MAX - DEEP_CORR_MIN)) \
        if depth > DEEP_CORR_MIN else 0.0
    if w > 0.0:
        cands = candidates_for(eq_lat, eq_lng, time_epoch=event_time, mag=m)[
            :int(FAULT_CANDIDATE_MAX_GRID)]
        top = cands[0] if cands else None
        slip_type = top.get("slip_type") if top else None
        rupture = rupture_length_km(m, slip_type=slip_type, lon=eq_lng)
        envelope = rupture * envelope_factor(m)
        if cands:
            tot = sum(c["prob"] for c in cands)
            cand_probs = [c["prob"] / tot for c in cands]
            for c in cands:
                r_env = _dist_to_segment_vec(flat_lats, flat_lngs, eq_lat, eq_lng,
                                             envelope, c["strike"])
                tr = c.get("trace")
                if tr:
                    tr_clip = _clip_trace_to_envelope(tr, eq_lat, eq_lng, envelope)
                    r_trace = _polyline_dist_vec(flat_lats, flat_lngs, tr_clip, eq_lat, eq_lng)
                    r_i = np.minimum(r_env, r_trace)
                else:
                    r_i = r_env
                r_eff = w * r_i + (1.0 - w) * dist
                if _s_deep > 0.0:
                    r_eff = r_eff + _s_deep * (np.sqrt(r_eff ** 2 + depth ** 2) - r_eff)
                cand_r_list.append(r_eff)
            r_used = sum(p * r for p, r in zip(cand_probs, cand_r_list))
            src_model = "line"
        else:
            strike0 = _nearest_fault_strike(eq_lat, eq_lng)
            r_line = _radial_rup_vec(flat_lats, flat_lngs, eq_lat, eq_lng, dist, envelope, strike0)
            src_model = "line_azimuth" if strike0 is not None else "line_radial"
            r_used = w * r_line + (1.0 - w) * dist
            if _s_deep > 0.0:
                r_used = r_used + _s_deep * (np.sqrt(r_used ** 2 + depth ** 2) - r_used)
    elif _s_deep > 0.0:
        r_used = r_used + _s_deep * (np.sqrt(r_used ** 2 + depth ** 2) - r_used)
    rmax = _prune_radius(m, eq_lat, eq_lng, float(depth))
    active = r_used <= rmax

    # 分区（D1）：衰减系数按**震中**构造区选取，全网格统一；目标点只做 Vs30 场地放大。
    # 震中落在分区边界缓冲带时，对两套系数按震中到边界距离做对数域 smoothstep 混合。
    blend_w = np.ones(dist.shape, dtype=np.float32)
    blend_neigh = np.zeros(dist.shape, dtype=np.int8)
    if zone:
        if zone not in _COEF:
            raise ValueError("未知分区: %r（可选: %s）" % (zone, "/".join(_COEF)))
        zone_src = zone
    else:
        zone_src, eq_blend, eq_neigh = _zone_blend_params(eq_lat, eq_lng)
    zone_idx = np.full(dist.shape, zone_src, dtype="U16")
    if zone is None and eq_blend < 1.0 and eq_neigh:
        blend_w[:] = float(eq_blend)
        blend_neigh[:] = _ZONE_CODES[eq_neigh]

    # Vs30（可传自定义网格，否则查全局网格；无 numpy 数据时用默认值）
    if vs30_grid is not None:
        vs = np.full(dist.shape, DEFAULT_VS30, dtype=np.float32)
        vs[vs30_grid["mask"]] = vs30_grid["values"]
    else:
        vs = _vs30_batch_vectorized(flat_lats, flat_lngs)
    # PGV 残差修正（table 查表 / model OLS 模型，逐格点向量化）
    pgv_delta_arr = pgv_correction_vec(region_used, r_used, float(depth), vs30s=vs)
    # 区域 PGV 拟合与分段修正互斥：按深度混合权重缩放
    s_deep_grid = deep_regional_blend(regional_region_for(region_used), depth)
    if s_deep_grid > 0.0:
        pgv_delta_arr *= s_deep_grid
    if event_pgv_bias(event_key):
        pgv_delta_arr = pgv_delta_arr + event_pgv_bias(event_key)

    # 逐候选地震动混合（lgY_mix = Σ p_i·lgY_i）；无候选时走内部衰减路径
    rock = None
    if cand_r_list:
        lg_pga = np.zeros(dist.shape, dtype=np.float64)
        lg_pgv = np.zeros(dist.shape, dtype=np.float64)
        lg_pga_max = np.full(dist.shape, -1e9, dtype=np.float64)
        lg_pgv_max = np.full(dist.shape, -1e9, dtype=np.float64)
        pga_i = np.zeros(dist.shape, dtype=np.float64)
        pgv_i = np.zeros(dist.shape, dtype=np.float64)
        for p_i, r_eff in zip(cand_probs, cand_r_list):
            for zn in np.unique(zone_idx):
                mz = zone_idx == zn
                if not mz.any():
                    continue
                pga_i[mz], pgv_i[mz] = _atten_vec(zn, m, r_eff, mz, region=region_used,
                                                  depth=depth)
            lgp_i = np.log10(np.maximum(pga_i, 1e-9))
            lgv_i = np.log10(np.maximum(pgv_i, 1e-9))
            lg_pga += p_i * lgp_i
            lg_pgv += p_i * lgv_i
            lg_pga_max = np.maximum(lg_pga_max, lgp_i)
            lg_pgv_max = np.maximum(lg_pgv_max, lgv_i)
        mix_beta = 1.0 if academic else SOURCE_MIX_CONSERVATIVE
        if mix_beta < 1.0:
            lg_pga = mix_beta * lg_pga + (1.0 - mix_beta) * lg_pga_max
            lg_pgv = mix_beta * lg_pgv + (1.0 - mix_beta) * lg_pgv_max
        pga_rock = 10.0 ** lg_pga
        pgv_rock = 10.0 ** lg_pgv
        if (blend_w < 1.0).any():
            lg_pga_n = np.zeros(dist.shape, dtype=np.float64)
            lg_pgv_n = np.zeros(dist.shape, dtype=np.float64)
            pga_n = np.zeros(dist.shape, dtype=np.float64)
            pgv_n = np.zeros(dist.shape, dtype=np.float64)
            for p_i, r_eff in zip(cand_probs, cand_r_list):
                for zn in np.unique(blend_neigh[blend_w < 1.0]):
                    mz = (blend_neigh == zn) & (blend_w < 1.0)
                    if not mz.any():
                        continue
                    pga_n[mz], pgv_n[mz] = _atten_vec(_CODE_ZONES[int(zn)], m, r_eff, mz)
                lg_pga_n += p_i * np.log10(np.maximum(pga_n, 1e-9))
                lg_pgv_n += p_i * np.log10(np.maximum(pgv_n, 1e-9))
            pga_rock = 10.0 ** (blend_w * np.log10(np.maximum(pga_rock, 1e-9))
                                + (1.0 - blend_w) * lg_pga_n)
            pgv_rock = 10.0 ** (blend_w * np.log10(np.maximum(pgv_rock, 1e-9))
                                + (1.0 - blend_w) * lg_pgv_n)
        # 方向性振幅调制（A4）：cos²(θ) 椭圆等值线，走向前方抬升
        if (top is not None or strike0 is not None) and DIRECTIONALITY_ENABLED and not academic:
            _strike_eff = top["strike"] if top else strike0
            _bearings = np.degrees(np.arctan2(
                np.sin(np.radians(flat_lngs - eq_lng)) * np.cos(np.radians(flat_lats)),
                np.cos(np.radians(eq_lat)) * np.sin(np.radians(flat_lats))
                - np.sin(np.radians(eq_lat)) * np.cos(np.radians(flat_lats))
                * np.cos(np.radians(flat_lngs - eq_lng))
            )) % 360.0
            _theta = np.radians((_bearings - _strike_eff) % 360.0)
            _cos2 = np.cos(_theta) ** 2
            if m >= 8.5:
                _beta = 0.18
            elif m >= 8.0:
                _beta = 0.12 + 0.06 * (m - 8.0) / 0.5
            elif m >= 7.5:
                _beta = 0.06 + 0.06 * (m - 7.5) / 0.5
            elif m >= 6.5:
                _beta = 0.06 * (m - 6.5) / 1.0
            else:
                _beta = 0.0
            if _beta > 0:
                _f_dir = 1.0 + _beta * _cos2
                pga_rock *= _f_dir
                pgv_rock *= _f_dir
        rock = (pga_rock, pgv_rock)
    intensity = _vectorized_pipeline(m, r_used, vs, zone_idx, depth=float(depth),
                                     blend_w=blend_w, blend_neigh=blend_neigh, rock=rock,
                                     pgv_corr=pgv_delta_arr, academic=academic,
                                     region=regional_region_for(region_used))
    intensity[~active] = 0.0
    intensity = intensity.reshape(LATS.shape)
    return intensity, {
        "lats": lats.tolist(), "lngs": lngs.tolist(),
        "rows": int(LATS.shape[0]), "cols": int(LATS.shape[1]),
        "res_km": res_km,
        "source_model": src_model,
        "academic": academic,
        "site_nl": SITE_NL_MODE,
        "region": region_used,
        "prune_radius_km": round(rmax, 1),
        "envelope_factor": round(envelope_factor(m), 3),
        "fault_candidates": [
            {"name": c.get("name"), "strike": round(c["strike"], 1),
             "distance_km": round(c["distance_km"], 1), "prob": round(c["prob"], 3),
             "slip_type": c.get("slip_type"), "is_override": bool(c.get("is_override"))}
            for c in cands
        ],
        "fault_name": top["name"] if top else None,
        "mechanism_used": bool(top.get("is_override")) if top else False,
        "region": region_used,
        "pgv_correction": "applied" if pgv_delta_arr.any() else 0.0,
    }


def _zone_polys_list():
    """返回 [(分区名, [多边形, ...]), ...]，统一为多边形列表便于向量化判定"""
    return [(ZONE_XINJIANG, [ZONE_POLYGONS[ZONE_XINJIANG]]),
            (ZONE_QINGZANG, [ZONE_POLYGONS[ZONE_QINGZANG]]),
            (ZONE_EAST, ZONE_POLYGONS[ZONE_EAST])]


def _pip_vectorized(lats, lngs, poly):
    """numpy 向量化射线法"""
    inside = np.zeros(lats.shape, dtype=bool)
    n = len(poly)
    j = n - 1
    with np.errstate(divide="ignore", invalid="ignore"):
        for i in range(n):
            xi, yi = poly[i]
            xj, yj = poly[j]
            cond1 = (yi > lats) != (yj > lats)
            x_interp = (xj - xi) * (lats - yi) / (yj - yi) + xi
            inside ^= cond1 & (lngs < x_interp)
            j = i
    return inside


def _vs30_batch_vectorized(lats, lngs):
    out = np.full(lats.shape, DEFAULT_VS30, dtype=np.float32)
    # 分级回退：钻孔优先，其次全球模型（缺失保留默认值）
    for loader in (_load_borehole, _load_vs30):
        meta, arr = loader()
        if meta is None or arr is None:
            continue
        cols = np.rint((lngs - meta["min_lng"]) / meta["res"]).astype(np.int64)
        rows = np.rint((lats - meta["min_lat"]) / meta["res"]).astype(np.int64)
        ok = (rows >= 0) & (rows < meta["nrows"]) & (cols >= 0) & (cols < meta["ncols"])
        if not ok.any():
            continue
        vals = np.frombuffer(arr, dtype="<u2")[rows[ok] * meta["ncols"] + cols[ok]]
        out[ok] = np.where(vals > 0, vals, out[ok])
    return out


def _atten_vec(zone, mag, r_used_km, mask, region=None, depth=None):
    """向量化 GB18306 衰减，返回该掩码子集上的 (pga, pgv)。
    区域拟合存在时按拟合曲线计算；depth 在深源过渡带与 GB 输出平滑混合。"""
    r = np.maximum(r_used_km[mask], 1.0)
    rc_p = regional_gmpe(region, "PGA") if region else None
    rc_v = regional_gmpe(region, "PGV") if region else None
    s_deep = deep_regional_blend(region, depth) if (region and depth is not None) else 1.0
    if s_deep >= 1.0:
        rc_p = rc_v = None
    c_p = _COEF[zone]["PGA"]["long"]
    c_v = _COEF[zone]["PGV"]["long"]
    if mag <= 6.5:
        a_p, b_p = c_p[_LOW], c_p[_LOW_B]
        a_v, b_v = c_v[_LOW], c_v[_LOW_B]
    else:
        a_p, b_p = c_p[_HI], c_p[_HI_B]
        a_v, b_v = c_v[_HI], c_v[_HI_B]
    r_p = r + c_p[_D] * math.exp(c_p[_E] * mag)
    r_v = r + c_v[_D] * math.exp(c_v[_E] * mag)
    pga = 10.0 ** (a_p + b_p * mag + c_p[_C] * np.log10(r_p))
    pgv = 10.0 ** (a_v + b_v * mag + c_v[_C] * np.log10(r_v))
    if rc_p is not None:
        rp2 = r + rc_p["D"] * math.exp(rc_p["E"] * mag)
        p_reg = 10.0 ** (rc_p["a"] + rc_p["b"] * mag + rc_p["c"] * np.log10(rp2))
        pga = (1.0 - s_deep) * p_reg + s_deep * pga
    if rc_v is not None:
        rv2 = r + rc_v["D"] * math.exp(rc_v["E"] * mag)
        v_reg = 10.0 ** (rc_v["a"] + rc_v["b"] * mag + rc_v["c"] * np.log10(rv2))
        pgv = (1.0 - s_deep) * v_reg + s_deep * pgv
    return pga, pgv


def _vectorized_pipeline(mag, r_used_km, vs30s, zone_idx, depth=0.0,
                         blend_w=None, blend_neigh=None, rock=None, pgv_corr=None,
                         academic=False, region=None):
    """网格最终管线：rock=None 时按 r_used 内部衰减+边界混合（无候选/旧路径）；
    rock=(pga_rock, pgv_rock) 时由调用方传入逐候选混合后的 rock 地震动。
    场地非线性（SITE_NL_MODE）以岩石参考值（amp 作用前）为输入。"""
    amp = _site_factor_vec(vs30s)
    amp_v = _site_factor_pgv_vec(vs30s)
    pga = np.zeros(r_used_km.shape, dtype=np.float64)
    pgv = np.zeros(r_used_km.shape, dtype=np.float64)
    if rock is None:
        for zn in np.unique(zone_idx):
            m = zone_idx == zn
            if not m.any():
                continue
            pga[m], pgv[m] = _atten_vec(zn, mag, r_used_km, m, region=region, depth=depth)
        # 分区边界缓冲混合（对数域）
        if blend_w is not None and blend_neigh is not None and (blend_w < 1.0).any():
            for zn in np.unique(blend_neigh[blend_w < 1.0]):
                m = (blend_neigh == zn) & (blend_w < 1.0)
                if not m.any():
                    continue
                pga_n, pgv_n = _atten_vec(_CODE_ZONES[int(zn)], mag, r_used_km, m)
                wgt = blend_w[m]
                pga[m] = 10.0 ** (wgt * np.log10(pga[m]) + (1.0 - wgt) * np.log10(pga_n))
                pgv[m] = 10.0 ** (wgt * np.log10(pgv[m]) + (1.0 - wgt) * np.log10(pgv_n))
    else:
        pga, pgv = rock
    # 高频介质吸收项 -D*Rhyp（默认关）
    if ABSORPTION_D:
        rhyp = np.sqrt(r_used_km ** 2 + depth ** 2)
        absorb = 10.0 ** (-ABSORPTION_D * rhyp)
        pga *= absorb
        pgv *= absorb
    pga_rock_pre = pga.copy()
    pgv_rock_pre = pgv.copy()
    if pgv_corr is not None:
        pgv_rock_pre *= 10.0 ** pgv_corr
    pga = pga_rock_pre * amp
    pgv = pgv_rock_pre * amp_v
    # 场地非线性折减（A2）：与单点路径同序同输入（amp 后、饱和前；岩石参考含 pgv_corr）
    if SITE_NL_MODE == "apply":
        pga *= _site_nonlinear_factor_vec(pga_rock_pre, vs30s)
        pgv *= _site_nonlinear_factor_vec(pgv_rock_pre, vs30s, pgv=True)
    # 近场 PGA 物理饱和
    if mag >= SATURATION_MAG:
        if PGA_SAT_MODE == "tanh":
            pga = PGA_MAX_CM_S2 * np.tanh(pga / PGA_MAX_CM_S2)
        else:
            pga = np.minimum(pga, PGA_MAX_CM_S2)
    far = r_used_km > FAR_FIELD_KM
    trunc = far & (pga < PGA_FLOOR_CM_S2) & (pgv < PGV_FLOOR_CM_S)
    # truncated 仅诊断；产品输出由 perception_fade 连续淡出，不再硬置零
    pga_si = np.maximum(pga / 100.0, 1e-9)
    pgv_si = np.maximum(pgv / 100.0, 1e-9)
    ia = 3.17 * np.log10(pga_si) + 6.59
    iv = 3.00 * np.log10(pgv_si) + 9.77
    # 与 gb17742_intensity 同口径：等权平均，保持 I(R) 单调
    intensity = (ia + iv) / 2.0
    intensity = np.clip(intensity, 1.0 if academic else INTENSITY_FLOOR, 12.0)
    if not academic:
        intensity = _perception_fade_vec(intensity)
        intensity = np.clip(intensity, INTENSITY_FLOOR, 12.0)
    return intensity


def _grid_intensity_py(mag, eq_lat, eq_lng, depth, lat1, lng1, lat2, lng2, res_km, zone,
                       event_time=None, event_key=None, academic=None):
    """numpy 缺失时的纯 Python 网格回退（功能一致，性能较慢）"""
    academic = ACADEMIC_INTENSITY if academic is None else bool(academic)
    lat_step = res_km / 111.0
    lng_step = res_km / (111.0 * math.cos(math.radians((lat1 + lat2) / 2.0)))
    lat1, lat2 = min(lat1, lat2), max(lat1, lat2)
    lng1, lng2 = min(lng1, lng2), max(lng1, lng2)
    rows, cols = [], []
    lat = lat1
    while lat <= lat2 + 1e-9:
        row = []
        lng = lng1
        while lng <= lng2 + 1e-9:
            r = estimate_intensity(mag, eq_lat, eq_lng, depth, lat, lng, zone=zone,
                                   event_time=event_time, event_key=event_key,
                                   academic=academic)
            row.append(r["intensity"])
            lng += lng_step
        rows.append(row)
        cols.append(len(row))
        lat += lat_step
    return rows, {"rows": len(rows), "cols": cols[0] if cols else 0,
                  "res_km": res_km, "academic": academic}


if __name__ == "__main__":
    import sys
    # 快速自检：墨江 M4.9@374.6km 与 漾濞 M6.4@8.6km
    mojiang = estimate_intensity(4.9, 23.193, 101.443, 0, 26.57, 101.71)
    print("墨江M4.9->攀枝花:", json.dumps(mojiang, ensure_ascii=False))
    yangbi = estimate_intensity(6.4, 25.67, 99.87, 10, 25.67 + 8.6 / 111.0, 99.87)
    print("漾濞M6.4@8.6km:", json.dumps(yangbi, ensure_ascii=False))
