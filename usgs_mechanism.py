# -*- coding: utf-8 -*-
"""USGS 震源机制解延迟更新轮询器。

设计目标（用户确认的决策）：
- 机制解更新源只接 USGS（延迟几分钟，等 moment-tensor 产品可用后更新）；
- 引擎侧按 50km / 10min / 0.5级 容差自动匹配事件并覆盖断层库走向/倾角/滑动角。

轮询流程：
1. 每 poll_s 秒查询 USGS fdsnws 事件接口（starttime=now-lookback，minmagnitude 可配）；
2. 只处理"发生时间早于 now-delay_s"的事件（延迟几分钟）；
3. 拉取事件详情页，解析 moment-tensor / focal-mechanism 产品的 nodal-plane-1 走向/倾角/滑动角；
4. 调用 intensity_engine.register_focal_mechanism() 注册，事件ID 去重、同事件可更新。
"""

import logging
import threading
import time
from datetime import datetime

import requests

logger = logging.getLogger("usgs_mechanism")

QUERY_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
DETAIL_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/%s/geojson"


def _iso(ts):
    return datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")


def event_time_epoch(event_data):
    """从事件数据中提取发生时间（epoch 秒）；失败返回 None（按当前时间匹配机制解）。"""
    d = event_data or {}
    raw = d.get("time") or d.get("Time") or d.get("OriginTime") or d.get("originTime")
    if raw is None:
        return None
    try:
        v = float(raw)
        return v / 1000.0 if v > 1e12 else v   # 毫秒时间戳 -> 秒
    except (TypeError, ValueError):
        pass
    try:
        s = str(raw).strip()
        if s.endswith("Z"):
            s = s[:-1]
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(s, fmt).timestamp()
            except ValueError:
                continue
    except Exception:
        pass
    return None


def _parse_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _find_key(props, keys):
    for k in keys:
        v = props.get(k)
        if v is not None:
            f = _parse_float(v)
            if f is not None:
                return f
    return None


def fetch_moment_tensor(event_id, timeout=15):
    """拉取单个 USGS 事件的机制解，返回 {'strike','dip','rake'} 或 None。
    优先 moment-tensor 产品，缺失时尝试 focal-mechanism 产品。"""
    try:
        r = requests.get(DETAIL_URL % event_id, timeout=timeout)
        if r.status_code != 200:
            return None
        data = r.json()
        props = data.get("properties") or {}
        products = props.get("products") or {}
        candidates = (products.get("moment-tensor") or []) + (products.get("focal-mechanism") or [])
        for prod in candidates:
            pp = prod.get("properties") or {}
            strike = _find_key(pp, ("nodal-plane-1-nodal-plane-strike",
                                    "nodal-plane-1-strike", "strike"))
            if strike is None:
                continue
            dip = _find_key(pp, ("nodal-plane-1-nodal-plane-dip",
                                 "nodal-plane-1-dip", "dip"))
            rake = _find_key(pp, ("nodal-plane-1-nodal-plane-rake",
                                  "nodal-plane-1-rake", "rake"))
            return {"strike": strike, "dip": dip, "rake": rake}
    except Exception as e:
        logger.debug("机制解详情拉取失败 %s: %s", event_id, e)
    return None


class UsgsMechanismPoller:
    """后台线程：轮询 USGS 机制解并注册到引擎。"""

    def __init__(self, engine, min_mag=5.0, delay_s=180, poll_s=60, lookback_h=3.0,
                 on_update=None):
        self.engine = engine
        self.min_mag = float(min_mag)
        self.delay_s = float(delay_s)
        self.poll_s = float(poll_s)
        self.lookback_h = float(lookback_h)
        self.on_update = on_update
        self._seen = set()
        self._lock = threading.Lock()
        self._thread = None
        self.last_status = {"checked": None, "updated": 0}

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="usgs-mechanism")
            self._thread.start()
        return self

    def _run(self):
        while True:
            try:
                self._poll_once()
            except Exception as e:
                logger.warning("机制解轮询异常: %s", e)
            time.sleep(self.poll_s)

    def _poll_once(self):
        now = time.time()
        try:
            r = requests.get(QUERY_URL, params={
                "format": "geojson",
                "starttime": _iso(now - self.lookback_h * 3600),
                "endtime": _iso(now),
                "minmagnitude": self.min_mag,
                "orderby": "time",
            }, timeout=15)
        except Exception as e:
            logger.debug("机制解事件查询失败: %s", e)
            return
        if r.status_code != 200:
            return
        updated = 0
        for feat in r.json().get("features") or []:
            props = feat.get("properties") or {}
            event_id = feat.get("id")
            etime_ms = props.get("time")
            if not event_id or not etime_ms:
                continue
            etime = etime_ms / 1000.0
            if now - etime < self.delay_s:   # 延迟几分钟再取机制解（等产品可用）
                continue
            with self._lock:
                if event_id in self._seen:
                    continue
            mech = fetch_moment_tensor(event_id)
            if not mech:
                with self._lock:
                    self._seen.add(event_id)
                continue
            coords = (feat.get("geometry") or {}).get("coordinates") or [0, 0, 0]
            mag = props.get("mag", 0)
            try:
                self.engine.register_focal_mechanism(
                    float(coords[1]), float(coords[0]), etime, mag,
                    mech["strike"], dip=mech.get("dip"), rake=mech.get("rake"),
                    source="usgs", event_id=event_id,
                    name=props.get("place", "") or "USGS机制解",
                )
            except Exception as e:
                logger.warning("机制解注册失败 %s: %s", event_id, e)
                continue
            with self._lock:
                self._seen.add(event_id)
                if len(self._seen) > 500:
                    self._seen = set(list(self._seen)[-500:])
            updated += 1
            logger.info("USGS 机制解更新: %s M%.1f strike=%.0f dip=%s rake=%s (%s)",
                        props.get("place", ""), mag, mech["strike"],
                        mech.get("dip"), mech.get("rake"), event_id)
        self.last_status = {"checked": time.time(), "updated": updated}
        if updated and self.on_update:
            try:
                self.on_update(updated)
            except Exception:
                pass


def start_poller(engine, **kwargs):
    """便捷入口：创建并启动轮询线程，返回 poller 实例。"""
    return UsgsMechanismPoller(engine, **kwargs).start()
