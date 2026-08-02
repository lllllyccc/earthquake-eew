#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""拟合独立 PGV 残差模型：ΔlgPGV = δ(R_eff, Vs30, region)。

思路（对应 next-step0802 §二.2 的 δ_event + δ_path + δ_site）：
  δ = α[region] + β·max(0, log10(R_eff/100)) + γ·log10(Vs30/500)
- R_eff<100 km 不修正（近场段为线源几何假象/高估主导）；
- 区域哑变量仅含日本/土耳其（样本充足），中国/尼泊尔/其他强制为 0；
- 系数用 1537 条实测残差 OLS 拟合，输出留一事件（LOEO）交叉验证；
- 结果写入 data/pgv_residual_model.json，引擎按 EEW_PGV_CORR_SCALE 缩放应用。

运行：python tools/fit_pgv_model.py
"""

import io
import json
import math
import os
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
import station_obs as so  # noqa: E402

OUT = os.path.join(BASE, "data", "pgv_residual_model.json")
REPORT = os.path.join(BASE, "reports", "pgv-model-fit-%s.md" % datetime.now().strftime("%Y-%m-%d"))


def _rows():
    db = so.load_db()
    evs = {e["id"]: e for e in db["events"]}
    results = so.compare_all()
    out = []
    for ev_id, ev_rows in results.items():
        for r in ev_rows:
            if "error" in r:
                continue
            lg = r["residuals"].get("lg_pgv")
            if lg is None:
                continue
            st = r["station"]
            vs30 = st.get("vs30") or 500.0
            out.append({
                "ev": ev_id, "region": _region_of(ev_id),
                "r": r["pred"]["r_used_km"], "vs30": float(vs30),
                "lg": float(lg), "mag": float(evs.get(ev_id, {}).get("mag", 0)),
            })
    return out


def _region_of(ev_id):
    if ev_id == "t2011":
        return "JP"
    if ev_id in ("turkey2023a", "turkey2023b"):
        return "TR"
    return "CN"  # wenchuan/changning/yangbi/nepal -> CN(0 修正组)


def _features(row):
    """特征向量 [1, JP, TR, L, S]；L=max(0,log10(R/100)), S=log10(Vs30/500)。"""
    jp = 1.0 if row["region"] == "JP" else 0.0
    tr = 1.0 if row["region"] == "TR" else 0.0
    l = max(0.0, math.log10(max(row["r"], 10.0) / 100.0))
    s = math.log10(max(row["vs30"], 80.0) / 500.0)
    return [1.0, jp, tr, l, s]


def _ols(rows):
    import numpy as np
    X = np.array([_features(r) for r in rows], dtype=np.float64)
    y = np.array([r["lg"] for r in rows], dtype=np.float64)
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    yhat = X @ coef
    resid = y - yhat
    n, p = X.shape
    dof = max(1, n - p)
    sigma2 = float((resid @ resid) / dof)
    XtX_inv = np.linalg.pinv(X.T @ X)
    se = np.sqrt(np.diag(XtX_inv) * sigma2)
    r2 = 1.0 - float((resid @ resid) / ((y - y.mean()) @ (y - y.mean())))
    return [float(c) for c in coef], [float(s) for s in se], r2, n


def main():
    rows = _rows()
    usable = [r for r in rows if r["r"] >= 100.0 and r["region"] in ("JP", "TR")]
    print("样本总数: %d；用于拟合（R>=100km 且 JP/TR）: %d" % (len(rows), len(usable)))

    import numpy as np
    coef, se, r2, n = _ols(usable)
    names = ["intercept", "JP", "TR", "L(log10 R/100)", "S(log10 Vs30/500)"]
    print("\nOLS 拟合 (n=%d, R²=%.3f):" % (n, r2))
    for name, c, s in zip(names, coef, se):
        print("  %-22s %+8.4f (±%.4f)  t=%+.2f" % (name, c, s, c / s if s else 0))

    # 留一事件交叉验证（fit on 6 events -> predict held-out event）
    events = sorted(set(r["ev"] for r in usable))
    loeo = []
    for held in events:
        trn = [r for r in usable if r["ev"] != held]
        tst = [r for r in usable if r["ev"] == held]
        c, _s, _r2, _n = _ols(trn)
        for r in tst:
            pred = sum(a * b for a, b in zip(c, _features(r)))
            loeo.append((r["ev"], r["lg"], pred))
    bias = sum(lg - p for _e, lg, p in loeo) / len(loeo)
    rmse = math.sqrt(sum((lg - p) ** 2 for _e, lg, p in loeo) / len(loeo))
    print("\n留一事件 CV: n=%d 残差 bias=%+.3f RMSE=%.3f" % (len(loeo), bias, rmse))
    by_ev = {}
    for e, lg, p in loeo:
        by_ev.setdefault(e, []).append((lg, p))
    for e, v in sorted(by_ev.items()):
        b = sum(rr - pp for rr, pp in v) / len(v)
        print("  %-12s n=%3d 修正后 bias=%+.3f" % (e, len(v), b))

    model = {
        "version": 1,
        "fitted": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "target": "delta_lgPGV",
        "formula": "δ = intercept + α_JP·JP + α_TR·TR + β·max(0,log10(R/100)) + γ·log10(Vs30/500)",
        "gate_km": 100.0,
        "zero_regions": ["CN", "NP", "other"],
        "coef": {k: v for k, v in zip(names, coef)},
        "se": {k: v for k, v in zip(names, se)},
        "r2": round(r2, 4),
        "n_fit": n,
        "loeo_bias": round(bias, 4),
        "loeo_rmse": round(rmse, 4),
        "scale_default": 0.5,
        "note": "R<100km 返回 0（近场几何假象）；CN/NP/other 返回 0（样本不足）；"
                "应用时乘以 scale_default(0.5 半修正，防过冲) × EEW_PGV_CORR_SCALE。",
    }
    with io.open(OUT, "w", encoding="utf-8") as f:
        json.dump(model, f, ensure_ascii=False, indent=2)
    print("\n模型已写入: %s" % OUT)

    with io.open(REPORT, "w", encoding="utf-8") as f:
        f.write("# PGV 残差模型拟合报告\n\n生成时间: %s\n\n```\n%s\n```\n"
                % (model["fitted"], json.dumps(model, ensure_ascii=False, indent=2)))
    print("报告已写入: %s" % REPORT)


if __name__ == "__main__":
    main()
