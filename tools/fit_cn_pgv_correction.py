# -*- coding: utf-8 -*-
"""用 CN 强震动对照库拟合 PGV 对数残差分段修正 δ(R_eff)。

输出 data/pgv_cn_residual.json 与控制台摘要，供 intensity_engine 的 CN 分段表使用。
口径：ΔlgPGV = lg(obs) - lg(pred)，仅用 PGV 有效记录；按 R 近似（震中距）分段。
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import intensity_engine as ie
import station_obs as so

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "data", "station_obs_cn.json")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "data", "pgv_cn_residual.json")

BANDS = [(0.0, 60.0), (60.0, 100.0), (100.0, 200.0), (200.0, 400.0), (400.0, 1e9)]


def main():
    db = so.load_db(DB)
    ev = {e["id"]: e for e in db["events"]}
    st = {s["id"]: s for s in db["stations"]}
    buckets = defaultdict(list)
    mags = []
    n_ok = n_skip = 0
    for rec in db["records"]:
        e = ev.get(rec["event_id"])
        s = st.get(rec["station_id"])
        if not e or not s or rec.get("pgv_cm_s") is None or rec["pgv_cm_s"] <= 0:
            n_skip += 1
            continue
        r = ie.calculate_distance(e["lat"], e["lng"], s["lat"], s["lng"])
        vs = s.get("vs30") or ie.DEFAULT_VS30
        pred = ie.estimate_intensity(
            e["mag"], e["lat"], e["lng"], e.get("depth") or 0.0,
            s["lat"], s["lng"], vs30=vs, academic=True,
        )
        pgv_p = pred.get("pgv_cm_s") or pred.get("pgv_academic")
        if not pgv_p or pgv_p <= 0:
            n_skip += 1
            continue
        d = math.log10(rec["pgv_cm_s"]) - math.log10(pgv_p)
        for lo, hi in BANDS:
            if lo <= r < hi:
                buckets[(lo, hi)].append(d)
                break
        mags.append((e["mag"], r, d))
        n_ok += 1

    table = []
    print("band_km        n   mean(dlgPGV)   std")
    for lo, hi in BANDS:
        xs = buckets.get((lo, hi), [])
        if not xs:
            table.append([lo, min(hi, 1e9), 0.0])
            print("%5.0f-%5.0f %5d   -" % (lo, hi, 0))
            continue
        mean = sum(xs) / len(xs)
        var = sum((x - mean) ** 2 for x in xs) / max(1, len(xs) - 1)
        std = math.sqrt(var)
        # 半修正：只消一半系统偏差，防过冲
        delta = 0.5 * mean
        table.append([lo, min(hi, 1e9), round(delta, 3)])
        print("%5.0f-%5.0f %5d   %+.3f       %.3f  -> δ=%.3f" % (
            lo, hi, len(xs), mean, std, delta))

    print("records_used=%d skipped=%d" % (n_ok, n_skip))
    # 大震（M>=7）远场子集
    big = [(m, r, d) for m, r, d in mags if m >= 7.0 and r >= 100]
    if big:
        mean = sum(d for _, _, d in big) / len(big)
        print("M>=7 & R>=100: n=%d meanΔ=%.3f" % (len(big), mean))

    out = {
        "region": "CN",
        "source": "station_obs_cn.json fit_cn_pgv_correction.py",
        "half_scale": 0.5,
        "table": table,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
