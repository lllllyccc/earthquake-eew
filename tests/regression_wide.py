#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
烈度引擎宽域回归测试

在更大参数范围内检验烈度计算方法：
  A. 分区真实事件 sanity（青藏区/新疆区/中强地震区历史极震区与远场点）
  B. 全分区 × 震级 × 深度 × 距离 扫描：物理界限 / 距离单调 / 震级单调 / 确定性
  C. 输入扰动连续性（学术模式全域 + 产品模式近场）
  D. 分区边界过渡平滑（40km 缓冲带内无跳变）与混合权重合法性
  E. PGV 修正标量版 vs 向量版逐元素一致（model/table 双模式，含分段边界值）
  F. 单点估算 vs 网格批算中心一致性
  G. numpy 向量化路径 vs 纯 Python 回退路径一致性
  H. 学术/产品模式关系（远场截断语义、近场最坏候选保守性、国标下限）
  I. σ 合成与超越概率性质
  J. 性能冒烟
  K. 倒计时物理口径不变量（距离/深度/震级单调性 + 经验值抽查）

与 tests/regression.py 互补：那边是"金标准区间"，这边是"物理与工程不变量"。
运行:  python tests/regression_wide.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie

try:
    import numpy as np
except ImportError:
    np = None

failed = 0


def check(name, ok, detail=""):
    global failed
    if not ok:
        failed += 1
    print("%-34s %s %s" % (name, "PASS" if ok else "FAIL", detail))


# ==================== A. 分区真实事件 sanity ====================
# 与 regression.py 相同约定：显式指定 Vs30 保证确定性。区间为宽域 sanity（防大错，
# 不做精校），参考中国地震局正式发布的地震烈度图。
REAL_CASES = [
    # (名称, mag, eq_lat, eq_lng, depth, t_lat, t_lng, vs30, 期望区间, 模型子串, 说明)
    ("玛多M7.3@极震区", 7.3, 34.87, 97.46, 17, 34.87, 97.46, 500,
     (8.5, 10.5), "line", "2021青海玛多, 官方烈度图最高X度"),
    ("玛多->玛多县城", 7.3, 34.87, 97.46, 17, 34.91, 98.21, 500,
     (6.5, 9.0), "line", "官方VII~VIII度区"),
    ("玛多->西宁", 7.3, 34.87, 97.46, 17, 36.62, 101.78, 500,
     (1.5, 4.5), "line", "330km远场有感III~IV度"),
    ("九寨沟M7.0@极震区", 7.0, 33.20, 103.82, 16, 33.20, 103.82, 500,
     (8.0, 10.5), "line", "2017九寨沟, 官方IX度"),
    ("九寨沟->县城", 7.0, 33.20, 103.82, 16, 33.26, 104.24, 500,
     (6.0, 9.5), "line", "官方VIII度区"),
    ("门源M6.9@极震区", 6.9, 37.77, 101.26, 10, 37.77, 101.26, 500,
     (8.0, 10.5), "line", "2022门源, 官方IX度"),
    ("门源->兰州", 6.9, 37.77, 101.26, 10, 36.06, 103.83, 500,
     (2.0, 5.0), "line", "~140km 兰州有感IV~V度"),
    ("精河M6.6@极震区", 6.6, 44.27, 82.89, 11, 44.27, 82.89, 500,
     (8.0, 10.5), "line", "2017新疆精河, 官方VIII度(偏保守)"),
    ("于田M7.3@极震区", 7.3, 36.14, 82.54, 12, 36.14, 82.54, 500,
     (8.0, 10.5), "line", "2014新疆于田, 官方VIII~IX度"),
    ("长宁M6.0@双河镇", 6.0, 28.39, 104.95, 16, 28.39, 104.95, 500,
     (7.5, 10.0), "point", "2019长宁, 官方VIII度; 浅源小震近场宁过勿漏"),
    ("长宁->宜宾城区", 6.0, 28.39, 104.95, 16, 28.77, 104.64, 500,
     (4.0, 6.5), "point", "宜宾V~VI度"),
]

# 各分区代表震中（用于 B/C/H 扫描；测试时校验分区归属防止多边形漂移）
ZONE_EPICENTERS = [
    ("东部强震区", 39.60, 118.20),   # 唐山
    ("中强地震区", 28.39, 104.95),   # 宜宾长宁
    ("新疆区", 43.50, 83.80),        # 北天山
    ("青藏区", 34.87, 97.46),        # 玛多
]


def run_real_cases():
    print("\n--- A. 分区真实事件 sanity ---")
    for name, mag, elat, elng, dep, tlat, tlng, vs, exp, model, note in REAL_CASES:
        r = ie.estimate_intensity(mag, elat, elng, dep, tlat, tlng, vs30=vs)
        ok = exp[0] <= r["intensity"] <= exp[1] and model in r["source_model"]
        check(name, ok, "I=%.2f [%s~%s] model=%s | %s" % (
            r["intensity"], exp[0], exp[1], r["source_model"], note))


def run_zone_lock():
    print("\n--- A2. 分区归属锁定（防止多边形意外漂移） ---")
    for zname, lat, lng in ZONE_EPICENTERS:
        got = ie.zone_for(lat, lng)
        check("zone_for(%s)" % zname, got == zname, "got=%s" % got)


# ==================== B. 大范围扫描不变量 ====================
def run_bounds_and_monotonic():
    print("\n--- B1. 物理界限扫描（产品[0,12] / 学术[1,12]）---")
    bad_prod = bad_acad = n = 0
    mags = (4.0, 5.0, 6.0, 7.0, 7.6, 8.3)
    depths = (5.0, 33.0, 90.0, 160.0)
    dists = (10, 30, 60, 100, 150, 220, 300, 420, 550, 700)
    for zname, elat, elng in ZONE_EPICENTERS:
        tlat, tlng = elat, elng + dists[-1] / 111.0   # 远端点，再由下方按距离回推采样
        for mag in mags:
            for dep in depths:
                for dkm in dists:
                    tlng_d = elng + dkm / (111.0 * max(0.25, __import__("math").cos(__import__("math").radians(elat))))
                    rp = ie.estimate_intensity(mag, elat, elng, dep, tlat, tlng_d, vs30=500)["intensity"]
                    ra = ie.estimate_intensity(mag, elat, elng, dep, tlat, tlng_d, vs30=500,
                                               academic=True)["intensity"]
                    n += 1
                    if not (0.0 <= rp <= 12.0):
                        bad_prod += 1
                    if not (1.0 <= ra <= 12.0):
                        bad_acad += 1
    check("产品模式界限 [0,12]", bad_prod == 0, "%d/%d 违例" % (bad_prod, n))
    check("学术模式界限 [1,12](国标下限)", bad_acad == 0, "%d/%d 违例" % (bad_acad, n))

    print("\n--- B2. 距离单调性（沿正东径向 10→700km）---")
    mono_bad = drop_bad = 0
    total_checks = 0
    import math
    for zname, elat, elng in ZONE_EPICENTERS[:2]:   # 两个分区即可覆盖点源/线源/候选路径
        for mag in (4.5, 5.5, 6.5, 7.6):
            prev = None
            start_val = end_val = None
            for i, dkm in enumerate(range(10, 701, 25)):
                tlng = elng + dkm / (111.0 * math.cos(math.radians(elat)))
                cur = ie.estimate_intensity(mag, elat, elng, 14, elat, tlng, vs30=500)["intensity"]
                if prev is not None:
                    total_checks += 1
                    if cur > prev + 0.05:
                        mono_bad += 1
                if i == 0:
                    start_val = cur
                end_val = cur
                prev = cur
            if start_val is not None and end_val is not None:
                if start_val - end_val < (1.0 if mag < 6.0 else 2.0):
                    drop_bad += 1
    check("距离单调(允许0.05容差)", mono_bad == 0, "%d 步逆增" % mono_bad)
    check("全程衰减幅度合理", drop_bad == 0, "%d 条剖面衰减不足" % drop_bad)

    print("\n--- B3. 震级单调性（同点位，M4.5→8.0）---")
    mag_bad = 0
    for zname, elat, elng in ZONE_EPICENTERS[:2]:
        for dkm in (30, 120, 350):
            tlng = elng + dkm / (111.0 * math.cos(math.radians(elat)))
            prev = None
            for mag in (4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0):
                cur = ie.estimate_intensity(mag, elat, elng, 14, elat, tlng, vs30=500)["intensity"]
                if prev is not None:
                    tol = 0.05 if mag <= 7.0 else 0.15   # M>7 候选集扩张允许微小回落
                    if cur < prev - tol:
                        mag_bad += 1
                prev = cur
    check("震级单调", mag_bad == 0, "%d 处逆减" % mag_bad)

    print("\n--- B4. 重复调用确定性 ---")
    r1 = ie.estimate_intensity(7.0, 31.0, 103.4, 14, 30.9, 103.5, vs30=500)
    r2 = ie.estimate_intensity(7.0, 31.0, 103.4, 14, 30.9, 103.5, vs30=500)
    check("两次调用结果完全一致",
          r1["intensity"] == r2["intensity"] and r1["pga_cm_s2"] == r2["pga_cm_s2"],
          "I=%.4f/%.4f" % (r1["intensity"], r2["intensity"]))


# ==================== C. 扰动连续性 ====================
def run_continuity():
    print("\n--- C. 输入扰动连续性（±0.01°/±0.05M/±1km）---")
    import math
    bad = 0
    cases = [
        # (mag, elat, elng, dep, tlat, tlng) 近场线源/候选敏感场景 + 中场
        (7.6, 31.0, 103.4, 14, 31.05, 103.55),
        (6.5, 25.67, 99.87, 10, 25.75, 99.95),
        (8.3, 39.6, 118.2, 10, 39.7, 118.3),
        (5.5, 43.5, 83.8, 12, 43.56, 83.86),
    ]
    for mag, elat, elng, dep, tlat, tlng in cases:
        base = ie.estimate_intensity(mag, elat, elng, dep, tlat, tlng, vs30=500,
                                     academic=True)["intensity"]
        for dlat, dlng, dm, dd in ((0.01, 0, 0, 0), (-0.01, 0, 0, 0),
                                   (0, 0.01, 0, 0), (0, -0.01, 0, 0),
                                   (0, 0, 0.05, 0), (0, 0, -0.05, 0),
                                   (0, 0, 0, 1.0), (0, 0, 0, -1.0)):
            cur = ie.estimate_intensity(mag + dm, elat, elng, dep + dd,
                                        tlat + dlat, tlng + dlng, vs30=500,
                                        academic=True)["intensity"]
            if abs(cur - base) > 0.15:
                bad += 1
    check("学术模式连续性 |ΔI|<=0.15", bad == 0, "%d 处跳变" % bad)

    bad_p = 0
    for mag, elat, elng, dep, tlat, tlng in cases:
        base = ie.estimate_intensity(mag, elat, elng, dep, tlat, tlng, vs30=500)["intensity"]
        for dlat, dlng in ((0.01, 0), (-0.01, 0), (0, 0.01), (0, -0.01)):
            cur = ie.estimate_intensity(mag, elat, elng, dep,
                                        tlat + dlat, tlng + dlng, vs30=500)["intensity"]
            if abs(cur - base) > 0.15:
                bad_p += 1
    check("产品模式近场连续性 |ΔI|<=0.15", bad_p == 0, "%d 处跳变" % bad_p)


# ==================== D. 分区边界过渡 ====================
def run_zone_boundary():
    print("\n--- D. 分区边界过渡平滑（青藏|中强 边界, lat=30.0, lng≈99.32）---")
    vals = []
    zones = []
    lng = 99.20
    while lng <= 99.45 + 1e-9:
        r = ie.estimate_intensity(6.5, 30.0, 99.0, 10, 30.0, round(lng, 3), vs30=500)
        vals.append(r["intensity"])
        zones.append(r["zone"])
        lng += 0.01
    switches = sum(1 for i in range(1, len(zones)) if zones[i] != zones[i - 1])
    max_step = max(abs(vals[i] - vals[i - 1]) for i in range(1, len(vals)))
    # D1: 衰减分区按震中选取，目标点跨边界不切换分区；I 仍随距离平滑变化
    check("目标跨边界不切换衰减分区且无跳变", switches == 0 and max_step <= 0.25,
          "switch=%d maxΔI=%.3f" % (switches, max_step))
    check("目标点区输出=震中区", all(z == ie.zone_for(30.0, 99.0) for z in zones),
          "zone=%s epi=%s" % (zones[0], ie.zone_for(30.0, 99.0)))
    _, bw_a, _ = ie._zone_blend_params(30.0, 99.31)
    _, bw_b, _ = ie._zone_blend_params(30.0, 99.34)
    far_w, _far_n = ie._zone_blend_params(30.0, 102.0)[1], None
    check("缓冲带混合权重∈(0,1)、远区=1",
          0.0 < bw_a < 1.0 and 0.0 < bw_b < 1.0 and abs(far_w - 1.0) < 1e-9,
          "w=%.3f/%.3f far=%.3f" % (bw_a, bw_b, far_w))
    # 显式指定分区（本会话新增能力）：非法名报错、合法名生效
    try:
        ie.grid_intensity(7.0, 30.0, 99.0, 10, 29.9, 98.9, 30.1, 99.5, res_km=15.0, zone="不存在的区")
        check("显式分区非法名报错", False)
    except ValueError:
        check("显式分区非法名报错", True)
    g, meta = ie.grid_intensity(7.0, 30.0, 99.0, 10, 29.9, 98.9, 30.1, 99.5,
                                res_km=15.0, zone="青藏区")
    check("显式分区网格计算生效", g.shape[0] > 0)


# ==================== E. PGV 修正标量/向量一致性 ====================
def run_pgv_scalar_vec():
    if np is None:
        print("\n--- E. PGV 标量/向量一致性: SKIP (no numpy) ---")
        return
    print("\n--- E. PGV 修正 标量 vs 向量（model+table 双模式含边界值）---")
    import random
    random.seed(42)
    bad_m = 0
    for _ in range(120):
        region = random.choice(["JP", "TR", "CN"])
        rr = random.uniform(1, 900)
        vs = random.uniform(120, 1200)
        dep = random.choice([0, 8, 30, 70])
        s = ie.pgv_correction(region, rr, depth=dep, vs30=vs)
        v = float(ie.pgv_correction_vec(region, np.array([rr]),
                                        depth=dep, vs30s=np.array([vs]))[0])
        if abs(s - v) > 1e-9:
            bad_m += 1
    check("model 模式一致(随机120)", bad_m == 0, "%d 不符" % bad_m)

    old_mode = ie.PGV_CORR_MODE
    ie.PGV_CORR_MODE = "table"
    bad_t = 0
    try:
        edge_rs = (0.1, 59.9, 60.0, 99.9, 100.0, 199.9, 200.0,
                   399.9, 400.0, 400.1, 800.0)
        for region in ("JP", "TR", "CN"):
            arr = np.array(edge_rs)
            for dep in (0, 70):
                s_vals = [ie.pgv_correction(region, rr, depth=dep, vs30=500.0) for rr in edge_rs]
                v_vals = ie.pgv_correction_vec(region, arr, depth=dep, vs30s=np.full(len(edge_rs), 500.0))
                for s, v in zip(s_vals, v_vals):
                    if abs(s - float(v)) > 1e-12:
                        bad_t += 1
    finally:
        ie.PGV_CORR_MODE = old_mode
    check("table 模式一致(全段边界值)", bad_t == 0, "%d 不符" % bad_t)


# ==================== F/G. 网格路径交叉验证 ====================
def run_grid_crosscheck():
    if np is None:
        print("\n--- F/G. 网格交叉验证: SKIP (no numpy) ---")
        return
    print("\n--- F. 单点估算 vs 网格中心 ---")
    tl, tn = 30.9, 103.5
    r = ie.estimate_intensity(7.6, 31.0, 103.4, 14, tl, tn, vs30=500)
    g, meta = ie.grid_intensity(7.6, 31.0, 103.4, 14, tl - 0.2, tn - 0.2,
                                tl + 0.2, tn + 0.2, res_km=5.0)
    center = float(g[g.shape[0] // 2][g.shape[1] // 2])
    diff = abs(center - r["intensity"])
    check("单点 vs 网格中心 |Δ|<=0.35", diff <= 0.35,
          "single=%.3f grid=%.3f" % (r["intensity"], center))

    print("\n--- G. 向量化网格 vs 纯 Python 回退 ---")
    box_args = (7.0, 31.0, 103.4, 14)
    gv, mv = ie.grid_intensity(*box_args, 30.8, 103.2, 31.2, 103.6, res_km=15.0)
    saved = ie._HAS_NUMPY
    try:
        ie._HAS_NUMPY = False
        gp, mp = ie.grid_intensity(*box_args, 30.8, 103.2, 31.2, 103.6, res_km=15.0)
    finally:
        ie._HAS_NUMPY = saved
    maxd, zero_bad = 0.0, 0
    for i in range(gv.shape[0]):
        for j in range(gv.shape[1]):
            vv, pv = float(gv[i][j]), float(gp[i][j])
            if vv > 0 and pv > 0:
                maxd = max(maxd, abs(vv - pv))
            elif (vv == 0) != (pv == 0):
                # 剪枝置零语义：向量路径剪掉的格子纯 Python 应为亚阈值(<1.5)
                if pv > 1.5:
                    zero_bad += 1
    check("回退路径一致(active格 |Δ|<=0.10)", maxd <= 0.10, "maxΔ=%.4f" % maxd)
    check("剪枝零值语义正确", zero_bad == 0, "%d 格违例" % zero_bad)


# ==================== H. 学术/产品模式关系 ====================
def run_academic_product():
    print("\n--- H. 学术/产品模式关系 ---")
    rp = ie.estimate_intensity(4.9, 23.193, 101.443, 0, 26.57, 101.71, vs30=500)["intensity"]
    ra = ie.estimate_intensity(4.9, 23.193, 101.443, 0, 26.57, 101.71, vs30=500,
                               academic=True)["intensity"]
    check("远场无感: 产品置0/学术保留国标下限", rp == 0.0 and ra >= 1.0,
          "product=%.2f academic=%.2f" % (rp, ra))
    ip = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)["intensity"]
    ia = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600,
                               academic=True)["intensity"]
    check("近场大震: 产品(最坏候选抬升)>=学术", ip >= ia - 0.05,
          "product=%.2f academic=%.2f" % (ip, ia))


# ==================== I. σ 与超越概率性质 ====================
def run_sigma_prob():
    print("\n--- I. σ 合成与超越概率性质 ---")
    bad_sigma = bad_prob = 0
    for zname, elat, elng in ZONE_EPICENTERS:
        for mag, dkm in ((5.5, 40), (7.0, 150), (8.0, 400)):
            tlng = elng + dkm / 111.0
            r = ie.estimate_intensity(mag, elat, elng, 14, elat, tlng, vs30=500)
            sig = r.get("sigma", 0)
            comp = r.get("sigma_components") or {}
            ssq = sum(v * v for v in comp.values())
            if not (sig > 0 and sig <= ie.SIGMA_MAX + 1e-9):
                bad_sigma += 1
            if not (abs(sig * sig - ssq) < 1e-6 or abs(sig - ie.SIGMA_MAX) < 1e-9):
                bad_sigma += 1
            rng = r.get("intensity_range") or [None, None]
            # range 端点由"未舍入的内部烈度 ± σ"分别四舍五入到 2 位，
            # 与输出端已舍入的 intensity 相差最多两层各半格，容差取 1.1e-2
            if len(rng) != 2 or abs(rng[0] - (r["intensity"] - sig)) > 1.1e-2 \
                    or abs(rng[1] - (r["intensity"] + sig)) > 1.1e-2:
                bad_sigma += 1
            ps = [r.get(k) for k in ("p_ge_4", "p_ge_5", "p_ge_6", "p_ge_7")]
            if any(p is None for p in ps):
                # 无感点可能没有概率字段，跳过该子例
                continue
            for p in ps:
                if not (0.0 <= p <= 1.0):
                    bad_prob += 1
            if not (ps[0] >= ps[1] >= ps[2] >= ps[3] - 1e-9):
                bad_prob += 1
    check("σ 性质(正值/上限/分量平方和/区间)", bad_sigma == 0)
    check("超越概率单调递减且∈[0,1]", bad_prob == 0)


# ==================== J. 性能冒烟 ====================
def run_perf():
    print("\n--- J. 性能冒烟 ---")
    t0 = time.time()
    reps = 100
    for _ in range(reps):
        ie.estimate_intensity(7.0, 31.0, 103.4, 14, 30.9, 103.5, vs30=500)
    avg_ms = (time.time() - t0) / reps * 1000
    check("单点热路径 avg<5ms", avg_ms < 5.0, "%.2f ms" % avg_ms)

    if np is not None:
        ie.grid_intensity(7.6, 31.0, 103.4, 14, 29.8, 102.2, 32.2, 104.6, res_km=5.0)
        t0 = time.time()
        g, meta = ie.grid_intensity(7.6, 31.0, 103.4, 14, 29.8, 102.2, 32.2, 104.6, res_km=5.0)
        grid_ms = (time.time() - t0) * 1000
        check("M7.6 网格热路径 <500ms (%dx%d)" % (meta["rows"], meta["cols"]),
              grid_ms < 500, "%.0f ms" % grid_ms)


# ==================== K. 倒计时物理口径不变量 ====================
def run_countdown():
    print("\n--- K. 倒计时物理口径不变量 ---")
    try:
        import ws_server as wss
    except Exception as e:
        # 管理运行时可能缺 requests 等可选依赖：SKIP 而非 FAIL
        print("SKIP (ws_server 不可导入: %s)" % e)
        return
    cd = wss.calc_countdown

    vals = [cd(d, 15, 6.5) for d in range(50, 2001, 25)]
    mono = all(vals[i] >= vals[i - 1] for i in range(1, len(vals)))
    check("距离越远预警时间越多(单调不减)", mono)

    bad = [v for v in vals if not isinstance(v, int) or v < 0]
    check("输出为非负整数", not bad, "违例=%s" % bad[:3])

    ok_d = all(cd(300, h2, 6.0) >= cd(300, h1, 6.0) for h1, h2 in ((10, 30), (30, 70), (0, 120)))
    check("深度加深走时更长->倒计时增大", ok_d)

    mags_ok = all(cd(600, 20, m2) <= cd(600, 20, m1)
                  for m1, m2 in ((5.0, 5.8), (5.8, 7.0), (7.0, 9.0)))
    check("震级增大处理延迟->倒计时不增", mags_ok)

    v = cd(350, 15, 7.0)   # sqrt(350^2+15^2)/3.8 - min(8, 3+1) ≈ 88s
    check("经验值抽查(350km,h15,M7≈88s)", abs(v - 88) <= 3, "%ds" % v)


# ==================== L. 场地非线性 / σ标定 / 区域GMPE ====================
def run_nl_sigma_regional():
    print("\n--- L. 场地非线性(影子) / σ实测标定 / 区域GMPE分派 ---")
    if np is None:
        print("SKIP (no numpy)")
        return
    import json as _json
    import tempfile

    # CN 场景（避开区域 GMPE 分派，隔离检验场地非线性本身）
    r = ie.estimate_intensity(6.9, 30.0, 103.0, 20, 30.2, 103.2, vs30=150)
    f_pga = r.get("site_nl_pga")
    check("NL 影子字段存在且 F∈(0,1]", f_pga is not None and 0.0 < f_pga < 1.0,
          "F=%.4f mode=%s" % (f_pga or 0, r.get("site_nl_mode")))

    saved_mode = ie.SITE_NL_MODE
    try:
        ie.SITE_NL_MODE = "off"
        i_off_soft = ie.estimate_intensity(6.9, 30.0, 103.0, 20, 30.2, 103.2, vs30=150)["intensity"]
        i_off_rock = ie.estimate_intensity(6.9, 30.0, 103.0, 20, 30.2, 103.2, vs30=760)["intensity"]
        ie.SITE_NL_MODE = "apply"
        i_apl_soft = ie.estimate_intensity(6.9, 30.0, 103.0, 20, 30.2, 103.2, vs30=150)["intensity"]
        i_apl_rock = ie.estimate_intensity(6.9, 30.0, 103.0, 20, 30.2, 103.2, vs30=760)["intensity"]
        ie.SITE_NL_MODE = "off"
        one = ie.site_nonlinear_factor(400.0, 150.0)
    finally:
        ie.SITE_NL_MODE = saved_mode
    check("软土 apply 显著折减(ΔI>0.15)", i_off_soft - i_apl_soft > 0.15,
          "off=%.2f apply=%.2f" % (i_off_soft, i_apl_soft))
    check("基岩 apply 近似不变(|ΔI|<0.05)", abs(i_off_rock - i_apl_rock) < 0.05,
          "off=%.2f apply=%.2f" % (i_off_rock, i_apl_rock))
    check("off 模式 F 恒为 1", abs(one - 1.0) < 1e-12)

    # -- L2 σ 实测标定 --
    saved_path, saved_calib, saved_mode = ie._SIGMA_CALIB_PATH, ie._SIGMA_CALIB, ie.SIGMA_ATT_MODE
    tmp = os.path.join(tempfile.gettempdir(), "sigma_calib_test.json")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            _json.dump({"buckets": [{
                "zone": "中强地震区", "r_lo": 100, "r_hi": 200,
                "vs_lo": 400, "vs_hi": 500, "n": 12,
                "sigma_I": 0.9, "sigma_lgpga": 0.284, "bias_lgpga": 0.05}]}, f)
        ie._SIGMA_CALIB_PATH = tmp
        ie._SIGMA_CALIB = None
        s_hit, n_hit = ie.sigma_att_calibrated("中强地震区", 150.0, 450.0)
        s_miss, _ = ie.sigma_att_calibrated("东部强震区", 150.0, 450.0)
        check("标定桶命中/未命中", s_hit == 0.9 and n_hit == 12 and s_miss is None,
              "hit=%.2f n=%d" % (s_hit or -1, n_hit))
        ie.SIGMA_ATT_MODE = "calib"
        r_cal = ie.estimate_intensity(6.5, 30.0, 105.0, 10, 30.0, 106.35, vs30=450)
        comp = (r_cal.get("sigma_components") or {}).get("att")
        check("calib 模式 att 分量取桶值", comp == 0.9, "att=%s (r=%.0fkm 落桶)" % (
            comp, r_cal.get("r_used_km") or -1))
    finally:
        ie._SIGMA_CALIB_PATH = saved_path
        ie._SIGMA_CALIB = saved_calib
        ie.SIGMA_ATT_MODE = saved_mode

    # -- L3 区域 GMPE 分派 --
    saved_flag, saved_cache = ie.GMPE_REGIONAL_ENABLED, ie._gmpe_regional
    try:
        ie.GMPE_REGIONAL_ENABLED = True
        ie._gmpe_regional = None
        has_jp = ie.regional_gmpe("JP", "PGA") is not None
        p_base = ie.attenuation_pga_pgv("中强地震区", 7.0, 200.0, region=None)
        p_jp = ie.attenuation_pga_pgv("中强地震区", 7.0, 200.0, region="JP")
        p_cn = ie.attenuation_pga_pgv("中强地震区", 7.0, 200.0, region="CN")
        check("JP 分派生效/CN 隔离", has_jp and p_jp[0] != p_base[0] and p_cn == p_base,
              "base=%.1f jp=%.1f" % (p_base[0], p_jp[0]))
        r_on = ie.estimate_intensity(6.5, 35.0, 140.0, 15, 35.2, 140.2, vs30=450)["intensity"]
        ie.GMPE_REGIONAL_ENABLED = False
        ie._gmpe_regional = None
        r_off = ie.estimate_intensity(6.5, 35.0, 140.0, 15, 35.2, 140.2, vs30=450)["intensity"]
        check("JP 事件端到端差异", r_on != r_off, "on=%.2f off=%.2f" % (r_on, r_off))
    finally:
        ie.GMPE_REGIONAL_ENABLED = saved_flag
        ie._gmpe_regional = saved_cache


def run_directionality():
    print("\n--- M. 方向性振幅调制 (A4) ---")
    # D4: 默认关闭 cos² 对称调制（非物理）；F_dir=1, σ_dir=0
    f1, s1 = ie.directionality_factor(0.0, 0.0, 8.0)
    f2, s2 = ie.directionality_factor(0.0, 90.0, 8.0)
    f3, s3 = ie.directionality_factor(0.0, 0.0, 6.0)
    check("默认关闭方向性 F=1", abs(f1 - 1.0) < 1e-9 and ie.DIRECTIONALITY_ENABLED is False,
          "F=%.4f enabled=%s" % (f1, ie.DIRECTIONALITY_ENABLED))
    check("M8 垂直走向 F=1", abs(f2 - 1.0) < 1e-9, "F=%.4f" % f2)
    check("M6 无方向性 F=1", abs(f3 - 1.0) < 1e-9, "F=%.4f" % f3)
    r_along = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.5, 104.0, vs30=445,
                                     event_time=1210576081)
    r_perp = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 30.5, 104.0, vs30=445,
                                    event_time=1210576081)
    # 沿走向抬升来自 κ 包络线源几何，不依赖 cos² 调制
    check("走向前方烈度 >= 垂直方向", r_along["intensity"] >= r_perp["intensity"],
          "along=%.2f perp=%.2f" % (r_along["intensity"], r_perp["intensity"]))
    f4, s4 = ie.directionality_factor(45.0, 45.0, 8.0)
    check("默认 σ_dir=0", abs(s4) < 1e-9 and abs(s1) < 1e-9, "σ_dir=%.4f" % s4)
    # 显式开启时 cos² 路径仍可用（保留 API，供消融）
    saved = ie.DIRECTIONALITY_ENABLED
    ie.DIRECTIONALITY_ENABLED = True
    try:
        f_on, s_on = ie.directionality_factor(0.0, 0.0, 8.0)
        f_off, s_off = ie.directionality_factor(0.0, 90.0, 8.0)
        check("显式开启时沿走向 F>1 且垂直=1", f_on > 1.0 and abs(f_off - 1.0) < 1e-9,
              "F_along=%.4f F_perp=%.4f" % (f_on, f_off))
        check("显式开启时 σ_dir>0 (沿走向)", s_on > 0, "σ_dir=%.4f" % s_on)
    finally:
        ie.DIRECTIONALITY_ENABLED = saved


def main():
    t0 = time.time()
    print("=" * 72)
    print("烈度引擎宽域回归（物理不变量 + 分区覆盖 + 路径交叉验证）")
    print("=" * 72)
    run_real_cases()
    run_zone_lock()
    run_bounds_and_monotonic()
    run_continuity()
    run_zone_boundary()
    run_pgv_scalar_vec()
    run_grid_crosscheck()
    run_academic_product()
    run_sigma_prob()
    run_countdown()
    run_nl_sigma_regional()
    run_directionality()
    run_perf()
    dt = time.time() - t0
    print("-" * 72)
    if failed:
        print("FAIL: %d 项未通过 (耗时 %.1fs)" % (failed, dt))
        sys.exit(1)
    print("全部通过 (耗时 %.1fs)" % dt)


if __name__ == "__main__":
    main()
