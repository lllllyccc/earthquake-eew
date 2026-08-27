# -*- coding: utf-8 -*-
"""实测台站 PGA/PGV 对照库（预测 vs 实测残差统计，为 ML 残差修正铺路）。

数据文件 data/station_obs.json:
  events   : [{event_id, name, time_epoch, mag, lat, lng, depth, source}]
  stations : [{station_id, name, lat, lng, vs30, network}]
  records  : [{record_id, event_id, station_id, pga_cm_s2, pgv_cm_s,
               intensity_obs, source_ref, confidence}]

对比流程 compare_event()：对每条记录用当前引擎 estimate_intensity 计算
预测 PGA/PGV/烈度，输出 lg 残差（log10(obs) - log10(pred)）与烈度残差，
并聚合 bias / RMSE / 标准差。

实时事件预测快照：append_prediction_snapshot() 把每次真实事件的计算结果
追加到 data/station_predictions.jsonl，供后续与台站实测做延迟对比。
"""

import json
import math
import os
import time
from datetime import datetime

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("EEW_STATION_OBS_DB", os.path.join(_BASE_DIR, "data", "station_obs.json"))
SNAPSHOT_PATH = os.environ.get("EEW_STATION_SNAPSHOT",
                               os.path.join(_BASE_DIR, "data", "station_predictions.jsonl"))

_EMPTY = {"events": [], "stations": [], "records": []}


class StationObsCorruptError(RuntimeError):
    """对照库 JSON 损坏。写入路径必须抛出此异常，防止以空库覆盖真实观测数据。"""


def load_db(path=DB_PATH, strict=False):
    """读取对照库；文件不存在时返回空结构。
    文件存在但损坏时：strict=True 抛 StationObsCorruptError（写入前校验用）；
    strict=False 打印告警并返回空结构（只读分析用）。"""
    if not os.path.exists(path):
        return {"events": [], "stations": [], "records": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            db = json.load(f)
    except Exception as e:
        msg = "[station_obs] 对照库损坏，已拒绝加载 (%s): %s" % (path, e)
        if strict:
            raise StationObsCorruptError(msg)
        print(msg)
        return {"events": [], "stations": [], "records": []}
    for k in ("events", "stations", "records"):
        if not isinstance(db.get(k), list):
            db[k] = []
    return db


def save_db(db, path=DB_PATH):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    # 原子写：先落临时文件再替换，避免进程中断留下半截 JSON
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def upsert(db, key, item):
    """按 id 字段 upsert 到 db[key] 列表。"""
    items = db.setdefault(key, [])
    for i, it in enumerate(items):
        if it.get("id") == item.get("id"):
            items[i] = item
            return
    items.append(item)


def add_event(event_id, name, lat, lng, mag, depth=0, time_epoch=None, source="", db_path=DB_PATH):
    db = load_db(db_path, strict=True)  # 损坏时抛异常，绝不以空库覆盖
    upsert(db, "events", {
        "id": event_id, "name": name, "lat": float(lat), "lng": float(lng),
        "mag": float(mag), "depth": float(depth),
        "time_epoch": float(time_epoch) if time_epoch else None,
        "source": source,
    })
    save_db(db, db_path)


def add_station(station_id, name, lat, lng, vs30=None, network="", db_path=DB_PATH):
    db = load_db(db_path, strict=True)  # 损坏时抛异常，绝不以空库覆盖
    upsert(db, "stations", {
        "id": station_id, "name": name, "lat": float(lat), "lng": float(lng),
        "vs30": float(vs30) if vs30 else None, "network": network,
    })
    save_db(db, db_path)


def add_record(event_id, station_id, pga_cm_s2=None, pgv_cm_s=None, intensity_obs=None,
               source_ref="", confidence="verified", record_id=None, db_path=DB_PATH):
    db = load_db(db_path, strict=True)  # 损坏时抛异常，绝不以空库覆盖
    rid = record_id or ("%s@%s" % (event_id, station_id))
    upsert(db, "records", {
        "id": rid, "event_id": event_id, "station_id": station_id,
        "pga_cm_s2": float(pga_cm_s2) if pga_cm_s2 is not None else None,
        "pgv_cm_s": float(pgv_cm_s) if pgv_cm_s is not None else None,
        "intensity_obs": float(intensity_obs) if intensity_obs is not None else None,
        "source_ref": source_ref, "confidence": confidence,
    })
    save_db(db, db_path)


def _find(db, key, item_id):
    for it in db.get(key, []):
        if it.get("id") == item_id:
            return it
    return None


def compare_event(event_id, engine=None, db_path=DB_PATH):
    """对某个事件的所有台站记录做 预测 vs 实测 对比。
    返回 [ {record, station, pred, residuals}, ... ]。
    residuals: lg_pga / lg_pgv / intensity（obs - pred）。"""
    import intensity_engine as _ie
    engine = engine or _ie
    db = load_db(db_path)
    ev = _find(db, "events", event_id)
    if ev is None:
        raise ValueError("未知事件: %s" % event_id)
    rows = []
    for rec in db.get("records", []):
        if rec.get("event_id") != event_id:
            continue
        st = _find(db, "stations", rec.get("station_id"))
        if st is None:
            continue
        res = engine.estimate_intensity(
            ev["mag"], ev["lat"], ev["lng"], ev.get("depth", 0),
            st["lat"], st["lng"], vs30=st.get("vs30"),
            event_time=ev.get("time_epoch"),
        )
        lg_pga = None
        lg_pgv = None
        i_res = None
        if rec.get("pga_cm_s2") and rec["pga_cm_s2"] > 0 and res["pga_cm_s2"] > 0:
            lg_pga = math.log10(rec["pga_cm_s2"]) - math.log10(res["pga_cm_s2"])
        if rec.get("pgv_cm_s") and rec["pgv_cm_s"] > 0 and res["pgv_cm_s"] > 0:
            lg_pgv = math.log10(rec["pgv_cm_s"]) - math.log10(res["pgv_cm_s"])
        if rec.get("intensity_obs") is not None:
            i_res = rec["intensity_obs"] - res["intensity"]
        rows.append({
            "record": rec, "station": st,
            "pred": {
                "pga_cm_s2": res["pga_cm_s2"], "pgv_cm_s": res["pgv_cm_s"],
                "intensity": res["intensity"], "r_used_km": res["r_used_km"],
                "source_model": res["source_model"], "fault_name": res.get("fault_name"),
                "sigma": res["sigma"], "chain": res.get("chain", ""),
                # 分桶标定（σ/区域 GMPE）所需维度
                "zone": res["zone"], "vs30": res["vs30"], "vs30_source": res["vs30_source"],
            },
            "residuals": {"lg_pga": lg_pga, "lg_pgv": lg_pgv, "intensity": i_res},
        })
    return rows


def residual_stats(rows, key="lg_pga"):
    """残差统计：bias(均值)、标准差、RMSE、样本数（跳过 None）。"""
    vals = [r["residuals"][key] for r in rows if r["residuals"].get(key) is not None]
    if not vals:
        return {"n": 0, "bias": None, "std": None, "rmse": None}
    n = len(vals)
    bias = sum(vals) / n
    var = sum((v - bias) ** 2 for v in vals) / n
    std = math.sqrt(var)
    rmse = math.sqrt(sum(v * v for v in vals) / n)
    return {"n": n, "bias": round(bias, 3), "std": round(std, 3), "rmse": round(rmse, 3)}


def event_pgv_bias_from_rows(rows, frac=0.3, min_n=5):
    """由对比行标定事件级 PGV 残差 δ_event = mean(ΔlgPGV)。
    影子模式：按 R_eff 升序取前 frac 比例（早期到达/近台站）的实测残差
    均值作为事件修正量，注册到引擎后用于该事件其余目标点的预测修正。
    返回 (delta, n)；样本不足返回 (0.0, 0)。"""
    rr = [r for r in rows if "error" not in r and r["residuals"].get("lg_pgv") is not None]
    if len(rr) < min_n:
        return 0.0, 0
    rr = sorted(rr, key=lambda r: r["pred"]["r_used_km"])
    k = max(1, int(round(len(rr) * frac)))
    vals = [r["residuals"]["lg_pgv"] for r in rr[:k]]
    return sum(vals) / len(vals), len(vals)


def compare_all(engine=None, db_path=DB_PATH):
    """全部事件对比，返回 {event_id: rows}。"""
    db = load_db(db_path)
    out = {}
    for ev in db.get("events", []):
        try:
            out[ev["id"]] = compare_event(ev["id"], engine=engine, db_path=db_path)
        except Exception as e:
            out[ev["id"]] = [{"error": str(e)}]
    return out


def report_markdown(results, out_path=None):
    """生成对比报告 markdown（含每个事件表格 + 汇总统计）。"""
    db = load_db()
    max_rows = int(os.environ.get("EEW_REPORT_MAX_ROWS", "30"))
    lines = ["# 实测台站 PGA/PGV 对照报告", "",
             "生成时间: %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"), ""]
    agg_pga, agg_pgv, agg_i = [], [], []
    for ev in db.get("events", []):
        rows = results.get(ev["id"], [])
        if any("error" in r for r in rows):
            lines.append("## %s（对比失败）" % ev["name"])
            continue
        if not rows:
            continue
        lines.append("## %s (M%.1f, %.2f, %.2f)" % (ev["name"], ev["mag"], ev["lat"], ev["lng"]))
        lines.append("")
        lines.append("| 台站 | 实测PGA | 预测PGA | ΔlgPGA | 实测PGV | 预测PGV | ΔlgPGV | 实测I | 预测I | ΔI | 源模型 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
        shown = sorted(rows, key=lambda r: (
            r["record"].get("pgv_cm_s") is not None,
            r["record"].get("pgv_cm_s") or 0.0), reverse=True)
        total_n = len(shown)
        if total_n > max_rows:
            shown = shown[:max_rows]
        for r in shown:
            rec, st, pred, res = r["record"], r["station"], r["pred"], r["residuals"]
            lines.append("| %s | %s | %.1f | %s | %s | %.2f | %s | %s | %.2f | %s | %s |" % (
                st.get("name", st["id"]),
                ("%.1f" % rec["pga_cm_s2"]) if rec.get("pga_cm_s2") is not None else "—",
                pred["pga_cm_s2"],
                ("%+.2f" % res["lg_pga"]) if res["lg_pga"] is not None else "—",
                ("%.2f" % rec["pgv_cm_s"]) if rec.get("pgv_cm_s") is not None else "—",
                pred["pgv_cm_s"],
                ("%+.2f" % res["lg_pgv"]) if res["lg_pgv"] is not None else "—",
                ("%.1f" % rec["intensity_obs"]) if rec.get("intensity_obs") is not None else "—",
                pred["intensity"],
                ("%+.2f" % res["intensity"]) if res["intensity"] is not None else "—",
                pred["source_model"]))
        if total_n > max_rows:
            lines.append("")
            lines.append("- 共 %d 条记录，表格仅展示前 %d 条（按实测PGV降序，统计仍基于全量）" % (
                total_n, max_rows))
        lines.append("")
        s_pga = residual_stats(rows, "lg_pga")
        s_pgv = residual_stats(rows, "lg_pgv")
        s_i = residual_stats(rows, "intensity")
        if s_pga["n"]:
            agg_pga.append(s_pga)
            lines.append("- ΔlgPGA: bias=%+.3f std=%.3f rmse=%.3f (n=%d)" % (
                s_pga["bias"], s_pga["std"], s_pga["rmse"], s_pga["n"]))
        if s_pgv["n"]:
            agg_pgv.append(s_pgv)
            lines.append("- ΔlgPGV: bias=%+.3f std=%.3f rmse=%.3f (n=%d)" % (
                s_pgv["bias"], s_pgv["std"], s_pgv["rmse"], s_pgv["n"]))
        if s_i["n"]:
            agg_i.append(s_i)
            lines.append("- ΔI: bias=%+.3f std=%.3f rmse=%.3f (n=%d)" % (
                s_i["bias"], s_i["std"], s_i["rmse"], s_i["n"]))
        lines.append("")
    lines.append("## 汇总")
    lines.append("")

    def _merge(stats):
        vals = [v for s in stats for v in [s["bias"]] if v is not None]
        n = sum(s["n"] for s in stats)
        if not vals:
            return None
        bias = sum(vals) / len(vals)
        rmse = math.sqrt(sum(v * v for v in vals) / len(vals))
        return {"n": n, "bias": round(bias, 3), "rmse": round(rmse, 3)}
    m_pga, m_pgv, m_i = _merge(agg_pga), _merge(agg_pgv), _merge(agg_i)
    lines.append("| 指标 | n | bias | rmse |")
    lines.append("|---|---|---|---|")
    if m_pga:
        lines.append("| ΔlgPGA | %d | %+.3f | %.3f |" % (m_pga["n"], m_pga["bias"], m_pga["rmse"]))
    if m_pgv:
        lines.append("| ΔlgPGV | %d | %+.3f | %.3f |" % (m_pgv["n"], m_pgv["bias"], m_pgv["rmse"]))
    if m_i:
        lines.append("| ΔI | %d | %+.3f | %.3f |" % (m_i["n"], m_i["bias"], m_i["rmse"]))
    lines.append("")
    lines.append("> 说明：Δ = log10(实测) - log10(预测)，正值表示预测偏低；")
    lines.append("> 数据来源：USGS ShakeMap stationlist（东日本2011 K-NET/KiK-net、土耳其2023 AFAD/Kandilli、")
    lines.append("> 尼泊尔2015 NEIC）与已核实公开文献；K-NET 台站为地表软土记录，与基岩 GMPE 差异属预期，")
    lines.append("> 样本以日本近场为主，聚合统计为各事件 bias 的等权平均，仅供趋势参考。")
    text = "\n".join(lines)
    if out_path:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    return text


def append_prediction_snapshot(event_id, lat, lng, mag, depth, results, time_epoch=None,
                               path=SNAPSHOT_PATH):
    """把真实事件的计算结果追加到 jsonl（供后续与台站实测延迟对比）。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    snap = {
        "ts": time.time(),
        "event_id": event_id or "",
        "time_epoch": time_epoch,
        "lat": lat, "lng": lng, "mag": mag, "depth": depth,
        "results": results,
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(snap, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    import sys
    results = compare_all()
    out = os.path.join(_BASE_DIR, "reports",
                       "station-comparison-%s.md" % datetime.now().strftime("%Y-%m-%d"))
    text = report_markdown(results, out_path=out)
    print(text)
    print("\n报告已写入: %s" % out)
    sys.exit(0)
