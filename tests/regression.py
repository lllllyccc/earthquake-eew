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
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie


CASES = [
    # (名称, mag, eq_lat, eq_lng, depth, t_lat, t_lng, vs30, 期望区间, 期望模型子串, 说明)
    ("墨江M4.9->攀枝花", 4.9, 23.193, 101.443, 0, 26.57, 101.71, 500,
     (0.0, 0.05), "point", "远场M4.9应无感(外部平台口径)"),
    ("漾濞M6.4@8.6km", 6.4, 25.67, 99.87, 10, 25.67 + 8.6 / 111.0, 99.87, 500,
     (8.0, 10.0), "line", "官方仪器烈度8.4(连续权重后偏保守)"),
    ("汶川M8.0->北川(包络)", 8.0, 31.0, 103.4, 14, 31.82, 104.46, 600,
     (7.8, 10.5), "line", "包络2L后沿破裂带烈度显著提升"),
    ("汶川M8.0->成都", 8.0, 31.0, 103.4, 14, 30.57, 104.07, 253,
     (5.5, 7.8), "line", "实际宏观烈度VII"),
    ("汶川M8.0->攀枝花", 8.0, 31.0, 103.4, 14, 26.57, 101.71, 445,
     (1.5, 5.0), "line", "远场但包络略有抬升"),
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

    # ---- 震源几何优化（GEM断层库 / 概率加权 / κ(M) / 本地化破裂长度 / 机制解） ----
    # 1) GEM 候选：汶川应命中龙门山系断层且概率归一
    cands = ie.candidates_for(31.0, 103.4, mag=8.0)
    ok_g = len(cands) >= 2 and abs(sum(c["prob"] for c in cands) - 1.0) < 1e-6
    failed += 0 if ok_g else 1
    print("GEM 断层候选: n=%d 概率和=%.3f -> %s" % (len(cands), sum(c["prob"] for c in cands), "PASS" if ok_g else "FAIL"))

    # 2) κ(M)：下限 2.0，M>=8.5 后 2.5，单调过渡
    k60, k70, k85, k90 = ie.envelope_factor(6.0), ie.envelope_factor(7.0), ie.envelope_factor(8.5), ie.envelope_factor(9.0)
    ok_k = abs(k60 - 2.0) < 1e-9 and abs(k85 - 2.5) < 1e-9 and k70 < k85 and abs(k90 - 2.5) < 1e-9
    failed += 0 if ok_k else 1
    print("包络系数 κ(M): 6.0=%.3f 7.0=%.3f 8.5=%.3f 9.0=%.3f -> %s" % (k60, k70, k85, k90, "PASS" if ok_k else "FAIL"))

    # 3) 破裂长度本地化（Wells-Coppersmith 分类型 RLD，地下破裂长度；M8 封顶 400）
    l_ss = ie.rupture_length_km(8.0, "Sinistral")
    l_rv = ie.rupture_length_km(8.0, "Reverse")
    l_df = ie.rupture_length_km(8.0)
    l_ss7 = ie.rupture_length_km(7.0, "Sinistral")
    l_rv7 = ie.rupture_length_km(7.0, "Reverse")
    l_nm7 = ie.rupture_length_km(7.0, "Normal")
    ok_l = 250 <= l_ss <= 285 and 125 <= l_rv <= 160 and 215 <= l_df <= 255
    ok_l7 = 55 <= l_ss7 <= 75 and 35 <= l_rv7 <= 55 and 180 <= l_nm7 <= 280
    failed += 0 if (ok_l and ok_l7) else 1
    print("破裂长度本地化(RLD): 走滑M8=%.0f 逆冲M8=%.0f 全类型M8=%.0f | M7 ss=%.0f rv=%.0f nm=%.0f -> %s" % (
        l_ss, l_rv, l_df, l_ss7, l_rv7, l_nm7, "PASS" if (ok_l and ok_l7) else "FAIL"))

    # 4) 机制解延迟更新匹配（50km / 10min / 0.5级）
    ie.register_focal_mechanism(31.0, 103.4, time.time() - 120, 8.0, 60.0, dip=50.0,
                                rake=120.0, event_id="reg_test_mech", name="USGS机制解测试")
    ok_m1 = ie.match_focal_mechanism(31.1, 103.5, time.time() - 100, 8.1) is not None
    ok_m2 = ie.match_focal_mechanism(33.0, 106.0, time.time() - 100, 8.1) is None   # 距离 > 50km
    ok_m3 = ie.match_focal_mechanism(31.1, 103.5, time.time() - 3600, 8.1) is None  # 时间 > 10min
    ok_m4 = ie.match_focal_mechanism(31.1, 103.5, time.time() - 100, 7.0) is None   # 震级差 > 0.5
    ok_m = ok_m1 and ok_m2 and ok_m3 and ok_m4
    failed += 0 if ok_m else 1
    print("机制解匹配(50km/10min/0.5级): 命中=%s 距离拒=%s 时间拒=%s 震级拒=%s -> %s" % (
        ok_m1, ok_m2, ok_m3, ok_m4, "PASS" if ok_m else "FAIL"))

    # 5) 机制解命中后高权重融合（不再唯一覆盖），走向为 GEM 与机制解加权混合
    r = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600, event_time=time.time() - 120)
    cands = r.get("fault_candidates") or []
    ok_o = r["mechanism_used"] and 40.0 <= (r["strike"] or 0) <= 62.0 and \
           len(cands) >= 2 and any(c.get("is_override") for c in cands) and \
           any(not c.get("is_override") for c in cands) and \
           r.get("source_conflict") is False
    failed += 0 if ok_o else 1
    print("机制解融合: strike=%.1f mech=%s 候选=%d 冲突=%s -> %s" % (
        r["strike"], r["mechanism_used"], len(cands), r.get("source_conflict"),
        "PASS" if ok_o else "FAIL"))

    # 5b) 机制解与 GEM 走向冲突检测（|Δstrike|>30° 标记 source_conflict）
    ie.register_focal_mechanism(37.174, 37.032, time.time() - 120, 7.8, 150.0,
                                dip=70.0, rake=0.0, event_id="reg_test_mech_tr",
                                name="USGS机制解测试TR")
    r = ie.estimate_intensity(7.8, 37.174, 37.032, 10, 36.219, 36.163,
                              vs30=400, event_time=time.time() - 120)
    ok_conf = r.get("source_conflict") is True and r["mechanism_used"]
    failed += 0 if ok_conf else 1
    print("机制解冲突标记: strike=%.1f conflict=%s -> %s" % (
        r["strike"], r.get("source_conflict"), "PASS" if ok_conf else "FAIL"))

    # 6) 无断层命中区（远海）应走方位椭圆/径向兜底
    r = ie.estimate_intensity(7.3, 32.0, 140.0, 300, 34.0, 141.0, vs30=500)
    ok_a = r["source_model"] in ("line_radial", "line_azimuth")
    failed += 0 if ok_a else 1
    print("方位椭圆/径向兜底: src=%s -> %s" % (r["source_model"], "PASS" if ok_a else "FAIL"))

    # ---- 远场 PGV 双判据 / 多源σ / 概率烈度 / 降级标记 ----
    # 7) 远场截断要求 PGA 与 PGV 同时低于阈值（临时把 PGV 阈值调为 0 验证判据参与）
    r0 = ie.estimate_intensity(4.9, 23.193, 101.443, 0, 26.57, 101.71, vs30=500)
    old_pgv_floor = ie.PGV_FLOOR_CM_S
    ie.PGV_FLOOR_CM_S = 0.0
    r1 = ie.estimate_intensity(4.9, 23.193, 101.443, 0, 26.57, 101.71, vs30=500)
    ie.PGV_FLOOR_CM_S = old_pgv_floor
    ok_pgv = r0["truncated"] and not r1["truncated"] and r0["intensity"] == 0.0
    failed += 0 if ok_pgv else 1
    print("远场PGV双判据: PGV阈值0.2截断=%s PGV阈值0不截断=%s -> %s" % (
        r0["truncated"], r1["truncated"], "PASS" if ok_pgv else "FAIL"))

    # 8) 多源 σ 合成：>= 分区 σ，含 M/距离/场地/震源分量，且有上限
    r = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)
    comps = r["sigma_components"]
    ok_sig = (r["sigma"] >= comps["att"] and r["sigma"] <= 1.5 and
              all(k in comps for k in ("att", "mag", "dist", "site", "source", "extra")) and
              comps["mag"] > 0 and comps["dist"] > 0)
    failed += 0 if ok_sig else 1
    print("多源σ合成: sigma=%.3f comps=%s -> %s" % (
        r["sigma"], {k: comps[k] for k in ("att", "mag", "dist", "site", "source", "extra")},
        "PASS" if ok_sig else "FAIL"))

    # 8b) PGV 独立场地放大（软土 PGV 放大 > PGA；可配置关闭）
    ok_pgv_amp = abs(ie.site_factor_pgv(180) - 1.8) < 0.02 and \
                 abs(ie.site_factor_pgv(1500) - 0.85) < 0.02 and \
                 ie.site_factor_pgv(360) > ie.site_factor(360)
    r = ie.estimate_intensity(7.8, 37.174, 37.032, 10, 36.219, 36.163,
                              vs30=360, event_time=1675635455)
    ok_amp_fields = abs(r["amp_pgv"] - 1.30) < 0.02 and abs(r["amp_pga"] - 1.20) < 0.02
    failed += 0 if (ok_pgv_amp and ok_amp_fields) else 1
    print("PGV独立场地放大: Fpgv(180)=%.2f Fpgv(360)=%.2f amp_pga=%.2f amp_pgv=%.2f -> %s" % (
        ie.site_factor_pgv(180), ie.site_factor_pgv(360),
        r["amp_pga"], r["amp_pgv"], "PASS" if (ok_pgv_amp and ok_amp_fields) else "FAIL"))

    # 8c) GEM 多候选地震动加权 + σ_source 候选离散度
    r = ie.estimate_intensity(7.8, 37.174, 37.032, 10, 36.219, 36.163,
                              vs30=400, event_time=1675635455)
    n_cand = len(r.get("fault_candidates") or [])
    ok_cand = n_cand >= 2 and r["sigma_source_candidates"] > 0.0 and \
              r["sigma_components"]["source"] >= 0.2 and r["source_model"] == "line"
    failed += 0 if ok_cand else 1
    print("候选地震动加权: 候选%d σsrc_cand=%.3f σsource=%.3f -> %s" % (
        n_cand, r["sigma_source_candidates"], r["sigma_components"]["source"],
        "PASS" if ok_cand else "FAIL"))

    # 8d) σ_M/σ_R 动态化（报次越早越大；深源/远场附加）
    kw = dict(mag=8.0, eq_lat=31.0, eq_lng=103.4, depth=14,
              target_lat=31.82, target_lng=104.46, vs30=600, event_time=1210576081)
    r_e1 = ie.estimate_intensity(report_no=1, **kw)
    r_e4 = ie.estimate_intensity(report_no=4, **kw)
    r_fn = ie.estimate_intensity(report_no=4, is_final=True, **kw)
    ok_sm = abs(r_e1["sigma_m"] - 0.35) < 1e-9 and abs(r_e4["sigma_m"] - 0.15) < 1e-9 \
            and abs(r_fn["sigma_m"] - 0.10) < 1e-9
    r_dp = ie.estimate_intensity(7.3, 32.0, 140.0, 300, 34.0, 141.0, vs30=500, report_no=2)
    ok_sr = r_dp["sigma_r"] >= 25.0  # 15 + 深源附加 10
    failed += 0 if (ok_sm and ok_sr) else 1
    print("σ动态化: σM(1报)=%.2f σM(4报)=%.2f σM(最终)=%.2f σR(深源)=%.0f -> %s" % (
        r_e1["sigma_m"], r_e4["sigma_m"], r_fn["sigma_m"], r_dp["sigma_r"],
        "PASS" if (ok_sm and ok_sr) else "FAIL"))

    # 8e) PGV 区域分段修正（日本远场上调；中国/深源不上调）
    r_jp = ie.estimate_intensity(9.0, 38.297, 142.373, 24, 35.676, 139.650, vs30=300)
    r_cn = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 26.57, 101.71, vs30=445,
                                 event_time=1210576081)
    # 区域 GMPE 开启时：JP 的 PGV 分段修正由区域拟合吸收（互斥=0）；
    # 关闭区域拟合后分段修正恢复 >0（契约双向验证，防双重补偿回归）
    r_dp = ie.estimate_intensity(7.3, 32.0, 140.0, 300, 34.0, 141.0, vs30=500)
    ok_pgvcorr = r_jp["region"] == "JP" and r_jp["pgv_correction"] == 0.0 and \
                 r_cn["region"] == "CN" and abs(r_cn["pgv_correction"]) > 0.0 and \
                 r_dp["pgv_correction"] == 0.0
    saved_flag = ie.GMPE_REGIONAL_ENABLED
    try:
        ie.GMPE_REGIONAL_ENABLED = False
        ie._gmpe_regional = None
        r_jp_off = ie.estimate_intensity(6.5, 35.68, 142.75, 24, 35.676, 139.650, vs30=300)
    finally:
        ie.GMPE_REGIONAL_ENABLED = saved_flag
        ie._gmpe_regional = None
    ok_pgvcorr = ok_pgvcorr and r_jp_off["pgv_correction"] > 0.0
    failed += 0 if ok_pgvcorr else 1
    print("PGV区域修正(含区域互斥): JPδ=%.2f(区域拟合开启时归零,关闭=%.2f) CNδ=%.2f 深源δ=%.2f -> %s" % (
        r_jp["pgv_correction"], r_jp_off["pgv_correction"], r_cn["pgv_correction"],
        r_dp["pgv_correction"], "PASS" if ok_pgvcorr else "FAIL"))

    # 8h) 事件级 PGV 修正（影子模式：早期台站标定 → 同事件后续点生效）
    ie.clear_event_pgv_bias()
    r0 = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 26.57, 101.71, vs30=445,
                               event_time=1210576081, event_key=None)
    ie.register_event_pgv_bias("reg_ev_bias", 0.3)
    r1 = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 26.57, 101.71, vs30=445,
                               event_time=1210576081, event_key="reg_ev_bias")
    ie.clear_event_pgv_bias()
    ok_evb = abs(r1["pgv_bias_event"] - 0.3) < 1e-9 and \
             r1["pgv_cm_s"] > r0["pgv_cm_s"] * 1.9 and r1["intensity"] >= r0["intensity"]
    failed += 0 if ok_evb else 1
    print("事件级PGV修正: bias=%.2f PGV %.2f->%.2f I %.2f->%.2f -> %s" % (
        r1["pgv_bias_event"], r0["pgv_cm_s"], r1["pgv_cm_s"],
        r0["intensity"], r1["intensity"], "PASS" if ok_evb else "FAIL"))

    # 8f) 近场饱和模式消融：tanh 连续饱和 ≤ clamp 硬截断
    _old_sat = ie.PGA_SAT_MODE
    ie.PGA_SAT_MODE = "tanh"
    r_t = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600,
                                event_time=1210576081)
    ie.PGA_SAT_MODE = _old_sat
    r_c = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600,
                                event_time=1210576081)
    ok_sat = r_t["pga_cm_s2"] <= r_c["pga_cm_s2"] + 1e-6 and \
             r_t["intensity"] <= r_c["intensity"] + 0.01
    failed += 0 if ok_sat else 1
    print("饱和模式消融: clamp PGA=%.1f I=%.2f | tanh PGA=%.1f I=%.2f -> %s" % (
        r_c["pga_cm_s2"], r_c["intensity"], r_t["pga_cm_s2"], r_t["intensity"],
        "PASS" if ok_sat else "FAIL"))

    # 8g) σ_att 由 PGA/PGV 对数 σ 传播（方案 B，可配置）
    _old_att = ie.SIGMA_ATT_MODE
    ie.SIGMA_ATT_MODE = "lgprop"
    r_lg = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600,
                                 event_time=1210576081)
    ie.SIGMA_ATT_MODE = _old_att
    ok_att = r_lg["sigma_components"]["att"] >= 0.80 and \
             r_lg["sigma"] >= r_lg["sigma_components"]["att"]
    failed += 0 if ok_att else 1
    print("σ_att传播: att=%.3f sigma=%.3f (lgprop) -> %s" % (
        r_lg["sigma_components"]["att"], r_lg["sigma"], "PASS" if ok_att else "FAIL"))

    # 9) 概率烈度输出
    p_ok = abs(ie.exceed_prob(6.0, 0.6, 6.0) - 0.5) < 0.02 and \
           abs(ie.exceed_prob(6.3, 0.6, 6.0) - 0.6915) < 0.02
    r = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)
    p_ok = p_ok and 0.9 <= r["p_ge_6"] <= 1.0 and 0 <= r["p_ge_7"] <= 1.0
    failed += 0 if p_ok else 1
    print("概率烈度: P(I=6,σ=.6,≥6)=%.3f 汶川P6=%.3f P7=%.3f -> %s" % (
        ie.exceed_prob(6.0, 0.6, 6.0), r["p_ge_6"], r["p_ge_7"], "PASS" if p_ok else "FAIL"))

    # 9b) 远场有感概率 P(I>=3/4/5) 与烈度合成控制标志
    # 显式传事件时间，避免命中前段测试注册的汶川机制解（60°）
    r_far = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 26.57, 101.71, vs30=445,
                                  event_time=1210576081)
    p_chain = r_far["p_ge_3"] >= r_far["p_ge_4"] >= r_far["p_ge_5"] >= r_far["p_ge_6"] >= r_far["p_ge_7"]
    ctrl_ok = r_far.get("intensity_control") in (
        "PGA_control", "PGV_control", "mixed", "weakly_mixed", "inconsistent")
    ok_far = p_chain and ctrl_ok and r_far["p_ge_5"] <= 0.36 and r_far["p_ge_3"] > 0.5
    failed += 0 if ok_far else 1
    print("远场有感概率/控制标志: P3=%.2f P4=%.2f P5=%.2f ctrl=%s -> %s" % (
        r_far["p_ge_3"], r_far["p_ge_4"], r_far["p_ge_5"],
        r_far["intensity_control"], "PASS" if ok_far else "FAIL"))

    # 10) 降级标记：无断层+Vs30 缺失时应有 degraded 标记
    r = ie.estimate_intensity(7.3, 32.0, 140.0, 300, 34.0, 141.0)
    deg = r.get("degraded") or []
    ok_deg = any("source_" in str(d) for d in deg) and "vs30_fallback" in deg
    failed += 0 if ok_deg else 1
    print("降级标记: degraded=%s -> %s" % (deg, "PASS" if ok_deg else "FAIL"))

    # ---- 实测台站 PGA/PGV 对照库（station_obs） ----
    try:
        import station_obs as so
        db = so.load_db()
        ok_db = len(db.get("events", [])) >= 5 and len(db.get("records", [])) >= 10
        failed += 0 if ok_db else 1
        print("台站对照库: 事件%d 台站%d 记录%d -> %s" % (
            len(db.get("events", [])), len(db.get("stations", [])),
            len(db.get("records", [])), "PASS" if ok_db else "FAIL"))

        rows = so.compare_event("wenchuan2008")
        r0 = rows[0]
        ok_cmp = len(rows) >= 2 and r0["pred"]["pga_cm_s2"] > 0 and \
                 r0["residuals"].get("lg_pga") is not None
        failed += 0 if ok_cmp else 1
        print("台站对比(汶川): %d条 首条ΔlgPGA=%+.3f 预测I=%.2f -> %s" % (
            len(rows), r0["residuals"]["lg_pga"], r0["pred"]["intensity"],
            "PASS" if ok_cmp else "FAIL"))

        st = so.residual_stats(rows, "intensity")
        ok_stats = st["n"] >= 2 and st["rmse"] > 0
        failed += 0 if ok_stats else 1
        print("残差统计: ΔI bias=%+.3f rmse=%.3f n=%d -> %s" % (
            st["bias"], st["rmse"], st["n"], "PASS" if ok_stats else "FAIL"))

        # 预测快照追加（临时文件）
        tmp_snap = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "_test_snap.jsonl")
        so.append_prediction_snapshot("reg_test", 31.0, 103.4, 6.0, 10,
                                      [{"strategy": "x", "local_intensity": 5.0}], path=tmp_snap)
        ok_snap = os.path.exists(tmp_snap) and len(open(tmp_snap, encoding="utf-8").read().strip()) > 0
        if os.path.exists(tmp_snap):
            os.remove(tmp_snap)
        failed += 0 if ok_snap else 1
        print("预测快照追加: %s -> %s" % (tmp_snap, "PASS" if ok_snap else "FAIL"))
    except Exception as e:
        failed += 1
        print("台站对照库冒烟: FAIL (%s)" % e)

    # ---- 学术模式：去除产品层控制，尽量反映真实学术烈度 ----
    rp = ie.estimate_intensity(5.1, 28.56, 104.68, 5, 26.5509, 101.7467)
    ra = ie.estimate_intensity(5.1, 28.56, 104.68, 5, 26.5509, 101.7467, academic=True)
    ok_ac = (rp["intensity"] == 0.0 and rp["truncated"] and
             ra["intensity"] == 1.0 and ra["truncated"] and
             ra["pga_cm_s2"] > 0 and abs(ra["intensity_academic"] - 1.0) < 1e-9 and
             ra["academic"] and rp["academic"] is False)
    failed += 0 if ok_ac else 1
    print("学术模式(远场M5.1@364km): 产品I=%.2f 学术I=%.2f PGA_acad=%.3f tr=%s -> %s" % (
        rp["intensity"], ra["intensity"], ra["pga_academic"], ra["truncated"],
        "PASS" if ok_ac else "FAIL"))

    rp2 = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600)
    ra2 = ie.estimate_intensity(8.0, 31.0, 103.4, 14, 31.82, 104.46, vs30=600, academic=True)
    ok_ac2 = ra2["intensity"] < rp2["intensity"] and 7.0 <= ra2["intensity"] <= 8.4
    failed += 0 if ok_ac2 else 1
    print("学术模式(汶川北川,去除最坏候选抬升): 产品I=%.2f 学术I=%.2f -> %s" % (
        rp2["intensity"], ra2["intensity"], "PASS" if ok_ac2 else "FAIL"))

    # ---- D1-D5：高优先级修复守护 ----
    # D4) 方向性默认关闭：F_dir=1
    f_dir, s_dir = ie.directionality_factor(0.0, 0.0, 8.0)
    ok_dir = (ie.DIRECTIONALITY_ENABLED is False) and f_dir == 1.0 and s_dir == 0.0
    failed += 0 if ok_dir else 1
    print("方向性默认关闭: enabled=%s F_dir=%.2f -> %s" % (
        ie.DIRECTIONALITY_ENABLED, f_dir, "PASS" if ok_dir else "FAIL"))

    # D2) 远场感知淡出连续：沿径向步进 |ΔI| 小，不再在 floor 半径处跳变
    prev, max_jump = None, 0.0
    for dkm in range(150, 520, 10):
        ri = ie.estimate_intensity(4.9, 23.193, 101.443, 0, 26.57 + dkm / 111.0, 101.71,
                                  vs30=500)["intensity"]
        if prev is not None:
            max_jump = max(max_jump, abs(ri - prev))
        prev = ri
    ok_cont = max_jump < 0.5
    failed += 0 if ok_cont else 1
    print("远场淡出连续: max|ΔI|=%.3f/10km -> %s" % (max_jump, "PASS" if ok_cont else "FAIL"))

    # D2) truncated 仅诊断：置零后 I 不再被强制清零（pga 非零）
    r_tr = ie.estimate_intensity(5.1, 28.56, 104.68, 5, 26.5509, 101.7467)
    ok_tr = r_tr["truncated"] is True and r_tr["pga_cm_s2"] > 0
    failed += 0 if ok_tr else 1
    print("truncated诊断化: tr=%s pga=%.4f I=%.2f -> %s" % (
        r_tr["truncated"], r_tr["pga_cm_s2"], r_tr["intensity"],
        "PASS" if ok_tr else "FAIL"))

    # D1) 衰减按震中分区：震中在新疆区、目标在中强区，zone 输出应为震中分区
    r_xj = ie.estimate_intensity(6.5, 40.0, 85.0, 10, 32.0, 110.0, vs30=500)
    ok_z = r_xj["zone"] == ie.ZONE_XINJIANG
    failed += 0 if ok_z else 1
    print("分区按震中: 震中新疆→zone=%s -> %s" % (r_xj["zone"], "PASS" if ok_z else "FAIL"))

    # D5) 网格 vs 单点一致（剪枝边缘采样）
    if ie._HAS_NUMPY:
        try:
            g, meta = ie.grid_intensity(6.0, 30.0, 103.0, 12, 30.5, 103.0, 33.5, 103.0,
                                        res_km=10.0)
            diffs = []
            n = 0
            for row in range(g.shape[0]):
                for col in range(g.shape[1]):
                    tlat = meta["lats"][row]
                    tlng = meta["lngs"][col]
                    sp = ie.estimate_intensity(6.0, 30.0, 103.0, 12, tlat, tlng)["intensity"]
                    gv = float(g[row, col])
                    if sp > 0.0 or gv > 0.0:
                        diffs.append(abs(sp - gv))
                        n += 1
            ok_grid = n > 0 and (max(diffs) if diffs else 0) <= 0.35
            failed += 0 if ok_grid else 1
            print("网格/单点一致: n=%d max|ΔI|=%.3f -> %s" % (
                n, max(diffs) if diffs else -1, "PASS" if ok_grid else "FAIL"))
        except Exception as e:
            failed += 1
            print("网格/单点一致: FAIL (%s)" % e)
    else:
        print("网格/单点一致: SKIP (无 numpy)")

    # ---- A0b 算法债守护 ----
    try:
        import numpy as _np
        d0 = ie._dist_to_segment_vec(_np.array([31.0]), _np.array([103.0]),
                                    31.0, 103.0, 0.0, 0.0)
        ok_zseg = bool(_np.isfinite(d0).all())
    except Exception:
        ok_zseg = False
    failed += 0 if ok_zseg else 1
    print("零长线段距离: finite=%s -> %s" % (ok_zseg, "PASS" if ok_zseg else "FAIL"))

    pts = [(30.0, 100.0 + i * 0.5) for i in range(20)]
    clip = ie._clip_trace_to_envelope(pts, 30.0, 105.0, 100.0)
    r_full, _ = ie._pt_to_polyline_km(30.0, 100.0, pts, 30.0, 105.0)
    r_clip, _ = ie._pt_to_polyline_km(30.0, 100.0, clip, 30.0, 105.0)
    ok_clip = len(clip) < len(pts) and r_clip > 50.0 and r_clip > r_full
    failed += 0 if ok_clip else 1
    print("迹线按包络截断: n=%d->%d R %.0f->%.0f -> %s" % (
        len(pts), len(clip), r_full, r_clip, "PASS" if ok_clip else "FAIL"))

    print("\n%s" % ("全部通过" if failed == 0 else "存在 %d 项失败" % failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
