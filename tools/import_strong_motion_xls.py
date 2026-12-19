# -*- coding: utf-8 -*-
"""导入《强震动参数数据集.xls》到 station_obs 对照库（批量读写）。

用法:
  python tools/import_strong_motion_xls.py <xls路径> [--out data/station_obs_cn.json] [--limit N]

依赖 pandas/xlrd；如依赖安装在额外目录，可用环境变量 EEW_SITE_PACKAGES 指定。

口径:
  - 水平向 PGA/PGV 取 max(EW, NS)
  - 仪器烈度 <0 钳到 0
  - 台站 vs30 来源标 user_override
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import station_obs as so


def _sys_site():
    p = os.environ.get("EEW_SITE_PACKAGES", "").strip()
    if p and p not in sys.path:
        sys.path.insert(0, p)


def _to_float(v):
    try:
        if v is None or (isinstance(v, float) and v != v):
            return None
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def _eid(v):
    s = str(v).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return s


def _sid(net, code):
    return ("%s-%s" % (str(net or "CN").strip(), str(code or "").strip())).strip("-")


def import_xls(path, out_path, limit=None):
    _sys_site()
    import pandas as pd

    xl = pd.ExcelFile(path)
    df = pd.concat([pd.read_excel(path, sheet_name=sn, header=0) for sn in xl.sheet_names],
                   ignore_index=True)
    if limit:
        df = df.iloc[:limit]

    db = {"events": [], "stations": [], "records": []}
    ev_i, st_i, rec_i = {}, {}, {}
    skipped = 0

    for _, row in df.iterrows():
        eid = _eid(row.get("事件编号"))
        sid = _sid(row.get("台网代码"), row.get("台站编码"))
        if not eid or not sid or sid.endswith("-"):
            skipped += 1
            continue
        mag = _to_float(row.get("震级"))
        elat = _to_float(row.get("震中纬度"))
        elng = _to_float(row.get("震中经度"))
        slat = _to_float(row.get("台站纬度"))
        slng = _to_float(row.get("台站经度"))
        if None in (mag, elat, elng, slat, slng):
            skipped += 1
            continue

        if eid not in ev_i:
            ev_i[eid] = {
                "id": eid, "name": str(row.get("发震地点") or eid),
                "lat": elat, "lng": elng, "mag": mag,
                "depth": _to_float(row.get("震源深度")) or 0.0,
                "time_epoch": None, "source": "CN-STRONG",
            }
            db["events"].append(ev_i[eid])
        else:
            ev_i[eid]["mag"] = mag

        if sid not in st_i:
            st_i[sid] = {
                "id": sid, "name": str(row.get("台站名称") or sid),
                "lat": slat, "lng": slng,
                "vs30": _to_float(row.get("参考Vs30")),
                "network": str(row.get("台网代码") or ""),
            }
            db["stations"].append(st_i[sid])

        pga_h = _to_float(row.get("东西分量PGA"))
        pga_n = _to_float(row.get("南北分量PGA"))
        pgv_h = _to_float(row.get("东西分量PGV"))
        pgv_n = _to_float(row.get("南北分量PGV"))
        hs = [x for x in (pga_h, pga_n) if x is not None]
        vs = [x for x in (pgv_h, pgv_n) if x is not None]
        pga = max(hs) if hs else _to_float(row.get("总峰值加速度PGA"))
        pgv = max(vs) if vs else _to_float(row.get("总峰值速度PGV"))
        inten = _to_float(row.get("仪器烈度"))
        if inten is not None and inten < 0:
            inten = 0.0

        rid = "%s@%s" % (eid, sid)
        if rid not in rec_i:
            rec_i[rid] = {
                "id": rid, "event_id": eid, "station_id": sid,
                "pga_cm_s2": pga, "pgv_cm_s": pgv, "intensity_obs": inten,
                "source_ref": "CN-STRONG-XLS", "confidence": "verified",
            }
            db["records"].append(rec_i[rid])

    so.save_db(db, out_path)
    print("rows=%d skipped=%d -> events=%d stations=%d records=%d" % (
        len(df), skipped, len(db["events"]), len(db["stations"]), len(db["records"])))
    print("wrote", out_path)
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("xls")
    ap.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "station_obs_cn.json"))
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    import_xls(args.xls, args.out, limit=args.limit)


if __name__ == "__main__":
    main()
