#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨源地震事件时空聚类与震级融合（纯逻辑模块，无网络/IO，便于单测）。

解决的问题：
- 各数据源（cenc_eew / sc_eew / cq_eew / cenc_eqlist / ...）对同一地震的 EventID 互不相通，
  按 ID 去重会把同一地震当成多个事件各算一遍（"双重身份"问题）；
- 初报与后续报之间震级可能大幅翻转（实证：宜宾长宁 2026-08-24 M5.4→M4.7，0.7 级），
  单源"先入为主"或到达顺序采用都会放大误报/漏报。

策略：
- 时空匹配：新报文与簇内最新位置的震中距 < FUSE_DIST_KM 且距最近活动 < FUSE_TIME_S
  归并同簇；**目录类源（eqlist）单独用更长的加入窗口 CATALOG_JOIN_TIME_S**——
  目录修订往往迟到数分钟到数十分钟（长宁修订报 +520s），但对数值最权威；
- 匹配时间基准统一使用本机收报时刻（wall clock），避免个别源 OriginTime 缺失/异常干扰；
- 震级融合：各源"最新报"的加权中位数（同源多报以最新覆盖，天然压制单源抖动）。
  目录类成员的票权为 CATALOG_VOTES(=2)，使单一权威目录足以把采纳值快速拉正；
- 不对称采用（宁过勿漏）：
    融合值 >= 当前采用值            → 立即采用；
    融合值 <  当前采用值            → 需满足其一才下调：
        a) >=2 个不同源的最新值已经低于当前采用值（多源一致证伪高值）；
        b) 簇内已有目录类成员（eqlist/jma_eqlist）——目录权威性优先。
  即：两个检测源发生分歧时保持高值等待第三方仲裁（宁过勿漏），而单源自降会被拦截
  （与旧 jitter_accept 的下调确认语义一致）。

用法：
    mgr = SourceClusterManager()
    res = mgr.ingest(source="cenc_eew", event_id="CD20260823...", lat=28.33, lng=104.98,
                     mag=5.4, depth=3, ts=time.time(), is_catalog=False)
    # res: {"key": "evt:...", "mag": 采用震级, "reports": 报次计数, "new": 是否新簇,
    #       "action": "created|raised|lowered|kept_high|kept"}
"""

import threading
import time


def _epi_dist_km(lat1, lng1, lat2, lng2):
    """haversine 震中距（km）。自含实现避免反向依赖 ws_server。"""
    import math
    rl1, rl2 = math.radians(lat1), math.radians(lat2)
    dphi = rl2 - rl1
    dlam = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(rl1) * math.cos(rl2) * math.sin(dlam / 2) ** 2
    return 2 * math.asin(math.sqrt(min(1.0, a))) * 6371.0


class SourceClusterManager:
    CATALOG_VOTES = 2   # 目录类成员在融合中位数中的票权（权威修订快速拉正采纳值）

    def __init__(self, fuse_dist_km=30.0, fuse_time_s=120.0,
                 catalog_join_time_s=900.0, max_clusters=200):
        self.fuse_dist_km = float(fuse_dist_km)
        self.fuse_time_s = float(fuse_time_s)
        self.catalog_join_time_s = float(catalog_join_time_s)
        self.max_clusters = int(max_clusters)
        self._lock = threading.Lock()
        self._clusters = {}   # key -> cluster dict
        self._counter = 0

    # ---- 内部 ----
    def _prune(self, now):
        """淘汰超龄簇（TTL 取目录窗口的 2 倍）+ 超容量按最早创建淘汰。"""
        ttl = self.catalog_join_time_s * 2
        for k in [k for k, c in self._clusters.items() if now - c["last_ts"] > ttl]:
            self._clusters.pop(k, None)
        while len(self._clusters) > self.max_clusters:
            oldest = min(self._clusters, key=lambda k: self._clusters[k]["created_ts"])
            self._clusters.pop(oldest, None)

    def _match(self, now, lat, lng, is_catalog):
        """返回命中的 cluster key 或 None。目录类源允许更长的归并窗口。"""
        best, best_d = None, None
        for key, c in self._clusters.items():
            window = self.catalog_join_time_s if is_catalog else self.fuse_time_s
            if now - c["last_ts"] > window:
                continue
            d = _epi_dist_km(lat, lng, c["lat"], c["lng"])
            if d <= self.fuse_dist_km and (best_d is None or d < best_d):
                best, best_d = key, d
        return best

    @staticmethod
    def _median(vals):
        s = sorted(vals)
        n = len(s)
        mid = n // 2
        return s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2.0

    def _fused(self, c):
        """各源最新报的票权中位数：目录成员计入 CATALOG_VOTES 票。"""
        vals = []
        for m in c["sources"].values():
            votes = self.CATALOG_VOTES if m.get("catalog") else 1
            vals.extend([m["mag"]] * votes)
        return self._median(vals) if vals else 0.0

    def _down_support(self, c, prev_mag):
        """下调证据：(最新值已低于当前采用值的源个数, 是否有目录成员)。
        注意按"低于 prev_mag"而非"低于候选融合值"计数——后者在偶数源分歧时
        永远有一方恰好高于中位数而被漏计。"""
        n = sum(1 for m in c["sources"].values() if m["mag"] < prev_mag - 1e-9)
        return n, bool(c.get("catalog"))

    # ---- 对外 ----
    def ingest(self, source, event_id, lat, lng, mag, depth, ts=None, is_catalog=False):
        """登记一报并返回融合决策。线程安全。"""
        now = time.time() if ts is None else float(ts)   # 本机收报时刻为匹配基准
        with self._lock:
            key = self._match(now, lat, lng, is_catalog)
            action = "kept"
            if key is None:
                self._counter += 1
                eid = str(event_id or "").strip()
                key = ("evt:%s" % eid) if eid else ("loc:%s" % self._counter)
                self._clusters[key] = {
                    "lat": lat, "lng": lng,               # 锚点=首见震中，防后续定位漂移稀释匹配
                    "created_ts": now, "last_ts": now,
                    "mag": float(mag),
                    "catalog": bool(is_catalog),
                    "reports": 0,
                    "sources": {},
                }
                action = "created"
            c = self._clusters[key]
            src = c["sources"].get(source)
            changed_src = (src is None or abs(float(mag) - src["mag"]) > 1e-9
                           or (src.get("event_id") != str(event_id or "")))
            c["sources"][source] = {"mag": float(mag), "depth": float(depth), "ts": now,
                                    "event_id": str(event_id or ""),
                                    "catalog": bool(is_catalog)}
            c["last_ts"] = max(c["last_ts"], now)
            c["catalog"] = c["catalog"] or bool(is_catalog)
            prev_mag = c["mag"]
            fused = self._fused(c)

            if action == "created":
                c["mag"] = fused
            elif fused > prev_mag + 1e-9:
                c["mag"] = fused
                action = "raised"
            elif fused < prev_mag - 1e-9:
                support_n, has_catalog = self._down_support(c, prev_mag)
                if support_n >= 2 or has_catalog:
                    c["mag"] = fused
                    action = "lowered"
                else:
                    action = "kept_high"
            elif changed_src:
                action = "kept"

            # 容量/超龄淘汰放在变更之后，保证离开本函数时簇数恒 <= max_clusters
            self._prune(now)
            c["reports"] += 1
            return {"key": key, "mag": c["mag"], "reports": c["reports"],
                    "new": action == "created", "action": action}

    def snapshot(self):
        """只读快照（诊断/测试用）。"""
        with self._lock:
            import copy
            return copy.deepcopy(self._clusters)


def make_manager_from_env(environ=None):
    """从环境变量构造管理器；EEW_MAG_FUSION 关闭时调用方应完全绕过本模块。"""
    import os
    env = environ if environ is not None else os.environ
    return SourceClusterManager(
        fuse_dist_km=float(env.get("EEW_FUSE_DIST_KM", "30")),
        fuse_time_s=float(env.get("EEW_FUSE_TIME_S", "120")),
        catalog_join_time_s=float(env.get("EEW_CATALOG_JOIN_S", "900")),
    )
