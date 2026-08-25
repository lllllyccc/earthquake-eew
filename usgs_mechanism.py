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
from datetime import datetime, timezone

import requests

logger = logging.getLogger("usgs_mechanism")

QUERY_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
DETAIL_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/%s/geojson"

# 机制解产品（moment-tensor）常在震后 10~30 分钟才生成，晚于默认 delay_s=180s。
# 拉取失败的事件进入重试表而非永久 _seen，RETRY_INTERVAL 内不再请求，到期后自动重试。
MECH_RETRY_INTERVAL_S = 600.0


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def event_time_epoch(event_data):
    """从事件数据中提取发生时间（epoch 秒）；失败返回 None（按当前时间匹配机制解）。
    注意：无时区后缀的 ISO 串按 UTC 解释——上游均为 UTC 时间，若按本地时区解释
    会偏移数小时并超出机制解匹配容差(10min)。"""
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
                dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
                return dt.timestamp()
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
        self._seen = set()          # 已成功注册/已放弃的事件
        self._failed = {}           # event_id -> 上次拉取失败时间（到期自动重试，机制解产品生成有延迟）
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
                fail_ts = self._failed.get(event_id)
                if fail_ts is not None and now - fail_ts < MECH_RETRY_INTERVAL_S:
                    continue
            mech = fetch_moment_tensor(event_id)
            if not mech:
                # 产品尚未生成：记入失败表稍后重试（此前直接加入 _seen 导致永不重试，
                # M5-6 事件机制解常在震后 10~30 分钟才可用，晚于 delay_s=180s）
                with self._lock:
                    self._failed[event_id] = now
                    if len(self._failed) > 500:   # 淘汰最旧的重试记录
                        for k in sorted(self._failed, key=self._failed.get)[:250]:
                            self._failed.pop(k, None)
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
                self._failed.pop(event_id, None)
                if len(self._seen) > 500:
                    # set 无序，无法按"最近"截断；超限时整体重建为空（lookback 窗口仅 3h，代价可忽略）
                    self._seen.clear()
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
