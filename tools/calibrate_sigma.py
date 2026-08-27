#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""σ 实测标定工具：用台站对照库残差按 (分区 × 距离段 × Vs30 段) 分桶，
反演各桶的 σ_att 实测值，产出 data/sigma_calibration.json 供引擎
SIGMA_ATT_MODE="calib" 模式查表（intensity_engine.sigma_att_calibrated）。

统计口径：
- ΔlgPGA = lg(实测PGA) − lg(预测PGA)（station_obs.compare_event 输出）
- 桶内 σ_lg = 样本标准差（n−1）；σ_I = 3.17 × σ_lg（GB/T 17742 PGA 主控映射斜率）
- 桶内样本 n < MIN_N 的桶不写入（引擎回退 zone 先验）

运行:  python tools/calibrate_sigma.py
"""

import json
import math
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie
import station_obs

MIN_N = 8
R_BANDS = [(0, 60), (60, 120), (120, 200), (200, 400), (400, 10000)]
VS_BANDS = [(0, 200), (200, 360), (360, 760), (760, 100000)]
IMAP_SLOPE_PGA = 3.17   # I_A = 3.17·lg(PGA[m/s²])，ΔI ≈ 斜率 × Δlg(PGA)

OUT_JSON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "sigma_calibration.json")


def bucket_iter():
    for zone in (ie.ZONE_EAST, ie.ZONE_MODERATE, ie.ZONE_XINJIANG, ie.ZONE_QINGZANG):
        for r_lo, r_hi in R_BANDS:
            for vs_lo, vs_hi in VS_BANDS:
                yield zone, r_lo, r_hi, vs_lo, vs_hi


def main():
    results = station_obs.compare_all()
    samples = {}   # bucket_key -> [ΔlgPGA, ...]
    n_total = 0
    for ev_id, rows in results.items():
        for row in rows:
            if "error" in row:
                continue
            res = row["residuals"].get("lg_pga")
            if res is None:
                continue
            pred = row["pred"]
            zone = pred.get("zone")
            vs30 = pred.get("vs30") or 0.0
            r_km = float(pred.get("r_used_km") or 0.0)
            for zone_b, r_lo, r_hi, vs_lo, vs_hi in bucket_iter():
                if zone == zone_b and r_lo <= r_km < r_hi and vs_lo <= vs30 < vs_hi:
                    samples.setdefault((zone_b, r_lo, r_hi, vs_lo, vs_hi), []).append(res)
                    n_total += 1
                    break

    buckets = []
    for (zone, r_lo, r_hi, vs_lo, vs_hi), vals in sorted(samples.items()):
        n = len(vals)
        if n < MIN_N:
            continue
        mean = sum(vals) / n
        std = math.sqrt(sum((v - mean) ** 2 for v in vals) / (n - 1))
        buckets.append({
            "zone": zone, "r_lo": r_lo, "r_hi": r_hi, "vs_lo": vs_lo, "vs_hi": vs_hi,
            "n": n,
            "bias_lgpga": round(mean, 4),
            "sigma_lgpga": round(std, 4),
            "sigma_I": round(min(IMAP_SLOPE_PGA * std, ie.SIGMA_MAX), 4),
        })

    # 原子写
    tmp = OUT_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"generated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "min_n": MIN_N,
                   "samples_total": n_total,
                   "buckets": buckets}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, OUT_JSON)

    print("样本总数: %d | 合格桶(n>=%d): %d 个" % (n_total, MIN_N, len(buckets)))
    print("%-8s %-14s %-12s %5s %8s %8s" % ("分区", "R(km)", "Vs30", "n", "bias", "sigma_I"))
    for b in buckets:
        print("%-8s %4.0f~%-8.0f %4.0f~%-6.0f %5d %8.3f %8.3f" % (
            b["zone"], b["r_lo"], b["r_hi"], b["vs_lo"], b["vs_hi"],
            b["n"], b["bias_lgpga"], b["sigma_I"]))
    print("已写入:", OUT_JSON)
    print("启用方式: engine_config.json 中 SIGMA_ATT_MODE=\"calib\"")


if __name__ == "__main__":
    main()
