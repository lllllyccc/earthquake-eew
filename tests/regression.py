#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
烈度引擎历史事件回归测试

覆盖：点源/线源/包络/深源修正/连续权重。每个用例显式指定 Vs30，保证本地与
服务器结果一致（Vs30 网格路径另外做冒烟检查）。

运行:  python tests/regression.py   （建议部署后也执行一次）
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie


CASES = [
    # (名称, mag, eq_lat, eq_lng, depth, t_lat, t_lng, vs30, 期望区间, 期望模型子串, 说明)
    ("墨江M4.9->攀枝花", 4.9, 23.193, 101.443, 0, 26.57, 101.71, 500,
     (0.0, 0.05), "point", "远场M4.9应无感(外部平台口径)"),
    ("漾濞M6.4@8.6km", 6.4, 25.67, 99.87, 10, 25.67 + 8.6 / 111.0, 99.87, 500,
     (8.0, 10.0), "line", "官方仪器烈度8.4(连续权重后偏保守)"),
    ("汶川M8.0->北川(包络)", 8.0, 31.0, 103.4, 14, 31.82, 104.46, 600,
     (8.0, 10.5), "line", "包络2L后沿破裂带烈度显著提升"),
    ("汶川M8.0->成都", 8.0, 31.0, 103.4, 14, 30.57, 104.07, 253,
     (5.5, 7.8), "line", "实际宏观烈度VII"),
    ("汶川M8.0->攀枝花", 8.0, 31.0, 103.4, 14, 26.57, 101.71, 445,
     (1.5, 4.5), "line", "远场但包络略有抬升"),
    ("深源M7.3@300km", 7.3, 32.0, 140.0, 300, 34.0, 141.0, 500,
     (0.0, 3.5), "line", "深源修正: 衰减用震源距, 烈度压低"),
]


def main():
    failed = 0
    print("%-22s %8s %8s %10s %-6s %s" % ("用例", "实际", "期望", "模型", "结果", "说明"))
    for name, mag, elat, elng, dep, tlat, tlng, vs, exp, model, note in CASES:
        r = ie.estimate_intensity(mag, elat, elng, dep, tlat, tlng, vs30=vs)
        ok = exp[0] <= r["intensity"] <= exp[1] and model in r["source_model"]
        if not ok:
            failed += 1
        print("%-22s %8.2f %8s %10s %-6s %s" % (
            name, r["intensity"], "%s~%s" % exp, r["source_model"],
            "PASS" if ok else "FAIL", note))

    # smoothstep 权重端点与中间值
    w0, w1, wm = ie._source_weight(6.0), ie._source_weight(7.5), ie._source_weight(6.5)
    ok_w = abs(w0) < 1e-9 and abs(w1 - 1.0) < 1e-9 and 0.2 <= wm <= 0.35
    failed += 0 if ok_w else 1
    print("smoothstep 权重: w(6.0)=%.3f w(7.5)=%.3f w(6.5)=%.3f -> %s" % (
        w0, w1, wm, "PASS" if ok_w else "FAIL"))

    # 连续权重无跳变：M6.9→7.1 同点位烈度变化应平滑（<1 度）
    i69 = ie.estimate_intensity(6.9, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)["intensity"]
    i71 = ie.estimate_intensity(7.1, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)["intensity"]
    ok_c = abs(i71 - i69) < 1.0
    failed += 0 if ok_c else 1
    print("连续性检查: I(6.9)=%.2f I(7.1)=%.2f Δ=%.2f -> %s" % (i69, i71, i71 - i69, "PASS" if ok_c else "FAIL"))

    # σ/不确定性字段存在
    r = ie.estimate_intensity(6.4, 25.67, 99.87, 10, 25.67, 99.87, vs30=500)
    ok_s = r.get("sigma", 0) > 0 and len(r.get("intensity_range", [])) == 2
    failed += 0 if ok_s else 1
    print("σ 输出: sigma=%.3f range=%s -> %s" % (r.get("sigma", 0), r.get("intensity_range"), "PASS" if ok_s else "FAIL"))

    # 真实数据路径冒烟（Vs30 网格存在与否都不应报错）
    try:
        ie.estimate_intensity(4.9, 23.193, 101.443, 0, 26.57, 101.71)
        print("Vs30 网格冒烟: PASS")
    except Exception as e:
        failed += 1
        print("Vs30 网格冒烟: FAIL (%s)" % e)

    # Vs30 分级回退与 vs30_source
    v, src = ie.vs30_at_detailed(26.57, 101.71)
    ok_vs = v > 0 and src in ("local_borehole", "global_model", "geomorphology_proxy", "default_fallback")
    failed += 0 if ok_vs else 1
    print("Vs30 分级回退: %.0f (%s) -> %s" % (v, src, "PASS" if ok_vs else "FAIL"))

    # 深源连续过渡：59km 与 61km 之间不应突变
    i59 = ie.estimate_intensity(7.0, 30.0, 130.0, 59, 31.0, 130.5, vs30=500)["intensity"]
    i61 = ie.estimate_intensity(7.0, 30.0, 130.0, 61, 31.0, 130.5, vs30=500)["intensity"]
    ok_d = abs(i61 - i59) < 0.5
    failed += 0 if ok_d else 1
    print("深源连续过渡: h59=%.2f h61=%.2f Δ=%.3f -> %s" % (i59, i61, i61 - i59, "PASS" if ok_d else "FAIL"))

    # 震级抖动控制
    checks = [
        (ie.jitter_accept(5.0, 5.05, 5, False)[0], False, "小抖动抑制"),
        (ie.jitter_accept(5.0, 5.30, 5, False)[0], True, "上修采用"),
        (ie.jitter_accept(5.0, 4.60, 5, False)[0], True, "下调确认采用"),
        (ie.jitter_accept(5.0, 5.10, 2, False)[0], True, "早期报采用"),
        (ie.jitter_accept(5.0, 5.05, 5, True)[0], True, "最终报采用"),
    ]
    ok_j = all(got == exp for got, exp, _ in checks)
    failed += 0 if ok_j else 1
    print("震级抖动控制: %s (%s)" % ("PASS" if ok_j else "FAIL", "、".join(n for _, _, n in checks)))

    # 计算链路日志字段
    r = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)
    ok_c = "chain" in r and "vs30_source" in r and "zone_blend" in r
    failed += 0 if ok_c else 1
    print("链路日志字段: %s" % ("PASS" if ok_c else "FAIL"))

    print("\n%s" % ("全部通过" if failed == 0 else "存在 %d 项失败" % failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
