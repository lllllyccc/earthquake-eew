#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量导入 USGS ShakeMap stationlist 实测台站记录到 data/station_obs.json。

数据源（均为 USGS ShakeMap 官方产品，source_ref 标注产品 ID）：
- 东日本 2011 M9.0 (atlas official20110311054624120_30)：
  K-NET 699 站 + KiK-net 501 站 + JPNPP 4 站，PGA+PGV 全量
- 尼泊尔 2015 M7.8 (us20002926)：NEIC 仪器台站（KATNP 已有文献值则跳过）
- 土耳其 2023 M7.8 (us6000jlqa) / M7.5 (us6000jllz)：
  KO/TK/TU/IU 台网仪器记录，附带 ShakeMap 提供的 vs30

单位说明：stationlist 中 pga 为 %g，换算 cm/s2 = pga%/100 * 980.665；
pgv 为 cm/s；水平分量取 N/E(H1/H2/HN1/HN2) 的最大值。

保留策略：
- 已存在的台站（如 myg004、katnp 等人工核验记录）不覆盖，但跨事件
  （如土耳其 M7.8/M7.5 同一台站）仍会追加对应事件的新记录；
- 已存在的记录 ID（event@station）不覆盖；
- 跳过 DYFI 宏烈度点与 instrumentType=OBSERVED 点（非实测仪器记录）。

用法：
  python tools/build_station_obs_batch.py            # 缺缓存时自动下载
  python tools/build_station_obs_batch.py --no-fetch # 仅用本地缓存
"""

import calendar
import json
import os
import sys
import urllib.request
import xml.etree.ElementTree as ET

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
import station_obs as so  # noqa: E402

CACHE_DIR = os.path.join(BASE, "data", "raw", "shakemap")
G = 980.665  # 1g = 980.665 cm/s2
UA = {"User-Agent": "Mozilla/5.0 (EEW-station-obs-builder)"}

EVENT_SPECS = [
    {
        "eid": "official20110311054624120_30", "event_id": "t2011",
        "name": "东日本2011 M9.0 (日本海沟)", "mag": 9.0, "lat": 38.297,
        "lng": 142.373, "depth": 24.0, "time_epoch": 1299865584, "kind": "xml",
        "url": ("https://earthquake.usgs.gov/product/shakemap/"
                "atlas20110311054624/atlas/1491981567180/download/stationlist.xml"),
    },
    {
        "eid": "us20002926", "event_id": "nepal2015",
        "name": "尼泊尔2015 M7.8 (喜马拉雅)", "mag": 7.8, "lat": 28.231,
        "lng": 84.731, "depth": 15.0, "time_epoch": 1429935086, "kind": "xml",
        "url": ("https://earthquake.usgs.gov/product/shakemap/us20002926/"
                "us/1435877532354/download/stationlist.xml"),
    },
    {
        "eid": "us6000jlqa", "event_id": "turkey2023a",
        "name": "土耳其2023 M7.8 (EAF)", "mag": 7.8, "lat": 37.174,
        "lng": 37.032, "depth": 10.0, "time_epoch": 1675635455, "kind": "json",
        "url": ("https://earthquake.usgs.gov/product/shakemap/us6000jlqa/"
                "us/1756575631263/download/stationlist.json"),
    },
    {
        "eid": "us6000jllz", "event_id": "turkey2023b",
        "name": "土耳其2023 M7.5 (Elbistan, Sürgü断层)", "mag": 7.5,
        "lat": 38.024, "lng": 37.196, "depth": 10.0, "time_epoch": 1675668289,
        "kind": "json",
        "url": ("https://earthquake.usgs.gov/product/shakemap/us6000jllz/"
                "us/1756921940993/download/stationlist.json"),
    },
]


def _num(v):
    if v is None:
        return None
    try:
        s = str(v).strip().lower()
        if not s or s in ("nan", "null", "none", "-"):
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


def _is_horiz(comp_name):
    n = (comp_name or "").upper()
    return n in ("N", "E", "H1", "H2", "HNE", "HNN", "HN1", "HN2", "NE", "EW")


def _station_id(net, code):
    """K-NET/KiK-net 用台站代码本身；其他台网加网络前缀防重名。"""
    if net.upper() in ("KNET", "KIK"):
        return code.lower()
    return "%s_%s" % (net.lower(), code.lower())


def _fetch(url, path):
    req = urllib.request.Request(url, headers=UA)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    with open(path, "wb") as f:
        f.write(data)
    return len(data)


def parse_xml(path, db):
    """解析 stationlist.xml，返回仪器台站行（跳过已存在台站）。"""
    tree = ET.parse(path)
    root = tree.getroot()
    rows = []
    for st in root.findall("stationlist/station"):
        a = st.attrib
        if (a.get("insttype") or "").upper() in ("OBSERVED", "MACRO"):
            continue
        net = (a.get("netid") or "").strip()
        if not net or net.upper() == "DYFI":
            continue
        code = a.get("code", "")
        sid = _station_id(net, code)
        best_pga_pct = best_pgv = None
        for c in st.findall("comp"):
            if not _is_horiz(c.attrib.get("name")):
                continue
            p_el = c.find("pga")
            v_el = c.find("pgv")
            pga = _num(p_el.attrib.get("value")) if p_el is not None else None
            pgv = _num(v_el.attrib.get("value")) if v_el is not None else None
            if pga is not None and (best_pga_pct is None or pga > best_pga_pct):
                best_pga_pct = pga
            if pgv is not None and (best_pgv is None or pgv > best_pgv):
                best_pgv = pgv
        rows.append({
            "station_id": sid, "name": a.get("name") or code,
            "lat": _num(a.get("lat")), "lon": _num(a.get("lon")),
            "vs30": None, "network": net, "pga_pct": best_pga_pct, "pgv": best_pgv,
        })
    return rows


def parse_json(path, db):
    """解析 stationlist.json（FeatureCollection），跳过 DYFI/OBSERVED 与已有台站。"""
    with open(path, encoding="utf-8") as f:
        fc = json.load(f)
    rows = []
    for feat in fc.get("features", []):
        pr = feat.get("properties", {})
        net = (pr.get("network") or "").strip()
        if not net or net.upper() == "DYFI":
            continue
        if (pr.get("instrumentType") or "").upper() in ("OBSERVED", "MACRO"):
            continue
        code = (pr.get("code") or "").strip()
        if not code:
            continue
        sid = _station_id(net, code)
        coords = (feat.get("geometry") or {}).get("coordinates") or [None, None]
        rows.append({
            "station_id": sid, "name": pr.get("name") or code,
            "lat": _num(coords[1]), "lon": _num(coords[0]),
            "vs30": _num(pr.get("vs30")), "network": net,
            "pga_pct": _num(pr.get("pga")), "pgv": _num(pr.get("pgv")),
        })
    return rows


def import_all(fetch=True, db_path=None):
    db_path = db_path or so.DB_PATH
    db = so.load_db(db_path)
    summary = []
    for spec in EVENT_SPECS:
        cache = os.path.join(CACHE_DIR, "%s.%s" % (spec["eid"], spec["kind"]))
        if fetch or not os.path.exists(cache):
            _fetch(spec["url"], cache)
        rows = parse_xml(cache, db) if spec["kind"] == "xml" else parse_json(cache, db)
        # 事件不存在才补（保留已有核验元数据）
        if so._find(db, "events", spec["event_id"]) is None:
            so.upsert(db, "events", {
                "id": spec["event_id"], "name": spec["name"], "lat": spec["lat"],
                "lng": spec["lng"], "mag": spec["mag"], "depth": spec["depth"],
                "time_epoch": spec["time_epoch"], "source": "USGS eventpage",
            })
        added_st, added_rec = 0, 0
        for r in rows:
            pga_cm = (r["pga_pct"] / 100.0 * G) if r["pga_pct"] is not None else None
            pgv_cm = r["pgv"]
            if pga_cm is not None and pga_cm <= 0:
                pga_cm = None
            if pgv_cm is not None and pgv_cm <= 0:
                pgv_cm = None
            if pga_cm is None and pgv_cm is None:
                continue
            sid = r["station_id"]
            if so._find(db, "stations", sid) is None:
                so.upsert(db, "stations", {
                    "id": sid, "name": r["name"], "lat": r["lat"], "lng": r["lon"],
                    "vs30": r["vs30"], "network": r["network"],
                })
                added_st += 1
            rid = "%s@%s" % (spec["event_id"], sid)
            if so._find(db, "records", rid) is not None:
                continue
            so.upsert(db, "records", {
                "id": rid, "event_id": spec["event_id"], "station_id": sid,
                "pga_cm_s2": round(pga_cm, 3) if pga_cm is not None else None,
                "pgv_cm_s": round(pgv_cm, 3) if pgv_cm is not None else None,
                "intensity_obs": None,
                "source_ref": "USGS ShakeMap stationlist (%s)" % spec["eid"],
                "confidence": "verified",
            })
            added_rec += 1
        summary.append((spec["event_id"], len(rows), added_st, added_rec))
        print("事件 %-12s 解析 %4d 台  新增台站 %4d  新增记录 %4d" % (
            spec["event_id"], len(rows), added_st, added_rec))
    so.save_db(db, db_path)
    print("汇总: 事件 %d, 台站 %d, 记录 %d" % (
        len(db["events"]), len(db["stations"]), len(db["records"])))
    return summary


if __name__ == "__main__":
    fetch = "--no-fetch" not in sys.argv
    import_all(fetch=fetch)
