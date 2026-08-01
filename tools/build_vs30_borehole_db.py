#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
将“实测钻孔约束的中国大陆 30 弧秒 Vs30（2024 版）”DBF 构建为引擎网格。

输入: China_Mainland_VS30_NewSCK_30arcsec_Ver2024.dbf
      （字段: LONGITUDE N12.8, LATITUDE N12.8, VS30 N6.1，约 1381 万条点记录）
输出: data/vs30_borehole.bin（uint16 LE, 0=无数据） + data/vs30_borehole.json

用法:
  python tools/build_vs30_borehole_db.py <dbf路径> [--res 0.05]
"""

import argparse
import json
import os
import struct
import time

import numpy as np


def parse_header(path):
    with open(path, "rb") as f:
        head = f.read(32)
    nrec = struct.unpack("<I", head[4:8])[0]
    hlen = struct.unpack("<H", head[8:10])[0]
    rlen = struct.unpack("<H", head[10:12])[0]
    fields = []
    with open(path, "rb") as f:
        f.seek(32)
        for _ in range(128):
            desc = f.read(32)
            if desc[0] == 0x0D:
                break
            name = desc[0:11].split(b"\x00")[0].decode("ascii", "replace")
            fields.append((name, desc[11], desc[16], desc[17]))
    return nrec, hlen, rlen, fields


def main():
    ap = argparse.ArgumentParser(description="构建实测钻孔 Vs30 网格")
    ap.add_argument("src", nargs="?", default=r"C:\Users\USER\Downloads\China_Mainland_VS30_NewSCK_30arcsec_Ver2024.dbf")
    ap.add_argument("--res", type=float, default=0.05)
    ap.add_argument("--lat1", type=float, default=18.0)
    ap.add_argument("--lat2", type=float, default=54.0)
    ap.add_argument("--lng1", type=float, default=73.0)
    ap.add_argument("--lng2", type=float, default=135.0)
    args = ap.parse_args()

    if not os.path.exists(args.src):
        print("错误: 找不到 DBF %s" % args.src)
        raise SystemExit(2)

    t0 = time.time()
    nrec, hlen, rlen, fields = parse_header(args.src)
    print("DBF: %d 条记录, 记录长 %d, 字段 %s" % (nrec, rlen, [f[0] for f in fields]))

    nrows = int(round((args.lat2 - args.lat1) / args.res))
    ncols = int(round((args.lng2 - args.lng1) / args.res))
    accum = np.zeros((nrows, ncols), dtype=np.float64)
    cnt = np.zeros((nrows, ncols), dtype=np.uint32)

    # 字段偏移（记录首字节为删除标记）
    f_off = {}
    off = 1
    for name, typ, length, dec in fields:
        f_off[name] = (off, length)
        off += length
    lo, lo_len = f_off["LONGITUDE"]
    la, la_len = f_off["LATITUDE"]
    vs, vs_len = f_off["VS30"]

    chunk = 200000
    processed = 0
    with open(args.src, "rb") as f:
        f.seek(hlen)
        while processed < nrec:
            n = min(chunk, nrec - processed)
            buf = f.read(n * rlen)
            for i in range(n):
                rec = buf[i * rlen:(i + 1) * rlen]
                lng = float(rec[lo:lo + lo_len])
                lat = float(rec[la:la + la_len])
                v = float(rec[vs:vs + vs_len])
                col = int(round((lng - args.lng1) / args.res))
                row = int(round((lat - args.lat1) / args.res))
                if 0 <= row < nrows and 0 <= col < ncols:
                    accum[row, col] += v
                    cnt[row, col] += 1
            processed += n
            if processed % 2000000 < n:
                print("已处理 %.0f 万条" % (processed / 1e4))

    out = np.zeros((nrows, ncols), dtype="<u2")
    mask = cnt > 0
    out[mask] = np.clip(np.rint(accum[mask] / cnt[mask]), 0, 65535).astype("<u2")

    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_dir = os.path.join(base, "data")
    os.makedirs(data_dir, exist_ok=True)
    bin_path = os.path.join(data_dir, "vs30_borehole.bin")
    out.tofile(bin_path)
    meta = {
        "min_lat": args.lat1,
        "min_lng": args.lng1,
        "res": args.res,
        "nrows": int(nrows),
        "ncols": int(ncols),
        "unit": "m/s",
        "source": "local_borehole",
        "source_detail": "实测钻孔约束的中国大陆工程场地VS30网格数据(30弧秒)-2024版 (China_Mainland_VS30_NewSCK_30arcsec_Ver2024.dbf), 块均值降采样到 %.4f deg" % args.res,
        "covered_cells": int(mask.sum()),
        "coverage_pct": round(100.0 * mask.sum() / (nrows * ncols), 2),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(os.path.join(data_dir, "vs30_borehole.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    vals = out[mask].astype(np.float32)
    print("完成: %s (%.2f MB), 覆盖 %.2f%%, Vs30 范围 %.0f~%.0f m/s, 中位 %.0f m/s, 耗时 %.1fs" % (
        bin_path, os.path.getsize(bin_path) / 1048576.0, meta["coverage_pct"],
        vals.min(), vals.max(), np.median(vals), time.time() - t0))


if __name__ == "__main__":
    main()
