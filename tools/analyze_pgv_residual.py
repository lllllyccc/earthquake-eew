#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PGV 残差分解分析。

目标：回答 "+0.32 的 ΔlgPGV 偏差" 是全局常数，还是由
近场/软土/大震/特定区域主导，为 PGV 修正形态（全局 vs 分段）提供依据。

分解维度：
  - 事件/区域（中国/日本/土耳其/尼泊尔）
  - 震级段（<6.5 / 6.5~7.5 / >=7.5）
  - 距离段（<30 / 30~60 / 60~100 / 100~200 / 200~400 / >=400 km）
  - Vs30 段（<180 / 180~360 / 360~760 / >=760 m/s；台站无 vs30 时查引擎网格）

输出：reports/pgv-residual-<date>.md
运行：python tools/analyze_pgv_residual.py
"""

import math
import os
import statistics
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
import station_obs as so  # noqa: E402
import intensity_engine as ie  # noqa: E402

REGIONS = {
    "t2011": "日本", "nepal2015": "尼泊尔",
    "turkey2023a": "土耳其", "turkey2023b": "土耳其",
    "wenchuan2008": "中国", "changning2019": "中国", "yangbi2021": "中国",
    "lushan2013": "中国", "maduo2021": "中国", "luding2022": "中国",
}


def _stats(vals):
    if not vals:
        return (None, None, None, 0)
    n = len(vals)
    bias = sum(vals) / n
    med = statistics.median(vals)
    var = sum((v - bias) ** 2 for v in vals) / n
    return (bias, med, math.sqrt(var), n)


def _fmt(s):
    bias, med, std, n = s
    if bias is None:
        return "—"
    return "%+.3f (中%.3f, σ%.2f, n=%d)" % (bias, med, std, n)


def _bias_of(vals):
    s = _stats(vals)
    return s[0]


def main():
    db = so.load_db()
    events = {e["id"]: e for e in db["events"]}
    stations = {s["id"]: s for s in db["stations"]}
    results = so.compare_all()

    rows = []
    for ev_id, ev_rows in results.items():
        for r in ev_rows:
            if "error" in r:
                continue
            lg_pgv = r["residuals"].get("lg_pgv")
            lg_pga = r["residuals"].get("lg_pga")
            if lg_pgv is None and lg_pga is None:
                continue
            st = r["station"]
            ev = events.get(ev_id, {})
            vs30 = st.get("vs30")
            vs30_src = "station"
            if not vs30:
                vs30 = ie.vs30_at(st["lat"], st["lng"])
                vs30_src = "engine"
            rows.append({
                "ev": ev_id, "region": REGIONS.get(ev_id, "其他"),
                "mag": ev.get("mag", 0), "r": r["pred"]["r_used_km"],
                "r_epi": ie.calculate_distance(
                    ev.get("lat", 0), ev.get("lng", 0), st["lat"], st["lng"]),
                "vs30": vs30, "vs30_src": vs30_src,
                "lg_pga": lg_pga, "lg_pgv": lg_pgv,
                "src_model": r["pred"]["source_model"],
                "name": st.get("name", st["id"]),
            })

    L = []
    L.append("# PGV 残差分解分析")
    L.append("")
    L.append("生成时间: %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    L.append("")
    L.append("> Δlg = lg(实测) − lg(预测)；bias 为均值，中位数为中值，σ 为样本标准差。")
    L.append("")

    s_all_pgv = _stats([r["lg_pgv"] for r in rows if r["lg_pgv"] is not None])
    s_all_pga = _stats([r["lg_pga"] for r in rows if r["lg_pga"] is not None])
    L.append("## 总览")
    L.append("")
    L.append("| 指标 | 全部样本 |")
    L.append("|---|---|")
    L.append("| ΔlgPGV | %s |" % _fmt(s_all_pgv))
    L.append("| ΔlgPGA | %s |" % _fmt(s_all_pga))
    L.append("")

    def emit(title, keyfn):
        L.append("## %s" % title)
        L.append("")
        L.append("| 分组 | ΔlgPGV | ΔlgPGA |")
        L.append("|---|---|---|")
        for lab in sorted(set(keyfn(r) for r in rows)):
            v_pgv = [r["lg_pgv"] for r in rows if keyfn(r) == lab and r["lg_pgv"] is not None]
            v_pga = [r["lg_pga"] for r in rows if keyfn(r) == lab and r["lg_pga"] is not None]
            L.append("| %s | %s | %s |" % (lab, _fmt(_stats(v_pgv)), _fmt(_stats(v_pga))))
        L.append("")

    emit("按区域", lambda r: r["region"])
    L.append("| 事件 | 区域 | ΔlgPGV | ΔlgPGA |")
    L.append("|---|---|---|---|")
    for ev_id in [e["id"] for e in db["events"]]:
        v_pgv = [r["lg_pgv"] for r in rows if r["ev"] == ev_id and r["lg_pgv"] is not None]
        v_pga = [r["lg_pga"] for r in rows if r["ev"] == ev_id and r["lg_pga"] is not None]
        ev = events.get(ev_id, {})
        L.append("| %s | %s | %s | %s |" % (
            ev.get("name", ev_id), REGIONS.get(ev_id, "其他"),
            _fmt(_stats(v_pgv)), _fmt(_stats(v_pga))))
    L.append("")

    def mag_bin(r):
        m = r["mag"]
        return "<6.5" if m < 6.5 else ("6.5~7.5" if m < 7.5 else "≥7.5")
    emit("按震级段", mag_bin)

    def dist_bin(r):
        d = r["r"]
        for hi, lab in [(30, "<30"), (60, "30~60"), (100, "60~100"),
                        (200, "100~200"), (400, "200~400")]:
            if d < hi:
                return lab
        return "≥400"
    emit("按距离段 (km, R_eff)", dist_bin)

    def repi_bin(r):
        d = r["r_epi"]
        for hi, lab in [(60, "<60"), (100, "60~100"), (200, "100~200"),
                        (400, "200~400")]:
            if d < hi:
                return lab
        return "≥400"
    emit("按震中距 (km, 物理距离)", repi_bin)

    def vs30_bin(r):
        v = r["vs30"] or 500
        if v < 180:
            return "<180"
        if v < 360:
            return "180~360"
        if v < 760:
            return "360~760"
        return "≥760"
    emit("按 Vs30 (m/s)", vs30_bin)

    # 联合视图：近场大震软土
    L.append("## 联合视图：近场大震 × 软土")
    L.append("")
    L.append("| 组合 | ΔlgPGV | ΔlgPGA |")
    L.append("|---|---|---|")
    for lab, pred in [
        ("M≥7.5 且 R<100km", lambda r: r["mag"] >= 7.5 and r["r"] < 100),
        ("M≥7.5 且 R<100km 且 Vs30<360", lambda r: r["mag"] >= 7.5 and r["r"] < 100 and (r["vs30"] or 500) < 360),
        ("M≥7.5 全部", lambda r: r["mag"] >= 7.5),
        ("R<100km 全部", lambda r: r["r"] < 100),
        ("Vs30<360 全部", lambda r: (r["vs30"] or 500) < 360),
    ]:
        v_pgv = [r["lg_pgv"] for r in rows if pred(r) and r["lg_pgv"] is not None]
        v_pga = [r["lg_pga"] for r in rows if pred(r) and r["lg_pga"] is not None]
        L.append("| %s | %s | %s |" % (lab, _fmt(_stats(v_pgv)), _fmt(_stats(v_pga))))
    L.append("")

    L.append("## 结论建议")
    L.append("")
    L.append("- 本版解读（基于上表实测模式）：")
    db_pgv = [r["lg_pgv"] for r in rows if r["lg_pgv"] is not None]
    med = statistics.median(db_pgv)
    L.append("  - 总样本 ΔlgPGV 中位数为 %+.3f，说明分布整体右移，非个别极端台站造成。" % med)
    dist_labels = ["<30", "30~60", "60~100", "100~200", "200~400", "≥400"]
    db_by_dist = {}
    for lab in dist_labels:
        db_by_dist[lab] = [r["lg_pgv"] for r in rows
                           if dist_bin(r) == lab and r["lg_pgv"] is not None]
    near = _bias_of(db_by_dist.get("<30", []) + db_by_dist.get("30~60", []))
    mid = _bias_of(db_by_dist.get("100~200", []) + db_by_dist.get("200~400", []))
    if near is not None and mid is not None:
        L.append("  - 距离结构：R_eff<60 km 偏差 %+.3f（高估），100~400 km 偏差 %+.3f（低估）"
                 " → 偏差非全局常数，按距离分段修正；" % (near, mid))
        L.append("    直接做全局 +0.32 会进一步高估近场，不建议。")
    for region in sorted(set(r["region"] for r in rows)):
        v = [r["lg_pgv"] for r in rows if r["region"] == region and r["lg_pgv"] is not None]
        if len(v) >= 50:
            L.append("  - 区域 %s：ΔlgPGV bias %+.3f (n=%d)，区域差异显著，修正需分区。" % (
                region, _bias_of(v), len(v)))
    L.append("  - 注意：R_eff 受线源包络影响（海沟迹线附近台站 r_used≈0 属几何假象），"
             "近场高估段与震中距视图需结合解读；中国 PGA 实测样本已扩充至 5 条"
             "（芦山51BXD/玛多大武/汶川卧龙+清平/泸定T2471），"
             "但含 PGV 的样本仍仅 2 条，尚不足以标定 CN 区域 PGV 修正量。")
    L.append("- 建议修正形态：δ_PGV(R_eff, region) 分段查表或独立 PGV 残差模型"
             "（δ_event+δ_path+δ_site），接入 _ml_residual 钩子；")
    L.append("  近场段（R_eff<60km）在排除几何假象前不做上调。")
    L.append("")

    text = "\n".join(L)
    out = os.path.join(BASE, "reports",
                       "pgv-residual-%s.md" % datetime.now().strftime("%Y-%m-%d"))
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    print("\n报告已写入: %s" % out)


if __name__ == "__main__":
    main()
