#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一次性离线构建 Vs30 轻量数据库（内存优化方案）

输入:
  - USGS 全球 Vs30 grd（HDF5，30 弧秒≈1km）或 GeoTIFF
    https://apps.usgs.gov/shakemap_geodata/vs30/global_vs30.grd  (~610MB)
输出:
  - data/vs30_china.bin    uint16 小端, 0=无数据, 单位 m/s（中国区裁剪+降采样）
  - data/vs30_china.json   元数据 (min_lat/min_lng/res/nrows/ncols/source)
  - data/vs30_china.sqlite 可选: (cell_key INTEGER PRIMARY KEY, vs30 REAL)
                           cell_key = row*ncols + col，便于外部工具/增量更新

用法:
  python3 tools/build_vs30_db.py /path/global_vs30.grd --res 0.05
  python3 tools/build_vs30_db.py --download /tmp/global_vs30.grd --res 0.05

依赖: numpy + (h5py 或 rasterio 之一)
运行时只读取所需窗口/降采样数组，不把整张全球图常驻内存。
"""

import argparse
import json
import os
import sqlite3
import sys
import time

import numpy as np


def download(url, dst):
    import subprocess
    print("下载 %s -> %s" % (url, dst))
    subprocess.check_call(["curl", "-sL", "-C", "-", "--max-time", "900", "-o", dst, url])


def open_grid(path):
    """打开全球 Vs30 网格，返回 (handle, z, xs, ys)。
    z 为可切片对象（h5py Dataset / numpy 数组），避免一次性加载全图。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".tif", ".tiff", ".vrt"):
        import rasterio
        with rasterio.open(path) as ds:
            z = ds.read(1)
            left, bottom, right, top = ds.bounds
            w, h = ds.width, ds.height
            xs = np.linspace(left + (right - left) / w / 2, right - (right - left) / w / 2, w)
            ys = np.linspace(top - (top - bottom) / h / 2, bottom + (top - bottom) / h / 2, h)
        return None, z, xs, ys
    # 默认按 GMT grd (HDF5) 处理：z 保持 h5py Dataset，流式读取
    import h5py
    f = h5py.File(path, "r")
    names = list(f.keys())
    zname = "z" if "z" in names else names[0]
    z = f[zname]
    xs = np.asarray(f["x"] if "x" in names else f["lon"])
    ys = np.asarray(f["y"] if "y" in names else f["lat"])
    if z.ndim != 2:
        print("警告: 数据维度 %s，取第一层" % (z.shape,))
    return f, z, xs, ys


def clip_downsample(handle, z, xs, ys, res, lat1, lat2, lng1, lng2):
    """裁剪到中国范围并按 res(度) 降采样（块平均），流式读取控制内存。"""
    # 统一为 y 从北到南的数组 (row 0 = 最北)，方便与经纬度直觉一致
    flip_y = bool(ys[0] < ys[-1])
    if flip_y:
        ys = ys[::-1]
    dx = float(abs(xs[1] - xs[0]))
    dy = float(abs(ys[1] - ys[0]))
    print("原始分辨率: %.5f° x %.5f°" % (dx, dy))

    def nearest(arr, v):
        return int(np.argmin(np.abs(arr - v)))

    i_top = nearest(ys, lat2)   # 北界
    i_bot = nearest(ys, lat1)   # 南界
    j_left = nearest(xs, lng1)
    j_right = nearest(xs, lng2)
    i_top, i_bot = min(i_top, i_bot), max(i_top, i_bot)
    j_left, j_right = min(j_left, j_right), max(j_left, j_right)

    k = max(1, int(round(res / min(dx, dy))))
    h = i_bot - i_top + 1
    w = j_right - j_left + 1
    h_cut, w_cut = h - h % k, w - w % k
    n_out = h_cut // k
    print("裁剪窗口: %dx%d (%.2f~%.2fN, %.2f~%.2fE), 降采样 %d->%d 行, k=%d" %
          (h, w, ys[i_bot], ys[i_top], xs[j_left], xs[j_right], h_cut, n_out, k))

    out = np.empty((n_out, w_cut // k), dtype=np.float64)
    # 逐输出行流式处理：每次读 k 行 × 裁剪列
    nrows_total = int(z.shape[0])
    for r in range(n_out):
        r0 = i_top + r * k
        if flip_y:
            # 数据行按南->北存储；北向索引 r0 对应文件行 nrows-1-r0
            rows = z[nrows_total - r0 - k:nrows_total - r0, j_left:j_right + 1]
        else:
            rows = z[r0:r0 + k, j_left:j_right + 1]
        arr = np.asarray(rows, dtype=np.float64)[:, :w_cut]
        col_means = arr.reshape(k, w_cut // k, k).mean(axis=2).mean(axis=0)
        out[r] = col_means

    out_min_lat = float(ys[i_top + h_cut - k + (k - 1) // 2])
    out_min_lng = float(xs[j_left + (k - 1) // 2])
    out_res = float(k * min(dx, dy))
    print("降采样: %s @ %.4f° (原点 %.3f, %.3f)" % (out.shape, out_res, out_min_lat, out_min_lng))
    return out, out_min_lat, out_min_lng, out_res


def main():
    ap = argparse.ArgumentParser(description="构建 Vs30 轻量数据库")
    ap.add_argument("src", nargs="?", help="全球 Vs30 文件 (grd/tif)；配合 --download 时为下载目标路径")
    ap.add_argument("--download", action="store_true", help="先下载 USGS 全球 Vs30")
    ap.add_argument("--res", type=float, default=0.05, help="输出分辨率(度)，默认 0.05 (~5km)")
    ap.add_argument("--lat1", type=float, default=18.0)
    ap.add_argument("--lat2", type=float, default=54.0)
    ap.add_argument("--lng1", type=float, default=73.0)
    ap.add_argument("--lng2", type=float, default=135.0)
    ap.add_argument("--no-sqlite", action="store_true", help="不生成 SQLite 副本")
    args = ap.parse_args()

    src = args.src
    if args.download or (src and not os.path.exists(src)):
        url = "https://apps.usgs.gov/shakemap_geodata/vs30/global_vs30.grd"
        src = src or "/tmp/global_vs30.grd"
        download(url, src)
    if not src or not os.path.exists(src):
        print("错误: 缺少输入文件 %r" % src, file=sys.stderr)
        sys.exit(2)

    t0 = time.time()
    handle, z, xs, ys = open_grid(src)
    try:
        out, min_lat, min_lng, res = clip_downsample(
            handle, z, xs, ys, args.res, args.lat1, args.lat2, args.lng1, args.lng2)
    finally:
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    # 无效值 -> 0
    out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)
    u16 = np.clip(np.rint(out), 0, 65535).astype("<u2")

    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_dir = os.path.join(base, "data")
    os.makedirs(data_dir, exist_ok=True)
    nrows, ncols = u16.shape

    bin_path = os.path.join(data_dir, "vs30_china.bin")
    u16.tofile(bin_path)
    meta = {
        "min_lat": min_lat,
        "min_lng": min_lng,
        "res": res,
        "nrows": int(nrows),
        "ncols": int(ncols),
        "unit": "m/s",
        "source": "USGS Global Vs30 (Heath et al. 2020), 30 arc-sec, clipped to China %.1f~%.1fN %.1f~%.1fE, block-mean downsampled to %.4f deg" % (args.lat1, args.lat2, args.lng1, args.lng2, res),
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(os.path.join(data_dir, "vs30_china.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    if not args.no_sqlite:
        db_path = os.path.join(data_dir, "vs30_china.sqlite")
        if os.path.exists(db_path):
            os.remove(db_path)
        con = sqlite3.connect(db_path)
        con.execute("CREATE TABLE vs30 (cell_key INTEGER PRIMARY KEY, vs30 REAL)")
        flat = u16.ravel()
        keys = np.arange(flat.size, dtype=np.int64)
        keep = flat > 0
        con.executemany(
            "INSERT INTO vs30 (cell_key, vs30) VALUES (?, ?)",
            zip(keys[keep].tolist(), flat[keep].astype(np.float32).tolist()),
        )
        con.commit()
        con.execute("CREATE INDEX idx_vs30_key ON vs30(cell_key)")
        con.commit()
        n = con.execute("SELECT COUNT(*) FROM vs30").fetchone()[0]
        con.close()
        print("SQLite: %s (%d 个有效格点)" % (db_path, n))

    print("完成: %s (%.2f MB) + vs30_china.json, 耗时 %.1fs" %
          (bin_path, os.path.getsize(bin_path) / 1048576.0, time.time() - t0))


if __name__ == "__main__":
    main()
