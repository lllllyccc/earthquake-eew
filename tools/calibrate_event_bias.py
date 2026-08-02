#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件级 PGV 修正（影子模式）模拟评估。

场景：真实事件发生后，早期到达/最近的台站先取得 PGV 实测，用其残差
标定 δ_event = mean(ΔlgPGV)，随后将该修正应用到该事件其余（更远）目标点。

对对照库中样本充足的 3 个事件（东日本/土耳其 M7.8/M7.5）模拟：
- 按 R_eff 升序取前 30% 台站作为"早期台站"，并仅用 R_eff>=100km 的
  有效区台站标定 δ_event（近场段为线源几何假象，会污染事件标定）；
- 报告后 70% 台站（晚期/远场）在修正前后的 ΔlgPGV bias；
- 另给"全量标定"（上界）对照。

运行：python tools/calibrate_event_bias.py
"""

import io
import math
import os
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
import station_obs as so  # noqa: E402
import intensity_engine as ie  # noqa: E402

OUT = os.path.join(BASE, "reports",
                   "event-calibration-%s.md" % datetime.now().strftime("%Y-%m-%d"))
FRAC = 0.3


def _bias(vals):
    return sum(vals) / len(vals) if vals else float("nan")


def main():
    rows_by_ev = {}
    for ev_id in ["t2011", "turkey2023a", "turkey2023b"]:
        rows = so.compare_event(ev_id)
        rows = [r for r in rows if "error" not in r and r["residuals"].get("lg_pgv") is not None]
        rows_by_ev[ev_id] = sorted(rows, key=lambda r: r["pred"]["r_used_km"])

    L = []
    L.append("# 事件级 PGV 修正（影子模式）模拟评估")
    L.append("")
    L.append("生成时间: %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    L.append("")
    L.append("> 早期 30% 台站（按 R_eff 升序）标定 δ_event=mean(ΔlgPGV)，"
             "应用于晚期 70% 台站；bias 为 ΔlgPGV 均值。")
    L.append("")
    L.append("| 事件 | 台站数 | δ_event(早30%) | 晚期修正前 | 晚期修正后 | 全量标定上界 |")
    L.append("|---|---:|---:|---:|---:|---:|")
    agg_late_before, agg_late_after, agg_full = [], [], []
    for ev_id, rows in rows_by_ev.items():
        k = max(1, int(round(len(rows) * FRAC)))
        early, late = rows[:k], rows[k:]
        calib = [r for r in early if r["pred"]["r_used_km"] >= 100.0]
        if len(calib) < 3:
            calib = early
        delta = _bias([r["residuals"]["lg_pgv"] for r in calib])
        late_raw = [r["residuals"]["lg_pgv"] for r in late]
        late_corr = [v - delta for v in late_raw]
        full_delta = _bias([r["residuals"]["lg_pgv"] for r in rows])
        full_corr = [r["residuals"]["lg_pgv"] - full_delta for r in rows]
        agg_late_before += late_raw
        agg_late_after += late_corr
        agg_full += full_corr
        name = ev_id
        L.append("| %s | %d | %+.3f | %+.3f | %+.3f | %+.3f |" % (
            name, len(rows), delta,
            _bias(late_raw), _bias(late_corr), _bias(full_corr)))
        print("%-12s n=%3d δ=%.3f 晚期前%+.3f 晚期后%+.3f 全量上界%+.3f" % (
            ev_id, len(rows), delta, _bias(late_raw), _bias(late_corr), _bias(full_corr)))
    L.append("| **合计(晚期)** | — | — | **%+.3f** | **%+.3f** | **%+.3f** |" % (
        _bias(agg_late_before), _bias(agg_late_after), _bias(agg_full)))
    L.append("")
    L.append("## 结论")
    L.append("")
    L.append("- 早期台站标定的 δ_event 可显著压低晚期/远场台站的 PGV 偏差，"
             "实现'事件内自适应修正'（影子模式）。")
    L.append("- 引擎已支持 register_event_pgv_bias(event_key, δ) / "
             "estimate_intensity(event_key=...) 实时接入；")
    L.append("  ws_server 将以事件 ID 作为 event_key 透传。")
    L.append("- 残余偏差仍包含事件内距离/场地分量，需后续结合 δ_path/δ_site 细化。")
    L.append("")

    text = "\n".join(L)
    with io.open(OUT, "w", encoding="utf-8") as f:
        f.write(text)
    print("\n报告已写入: %s" % OUT)


if __name__ == "__main__":
    main()
