#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""特大地震对 GEM 断层走向/几何的校验（土耳其 2023、尼泊尔 2015、东日本 2011）。

校验内容：
1. GEM 候选断层的走向是否与该地震实际破裂构造一致（按震源机制/震源区经验走向判定）；
2. 关键城市计算烈度是否落在观测烈度（USGS ShakeMap / JMA / 文献）的合理区间。

说明：本引擎按 EEW "宁过勿漏" 保守口径设计，允许适度高估（+2 度），
低估超过 1.5 度判 FAIL。运行: python tests/validate_megaquakes.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie


EVENTS = [
    {
        "name": "土耳其 2023-02-06 M7.8 (东安纳托利亚断裂 EAF)",
        "mag": 7.8, "lat": 37.174, "lng": 37.032, "depth": 10,
        "strike_ok": (35.0, 80.0),   # EAF 走向 NE-SW（~N50E）
        "note": "卡赫拉曼马拉什双主震之一，EAF 左旋走滑，地表破裂 300km+",
        "cities": [
            ("加济安泰普", 37.066, 37.383, 400, (7.5, 10.0)),
            ("卡赫拉曼马拉什", 37.576, 36.927, 400, (8.0, 10.0)),
            ("安塔基亚", 36.219, 36.163, 400, (8.0, 10.5)),
            ("阿达纳", 37.000, 35.320, 400, (5.5, 8.0)),
            ("迪亚巴克尔", 37.914, 40.231, 400, (5.0, 7.5)),
            ("安卡拉", 39.933, 32.860, 400, (1.5, 4.0)),
        ],
    },
    {
        "name": "土耳其 2023-02-06 M7.5 余震 (埃尔比斯坦/Sürgü 断裂)",
        "mag": 7.5, "lat": 38.024, "lng": 37.196, "depth": 10,
        "strike_ok": (70.0, 115.0),  # Sürgü 断裂近乎 E-W 走向
        "note": "9 小时后破裂至 Sürgü 断层带，独立破裂段",
        "cities": [
            ("埃尔比斯坦", 38.202, 37.189, 400, (8.0, 10.0)),
            ("马拉蒂亚", 38.347, 38.333, 400, (7.0, 9.5)),
            ("阿德亚曼", 37.763, 38.277, 400, (7.0, 9.5)),
        ],
    },
    {
        "name": "尼泊尔 2015-04-25 M7.8 (喜马拉雅主逆冲 MHT)",
        "mag": 7.8, "lat": 28.231, "lng": 84.731, "depth": 15,
        "strike_ok": (70.0, 110.0),  # MHT 走向近 E-W（~N90E）
        "note": "加德满都谷地 VIII~IX，破裂向北倾约 10°",
        "cities": [
            ("加德满都", 27.717, 85.324, 500, (7.5, 9.5)),
            ("博卡拉", 28.209, 83.986, 500, (4.5, 7.0)),
            ("拉萨", 29.652, 91.172, 500, (1.5, 4.0)),
        ],
    },
    {
        "name": "东日本 2011-03-11 M9.0 (日本海沟俯冲巨型逆冲)",
        "mag": 9.0, "lat": 38.297, "lng": 142.373, "depth": 24,
        "strike_ok": (0.0, 25.0),     # 日本海沟走向近 N-S（轴向折叠到 [0,180)）
        "note": "破裂面约 500km×200km；GEM 海沟迹线在震中东侧约 140km",
        "cities": [
            ("仙台", 38.268, 140.869, 300, (6.0, 7.5)),
            ("石卷", 38.434, 141.303, 300, (6.5, 8.0)),
            ("福岛", 37.760, 140.467, 300, (5.5, 7.5)),
            ("八户", 40.512, 141.488, 300, (5.5, 7.0)),
            ("东京", 35.676, 139.650, 300, (4.5, 6.0)),
        ],
    },
]


def main():
    ie._gem_faults = None  # 强制重载（含新增区域文件）
    ie._load_gem_faults()
    failed = warned = 0
    print("断层库断层总数: %d\n" % len(ie._load_gem_faults()))
    for ev in EVENTS:
        print("=" * 78)
        print("事件: %s" % ev["name"])
        print("说明: %s" % ev["note"])
        t0 = time.perf_counter()
        cands = ie.candidates_for(ev["lat"], ev["lng"], mag=ev["mag"])
        dt = (time.perf_counter() - t0) * 1000
        print("GEM 候选 (%.2fms):" % dt)
        for c in cands[:6]:
            print("   %-24s 走向=%6.1f° 距震中=%6.1fkm 概率=%.2f %s" % (
                str(c["name"])[:24], c["strike"], c["distance_km"], c["prob"], c["slip_type"]))
        st = ie._weighted_strike(cands) if cands else None
        if st is not None:
            ok = ev["strike_ok"][0] <= st <= ev["strike_ok"][1]
            failed += 0 if ok else 1
            print("加权走向 = %.1f° (期望 %.0f~%.0f) -> %s" % (
                st, ev["strike_ok"][0], ev["strike_ok"][1], "PASS" if ok else "FAIL"))
        else:
            failed += 1
            print("加权走向 = 无候选 -> FAIL")
        print()
        print("%-14s %8s %9s %-10s %8s %-6s %s" % (
            "城市", "计算I", "R_rup", "模型", "观测", "结果", "备注"))
        for cname, clat, clng, vs, obs in ev["cities"]:
            r = ie.estimate_intensity(ev["mag"], ev["lat"], ev["lng"], ev["depth"],
                                      clat, clng, vs30=vs)
            I = r["intensity"]
            if I < obs[0] - 1.5 or I > obs[1] + 2.0:
                ok = False
                failed += 1
                tag = "FAIL"
            elif I < obs[0] - 0.8 or I > obs[1] + 1.0:
                ok = False
                warned += 1
                tag = "WARN"
            else:
                ok = True
                tag = "PASS"
            print("%-14s %8.2f %9.1f %-10s %6.1f~%.1f %-6s %s" % (
                cname, I, r["r_used_km"], r["source_model"], obs[0], obs[1], tag,
                ("断层:" + str(r["fault_name"]))[:34] if r["fault_name"] else r["source_model"]))
        print()
    print("=" * 78)
    print("校验汇总: FAIL=%d WARN=%d" % (failed, warned))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
