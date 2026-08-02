#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建实测台站 PGA/PGV 对照库种子数据（data/station_obs.json）。

数值来源（均已核对公开文献/机构资料，source_ref 字段标注）：
- 东日本 2011 M9.0: K-NET MYG004（築館）PGA=2933 cm/s²
  Aoi et al., 2012, Strong Motion Characteristics of the 2011 Tohoku-Oki
  Earthquake, Zisin 64(3):169-180 (J-STAGE)
- 汶川 2008 M8.0: 卧龙台 PGA=957.7 cm/s², PGV=51.7 cm/s
  中国地震局工程力学研究所；USGS Publ. 70000193 (Li et al., 2010)
- 长宁 2019 M6.0: 珙县中学台 PGA=600 cm/s², PGV=12.6 cm/s
  中国地震局工程力学研究所（泸定 6.8 级地震震害分析一文引用）
- 尼泊尔 2015 M7.8: KATNP（加德满都）水平 PGA=0.23g≈225.5 cm/s²
  地球物理学报 2017, doi:10.6038/cjg20170914
- 城市宏观烈度（intensity_obs）：USGS ShakeMap/文献宏观烈度（验证用），
  confidence 标记为 "macro"

运行: python tools/build_station_obs.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import station_obs as so


def main():
    # ---------- 事件 ----------
    so.add_event("t2011", "东日本2011 M9.0 (日本海沟)", 38.297, 142.373, 9.0, 24,
                 time_epoch=1299865584, source="USGS eventpage")
    so.add_event("wenchuan2008", "汶川2008 M8.0 (龙门山)", 31.0, 103.4, 8.0, 14,
                 time_epoch=1210576081, source="CENC/USGS")
    so.add_event("changning2019", "长宁2019 M6.0 (四川)", 28.34, 104.91, 6.0, 16,
                 time_epoch=1560783343, source="CENC")
    so.add_event("nepal2015", "尼泊尔2015 M7.8 (喜马拉雅)", 28.231, 84.731, 7.8, 15,
                 time_epoch=1429935086, source="USGS eventpage")
    so.add_event("turkey2023a", "土耳其2023 M7.8 (EAF)", 37.174, 37.032, 7.8, 10,
                 time_epoch=1675635455, source="USGS eventpage")
    so.add_event("yangbi2021", "漾濞2021 M6.4 (云南)", 25.67, 99.87, 6.4, 10,
                 time_epoch=1621681837, source="CENC")

    # ---------- 台站 ----------
    so.add_station("myg004", "K-NET MYG004 築館", 38.75, 141.02, network="K-NET")
    so.add_station("wolong", "卧龙台", 31.0, 103.4, network="NSMNS China")
    so.add_station("gxzx", "珙县中学台", 28.44, 104.71, network="NSMNS China")
    so.add_station("katnp", "KATNP 加德满都", 27.70, 85.32, network="NSMP Nepal")
    # 城市宏观烈度点（验证用）
    for sid, name, la, lo in [
        ("ct_sendai", "仙台", 38.268, 140.869),
        ("ct_tokyo", "东京", 35.676, 139.650),
        ("ct_ishinomaki", "石卷", 38.434, 141.303),
        ("ct_beichuan", "北川", 31.82, 104.46),
        ("ct_chengdu", "成都", 30.57, 104.07),
        ("ct_kathmandu", "加德满都", 27.717, 85.324),
        ("ct_pokhara", "博卡拉", 28.209, 83.986),
        ("ct_gaziantep", "加济安泰普", 37.066, 37.383),
        ("ct_antakya", "安塔基亚", 36.219, 36.163),
        ("ct_yangbi", "漾濞县城", 25.67, 99.87),
    ]:
        so.add_station(sid, name, la, lo, network="macro")

    # ---------- 实测记录 ----------
    so.add_record("t2011", "myg004", pga_cm_s2=2933.0,
                  source_ref="Aoi et al. 2012, Zisin 64(3)", confidence="verified")
    so.add_record("wenchuan2008", "wolong", pga_cm_s2=957.7, pgv_cm_s=51.7,
                  source_ref="中国地震局工程力学研究所 / USGS Publ. 70000193",
                  confidence="verified")
    so.add_record("changning2019", "gxzx", pga_cm_s2=600.0, pgv_cm_s=12.6,
                  source_ref="中国地震局工程力学研究所", confidence="verified")
    so.add_record("nepal2015", "katnp", pga_cm_s2=225.5,
                  source_ref="地球物理学报 2017, doi:10.6038/cjg20170914",
                  confidence="verified")

    # 宏观烈度（USGS ShakeMap/文献，置信度 macro）
    macro = [
        ("t2011", "ct_sendai", 6.6), ("t2011", "ct_tokyo", 5.4),
        ("t2011", "ct_ishinomaki", 7.0),
        ("wenchuan2008", "ct_beichuan", 11.0), ("wenchuan2008", "ct_chengdu", 7.0),
        ("nepal2015", "ct_kathmandu", 8.5), ("nepal2015", "ct_pokhara", 5.5),
        ("turkey2023a", "ct_gaziantep", 8.8), ("turkey2023a", "ct_antakya", 9.5),
        ("yangbi2021", "ct_yangbi", 8.4),
    ]
    for ev, st, i in macro:
        so.add_record(ev, st, intensity_obs=i, source_ref="USGS ShakeMap/文献宏观烈度",
                      confidence="macro")

    db = so.load_db()
    print("事件: %d, 台站: %d, 记录: %d" % (
        len(db["events"]), len(db["stations"]), len(db["records"])))


if __name__ == "__main__":
    main()
