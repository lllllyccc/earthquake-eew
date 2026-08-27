#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""source_fusion 单元测试矩阵（纯逻辑，无网络依赖）。

运行:  python tests/test_source_fusion.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from source_fusion import SourceClusterManager, _epi_dist_km

failed = 0


def check(name, ok, detail=""):
    global failed
    if not ok:
        failed += 1
    print("%-40s %s %s" % (name, "PASS" if ok else "FAIL", detail))


def new_mgr(**kw):
    return SourceClusterManager(**kw)


def main():
    # 1) 双源时空相近 → 同簇；两源分歧时保持高值等待第三方/目录仲裁（宁过勿漏）
    m = new_mgr()
    r1 = m.ingest("cq_eew", "A1", 28.33, 104.98, 5.4, 3, ts=1000.0)
    r2 = m.ingest("cenc_eew", "", 28.35, 105.00, 4.7, 5, ts=1005.0)
    check("双源归同簇", (not r2["new"]) and r1["key"] == r2["key"], r2["key"])
    check("双源分歧保持高值5.4", abs(r2["mag"] - 5.4) < 1e-9, "%.3f" % r2["mag"])
    check("下调被拦截(单源支持)", r2["action"] == "kept_high", r2["action"])

    # 2) 三源奇数 → 精确中位数；其中两源支持低值 → 放行下调
    r3 = m.ingest("sc_eew", "", 28.32, 104.97, 4.8, 4, ts=1006.0)
    # {5.4, 4.7, 4.8} 中位数 = 4.8
    check("三源中位数=4.8", abs(r3["mag"] - 4.8) < 1e-9, "%.3f" % r3["mag"])
    check("多源支持下调", r3["action"] == "lowered", r3["action"])
    check("报次计数", r3["reports"] == 3, str(r3["reports"]))

    # 3) 距离超窗（>30km）→ 新簇
    m2 = new_mgr()
    a = m2.ingest("eew", "B1", 30.0, 103.0, 5.0, 10, ts=2000.0)
    b = m2.ingest("eew", "B2", 30.6, 103.0, 5.0, 10, ts=2001.0)
    check("距离>30km 不归并", a["key"] != b["key"])

    # 4) 时间超窗（>120s）两个检测源 → 新簇
    c_ = m2.ingest("eew", "B3", 30.01, 103.01, 5.2, 10, ts=2600.0)
    check("检测窗120s外不归并", c_["key"] not in (a["key"],), c_["key"])

    # 5) 目录源长窗口：+520s 的 eqlist 修订可归并并放行下调（长宁场景）
    m3 = new_mgr()
    x1 = m3.ingest("cq_eew", "CQ1", 28.33, 104.98, 5.4, 3, ts=10000.0)
    t_late = 10000.0 + 520.0
    x2 = m3.ingest("cenc_eqlist", "EQ9", 28.33, 104.98, 4.7, 5, ts=t_late, is_catalog=True)
    check("目录+520s 仍归并", x2["key"] == x1["key"], x2["key"])
    check("目录成员放行下调", x2["action"] == "lowered", "%s -> %.2f" % (x2["action"], x2["mag"]))
    check("下调到位(M4.7)", abs(x2["mag"] - 4.7) < 1e-9)

    # 6) 目录窗口边界：超出 catalog_join_time_s 也不归并
    m4 = new_mgr(catalog_join_time_s=900.0)
    y1 = m4.ingest("eew", "D1", 31.0, 103.4, 6.0, 14, ts=30000.0)
    y2 = m4.ingest("cenc_eqlist", "D2", 31.0, 103.4, 6.5, 14, ts=30000.0 + 901.0,
                   is_catalog=True)
    check("目录超窗同样拒绝", y2["new"] and y2["key"] != y1["key"])

    # 7) 同源自修正在未满足条件下拉低被拦、但该源最新值已覆盖（后续目录/第二源到来即时生效）
    m5 = new_mgr()
    z1 = m5.ingest("jma_eew", "E1", 36.0, 140.0, 5.8, 30, ts=40000.0)
    z2 = m5.ingest("jma_eew", "E1", 36.0, 140.0, 5.2, 30, ts=40060.0)
    check("单源自降被拦保持高值", z2["action"] == "kept_high" and abs(z2["mag"] - 5.8) < 1e-9)
    z3 = m5.ingest("p2pquake", "", 36.01, 139.99, 5.3, 28, ts=40120.0)
    # {5.2(jma最新), 5.3(p2p)} 中位=5.25, 两源均<=5.25 → 支持>=2 放行
    check("第二源到来后放行下调", z3["action"] == "lowered" and abs(z3["mag"] - 5.25) < 1e-9,
          "%.2f %s" % (z3["mag"], z3["action"]))
    check("jma 源最新值已覆盖为5.2",
          abs(m5.snapshot()[z1["key"]]["sources"]["jma_eew"]["mag"] - 5.2) < 1e-9)

    # 8) 上调立即采用
    m6 = new_mgr()
    w1 = m6.ingest("eew", "F1", 25.67, 99.87, 5.5, 10, ts=50000.0)
    w2 = m6.ingest("sc_eew", "", 25.68, 99.88, 6.3, 10, ts=50050.0)
    check("上调立即采用(5.9中位)", w2["action"] == "raised" and abs(w2["mag"] - 5.9) < 1e-9,
          "%.2f" % w2["mag"])

    # 9) 洪泛淘汰：簇数不超过 max
    m7 = new_mgr(max_clusters=50)
    for i in range(300):
        m7.ingest("eew", "G%d" % i, 0.0 + i * 3.0, 100.0 + i * 3.0, 4.5, 10, ts=float(i))
    check("容量淘汰<=max_clusters", len(m7.snapshot()) <= 50, str(len(m7.snapshot())))

    # 10) 哈弗辛距离合理性（北京→上海 ≈1067km）
    d = _epi_dist_km(39.9042, 116.4074, 31.2304, 121.4737)
    check("haversine 量级正确", 1050 <= d <= 1085, "%.1f km" % d)

    # 11) 同源同值重报不计为变化但计数递增
    m8 = new_mgr()
    u1 = m8.ingest("eew", "H1", 35.0, 138.0, 5.0, 10, ts=60000.0)
    u2 = m8.ingest("eew", "H1", 35.0, 138.0, 5.0, 10, ts=60005.0)
    check("重复报 action=kept 且 reports+1",
          u2["action"] == "kept" and u2["reports"] == 2 and u2["mag"] == 5.0)

    print("\n%s" % ("全部通过" if failed == 0 else "存在 %d 项失败" % failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
