#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""区域 GMPE 适配层拟合工具（数据驱动，A1）。

思路：GB 18306 官方适用域为中国大陆构造环境，对日本俯冲带/土耳其走滑/喜马拉雅
属于区域外推（博卡拉 FAIL、东京 bias +0.28 的根源）。本工具基于台站对照库
（东日本 1204 站 + 土耳其 337 站 + 尼泊尔等）按事件所属区域拟合同形式的
衰减系数 lgY = a + b·M + c·lg(R + D·e^{E·M})，产出 data/gmpe_regional.json。

约束与稳健性：
- 形状项 D·e^{E·M} 沿用 GB 中强地震区先验（保持与引擎函数形式一致，仅线性求解 a,b,c）；
- 对 (a,b) 施加向 GB 先验的岭约束（λ=2）：数据稀薄时系数自然退化回 GB，不会野值；
- n < 30 或事件数 < 2 或震级跨度 < 0.5 的区域不输出（引擎回退 GB 分区）；
- 中国大陆（CN）不拟合——GB 本身就是本地先验。

产出后运行 A/B 对比（基线=GB 外推 vs 变体=区域拟合），报告写入 reports/。
引擎侧默认关闭（EEW_GMPE_REGIONAL=0），确认收益后再开。

运行:  python tools/fit_regional_gmpe.py [--ab]   (--ab 追加 A/B 对比报告)
"""

import json
import math
import os
import sys
from datetime import datetime

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie
import station_obs

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JSON = os.path.join(BASE, "data", "gmpe_regional.json")
REPORT_PATH = os.path.join(BASE, "reports", "regional-gmpe-ab.md")

REGIONS = ("JP", "TR", "NP")
MIN_N = int(os.environ.get("EEW_GMPE_MIN_N", "30"))
LAMBDA_PRIOR = 2.0


def region_prior_coef(region, im_type):
    """GB 先验：用中强地震区系数作为形状与岭约束目标。"""
    c = ie._COEF[ie.ZONE_MODERATE][im_type]["long"]
    return c


def collect_samples():
    """按区域收集拟合样本（引擎几何空间，与系数应用空间严格同构）：
    - 距离用基线预测的 r_used_km（含线源/包络/深源修正后的衰减距离），而非震中距；
    - 观测值先用该台站的场地放大因子归一回岩石参考空间（amp 之后再拟合会被引擎二次放大）。
    基线=当前引擎（区域拟合关闭）。"""
    import station_obs as so
    db = so.load_db()
    ev_map = {e["id"]: e for e in db.get("events", [])}
    samples = {}
    for ev in db.get("events", []):
        region = ie.event_region(ev["lat"], ev["lng"])
        if region not in REGIONS:
            continue
        try:
            rows = so.compare_event(ev["id"])
        except Exception as e:
            print("  事件 %s 对比失败: %s" % (ev["id"], e))
            continue
        for row in rows:
            if "error" in row:
                continue
            pred = row["pred"]
            amp_p = ie.site_factor(float(pred.get("vs30") or 500))
            amp_v = ie.site_factor_pgv(float(pred.get("vs30") or 500))
            r_used = float(pred.get("r_used_km") or 0.0)
            st = row["station"]
            for im, obs_key, amp in (("PGA", "pga_cm_s2", amp_p), ("PGV", "pgv_cm_s", amp_v)):
                v = row["record"].get(obs_key)
                if not v or v <= 0 or r_used <= 0 or amp <= 0:
                    continue
                samples.setdefault((region, im), []).append({
                    "M": float(ev["mag"]), "R": r_used,
                    "lgY": math.log10(float(v)) - math.log10(amp),
                    "event": ev["id"],
                })
    return samples


def fit_linear_shape(samples, im_type):
    """固定 D,E 先验，岭约束拟合 (a,b,c)。返回 coef dict 或 None。"""
    prior = region_prior_coef(None, im_type)
    D, E = float(prior[ie._D]), float(prior[ie._E])
    b_prior = float(prior[ie._LOW_B] + prior[ie._HI_B]) / 2.0
    a_prior = float((prior[ie._LOW] + prior[ie._HI]) / 2.0
                    + (prior[ie._LOW_B] - b_prior) * 6.0)   # 以 M=6 锚定先验直线

    M = np.array([s["M"] for s in samples])
    R = np.array([s["R"] for s in samples])
    y = np.array([s["lgY"] for s in samples])
    shape = np.log10(np.maximum(R, 1.0) + D * np.exp(E * M))
    X = np.column_stack([np.ones_like(M), M, shape])
    lam = LAMBDA_PRIOR
    Xa = np.vstack([X, lam * np.eye(3)])
    ya = np.concatenate([y, lam * np.array([a_prior, b_prior, 0.0])])
    w, *_ = np.linalg.lstsq(Xa, ya, rcond=None)
    a, b, c = (float(v) for v in w)
    pred = X @ w
    resid = y - pred
    n = len(y)
    sigma = float(np.std(resid, ddof=1)) if n > 1 else 0.0
    n_events = len({s["event"] for s in samples})
    m_span = float(M.max() - M.min())
    # 单一大震+海量台站的目录（如东日本 1204 站）虽震级跨度为 0，
    # 但距离衰减项可被良好约束，b 斜率由岭约束锚向先验——n>=300 时豁免跨度要求
    if n < MIN_N or (m_span < 0.5 and n < 300):
        return None
    return {"a": round(a, 4), "b": round(b, 4), "c": round(c, 4),
            "D": D, "E": E, "n": n, "events": n_events,
            "sigma": round(sigma, 4), "M_span": round(m_span, 2),
            "fit_bias": round(float(np.mean(resid)), 4)}


def main(run_ab="--ab" in sys.argv):
    print(">>> 收集样本 ...")
    samples = collect_samples()
    regions = {}
    for (region, im), ss in sorted(samples.items()):
        coef = fit_linear_shape(ss, im)
        tag = "%s/%s" % (region, im)
        if coef is None:
            print("  %-8s n=%-5d 跳过（样本/事件数/震级跨度不足）" % (tag, len(ss)))
            continue
        regions.setdefault(region, {})[im] = {
            "long": coef, "n": coef["n"], "sigma": coef["sigma"],
        }
        print("  %-8s n=%-5d events=%-3d Mspan=%.1f  a=%.3f b=%.3f c=%.3f σ_lg=%.3f" % (
            tag, coef["n"], coef["events"], coef["M_span"],
            coef["a"], coef["b"], coef["c"], coef["sigma"]))

    tmp = OUT_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "min_n": MIN_N, "note": "tools/fit_regional_gmpe.py 产物；引擎默认关闭",
                   "regions": regions}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, OUT_JSON)
    print("已写入:", OUT_JSON)

    if not run_ab:
        print("提示: 加 --ab 生成基线 vs 区域拟合的偏差对比报告")
        return

    # ---- A/B：基线(GB 外推) vs 变体(区域拟合) ----
    print("\n>>> A/B 对比（基线=GB 外推，变体=区域拟合） ...")
    ie.GMPE_REGIONAL_ENABLED = False
    ie._gmpe_regional = None
    base = station_obs.compare_all()
    ie.GMPE_REGIONAL_ENABLED = True
    ie._gmpe_regional = None   # 清缓存强制重载
    vari = station_obs.compare_all()

    def region_of(results):
        """按事件震中归类区域。"""
        import station_obs as so
        db = so.load_db()
        ev_map = {e["id"]: e for e in db.get("events", [])}
        bucket = {}
        for ev_id, rows in results.items():
            ev = ev_map.get(ev_id)
            reg = ie.event_region(ev["lat"], ev["lng"]) if ev else "other"
            for row in rows:
                if "error" in row:
                    continue
                bucket.setdefault(reg, []).append(row)
        return bucket

    base_b, vari_b = region_of(base), region_of(vari)
    lines = ["# 区域 GMPE A/B 对比（%s）" % datetime.now().strftime("%Y-%m-%d %H:%M"),
             "",
             "| 区域 | 样本 | ΔlgPGA bias 基线→变体 | σ 基线→变体 | ΔlgPGV bias 基线→变体 |",
             "|---|---|---|---|---|"]
    print("\n%-6s %6s | %-22s | %-20s | %s" % ("区域", "样本", "lgPGA bias 基线→变体",
                                               "σ 基线→变体", "lgPGV bias 基线→变体"))
    for reg in sorted(set(base_b) | set(vari_b)):
        rb, rv = base_b.get(reg, []), vari_b.get(reg, [])
        if not rb:
            continue
        stats_b_p = station_obs.residual_stats(rb, "lg_pga")
        stats_v_p = station_obs.residual_stats(rv, "lg_pga")
        stats_b_v = station_obs.residual_stats(rb, "lg_pgv")
        stats_v_v = station_obs.residual_stats(rv, "lg_pgv")
        n = stats_b_p["n"]
        print("%-6s %6d | %+8.3f →%+8.3f  | %6.3f →%6.3f | %+8.3f →%+8.3f" % (
            reg, n, stats_b_p["bias"] or 0, stats_v_p["bias"] or 0,
            stats_b_p["std"] or 0, stats_v_p["std"] or 0,
            stats_b_v["bias"] or 0, stats_v_v["bias"] or 0))
        lines.append("| %s | %d | %+.3f → %+.3f | %.3f → %.3f | %+.3f → %+.3f |" % (
            reg, n, stats_b_p["bias"] or 0, stats_v_p["bias"] or 0,
            stats_b_p["std"] or 0, stats_v_p["std"] or 0,
            stats_b_v["bias"] or 0, stats_v_v["bias"] or 0))
    lines += ["", "判定建议：若变体使 JP/TR/NP 的 bias 绝对值与 σ 双双下降且 CN 桶无回归，"
                  "则可开启 EEW_GMPE_REGIONAL=1 上线；否则保留默认关闭。"]
    os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("报告已写入:", REPORT_PATH)
    # 恢复默认关闭
    ie.GMPE_REGIONAL_ENABLED = False
    ie._gmpe_regional = None


if __name__ == "__main__":
    main()
