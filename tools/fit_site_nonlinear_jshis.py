# -*- coding: utf-8 -*-
"""从 J-SHIS flatfile 拟合场地非线性 F_nl = ((PGA_lin+C)/C)^(-gamma(Vs30))。

zip 的 smrec 在 ~12.4 万行后损坏，读到 zlib 错误即用已收集样本。
site_id 取前 7 位与 siteid2 对齐。

输入 zip 可用环境变量 EEW_JSHIS_FLATFILE 指定（默认当前目录 flatfile_sub1-v2025r1.zip）。
"""
from __future__ import annotations

import io
import math
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import intensity_engine as ie

ZP = os.environ.get("EEW_JSHIS_FLATFILE", "flatfile_sub1-v2025r1.zip")


def fnum(x):
    try:
        v = float(x)
        return v if v == v else None
    except Exception:
        return None


def load(zp):
    site, src, recs = {}, {}, []
    with zipfile.ZipFile(zp) as z:
        with z.open("site_schema.tsv") as f:
            header = None
            for line in io.TextIOWrapper(f, encoding="utf-8", errors="replace"):
                p = line.rstrip("\n").split("\t")
                if header is None:
                    header = {c: k for k, c in enumerate(p)}
                    continue
                sid = p[header["siteid2"]]
                site[sid] = {
                    "vs30": fnum(p[header["vs30"]]) or fnum(p[header["avs30"]]),
                    "inst": p[header["installation_situation_id"]],
                }
        with z.open("source_schema.tsv") as f:
            header = None
            for line in io.TextIOWrapper(f, encoding="utf-8", errors="replace"):
                p = line.rstrip("\n").split("\t")
                if header is None:
                    header = {c: k for k, c in enumerate(p)}
                    continue
                src[p[header["eq_source_id"]]] = {
                    "mw": fnum(p[header["mw"]]) or fnum(p[header["mjma"]]),
                    "dep": fnum(p[header["nf_depth"]]) or fnum(p[header["jem_depth"]]) or 10.0,
                    "lat": fnum(p[header["nf_lat"]]) or fnum(p[header["jem_lat"]]),
                    "lon": fnum(p[header["nf_lon"]]) or fnum(p[header["jem_lon"]]),
                }
        try:
            with z.open("smrec_schema.tsv") as f:
                header = None
                for line in io.TextIOWrapper(f, encoding="utf-8", errors="replace"):
                    p = line.rstrip("\n").split("\t")
                    if header is None:
                        header = {c: k for k, c in enumerate(p)}
                        continue
                    sid = p[header["site_id"]]
                    st = site.get(sid) or site.get(sid[:7])
                    ev = src.get(p[header["eq_source_id"]])
                    if not st or not ev or not st.get("vs30") or ev.get("mw") is None:
                        continue
                    if st["inst"] not in ("1", "2"):
                        continue
                    a0, a1 = fnum(p[header["maxacc0"]]), fnum(p[header["maxacc1"]])
                    if a0 is None and a1 is None:
                        continue
                    pga = max(x for x in (a0, a1) if x is not None)
                    fd = fnum(p[header["fault_dist"]])
                    if not pga or pga <= 0 or not fd or fd <= 0:
                        continue
                    recs.append((st["vs30"], pga, fd, ev["mw"], ev["dep"], ev.get("lat"), ev.get("lon")))
        except Exception as e:
            print("smrec truncated:", type(e).__name__, e)
    return recs


def pga_linear(vs30, pga, r, mw, dep, lat, lon):
    zone = ie.zone_for(lat, lon) if lat is not None else ie.ZONE_MODERATE
    rock, _ = ie.attenuation_pga_pgv(zone, mw, r, depth=dep)
    return max(rock * ie.site_factor(vs30), 1e-6)


def gamma_at(vs30, gs, gm, gh):
    xs = [100.0, 200.0, 500.0, 760.0, 1500.0]
    ys = [gs, gs, gm, gh, gh]
    if vs30 <= xs[0]:
        return ys[0]
    if vs30 >= xs[-1]:
        return ys[-1]
    for i in range(len(xs) - 1):
        if vs30 <= xs[i + 1]:
            t = (vs30 - xs[i]) / (xs[i + 1] - xs[i])
            return ys[i] + t * (ys[i + 1] - ys[i])
    return ys[-1]


def main():
    recs = load(ZP)
    print("recs", len(recs))
    data = []
    for vs30, pga, r, mw, dep, lat, lon in recs:
        lin = pga_linear(vs30, pga, r, mw, dep, lat, lon)
        f_obs = pga / lin
        if 0.05 <= f_obs <= 3.0:
            data.append((vs30, lin, math.log10(f_obs)))
    print("fit_n", len(data), "soft", sum(1 for d in data if d[0] < 250))

    def rmse(C, gs, gm, gh):
        s = 0.0
        for vs30, lin, lf in data:
            g = gamma_at(vs30, gs, gm, gh)
            s += (lf + g * math.log10((lin + C) / C)) ** 2
        return math.sqrt(s / max(1, len(data)))

    best = None
    for C in (40.0, 60.0, 80.0, 120.0, 160.0, 240.0):
        for gs in (0.05, 0.10, 0.13, 0.16, 0.20):
            for gm in (0.02, 0.05, 0.08, 0.10):
                for gh in (0.0, 0.01, 0.02):
                    key = (rmse(C, gs, gm, gh), C, gs, gm, gh)
                    if best is None or key < best:
                        best = key
    print("BEST rmse=%.4f C=%.1f gamma_soft=%.2f mid=%.2f hard=%.2f" % best)
    print("CURRENT rmse=%.4f C=%.1f" % (
        rmse(ie.SITE_NL_C, *ie.SITE_NL_GAMMA[0], ie.SITE_NL_GAMMA[2], ie.SITE_NL_GAMMA[3]),
        ie.SITE_NL_C))


if __name__ == "__main__":
    main()
