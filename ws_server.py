#!/usr/bin/env python3
"""
独立 WebSocket 地震数据采集服务
连接 wolfx.jp / P2P / USGS，计算预警并通过 HTTP 写入 monitor.py 的共享状态
"""
import json, math, time, socket, logging, threading, requests, os, sys, traceback, queue
from datetime import datetime
from urllib.parse import urlencode
from websocket import create_connection

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intensity_engine as engine_module
from intensity_engine import estimate_intensity as engine_estimate_intensity
from intensity_engine import jitter_accept as engine_jitter_accept
from intensity_engine import apply_config as engine_apply_config
from intensity_engine import normalize_magnitude as engine_normalize_magnitude
from usgs_mechanism import start_poller as start_usgs_mech_poller
from usgs_mechanism import event_time_epoch

try:
    from station_obs import append_prediction_snapshot as _append_prediction_snapshot
except Exception:
    _append_prediction_snapshot = None

engine_apply_config()  # 读取 engine_config.json（环境变量优先）

# ==== 配置 ====
WS_URL = "wss://ws-api.wolfx.jp/all_eew"
P2P_URL = "wss://api.p2pquake.net/v2/ws"
USGS_API = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_hour.geojson"
MONITOR_PORT = int(os.environ.get("EEW_PORT", "8090"))
CONFIG_PATH = os.path.expanduser("~/earthquake-eew/config.json")
LOG_PATH = os.path.expanduser("~/earthquake-eew/ws_connection.log")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("ws_server")

P_WAVE_SPEED = 6.0
S_WAVE_SPEED = 3.5
MAX_DISTANCE_KM = 1000.0  # 距离上限：超过该距离的地震不再触发预警，避免远端小震误报

# ==== 字段解析辅助 ====
def parse_magnitude(value):
    """兼容数值/字符串形式的震级，无法解析时返回 0"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0

def parse_depth(value):
    """兼容数值和 '10km' 等字符串形式的深度"""
    try:
        return float(str(value).strip().replace("km", ""))
    except (TypeError, ValueError):
        return 0.0

def is_eew_type(msg_type):
    """wolfx all_eew 聚合通道可能使用 eew / cenc_eew / jma_eew 等类型"""
    return msg_type == "eew" or (isinstance(msg_type, str) and msg_type.endswith("_eew"))

# ==== 共享状态（通过 HTTP API 读写） ====
# 状态上报走后台队列异步执行：monitor 重启/无响应时不再阻塞 EEW 采集主循环
# （此前每条消息同步 POST 重试最长可阻塞 ~33 秒，属预警链路实打实的延迟）
_status_queue = queue.Queue(maxsize=200)

def _status_report_worker():
    while True:
        data = _status_queue.get()
        if not data:
            continue
        for attempt in range(5):
            try:
                requests.post(f"http://127.0.0.1:{MONITOR_PORT}/api/ws_status", json=data, timeout=5)
                break
            except Exception:
                if attempt < 4:
                    time.sleep(2)
        else:
            logger.warning("更新状态失败(重试5次): %s", ",".join(list(data.keys())[:4]))

class SharedState:
    @staticmethod
    def update_status(data):
        try:
            _status_queue.put_nowait(dict(data))  # 队列满时丢弃最旧状态更新，绝不阻塞采集
        except queue.Full:
            try:
                _status_queue.get_nowait()
                _status_queue.put_nowait(dict(data))
            except Exception:
                pass

    @staticmethod
    def get_config():
        try:
            r = requests.get(f"http://127.0.0.1:{MONITOR_PORT}/api/config", timeout=5)
            return r.json() if r.status_code == 200 else []
        except Exception:
            return []

# ==== 备用源接管标记（backup_active）生命周期 ====
# 此前 backup_active 只在 wolfx 重连成功时被清 False：一旦"主源断开→P2P 标记接管→P2P 也死"，
# 标记永久卡 True，status_reporter 的数据静默告警被无限期压制。改为各备用源声明/释放自己的接管权。
_backup_lock = threading.Lock()
_backup_source = {"name": None}   # None | "P2P" | "USGS"

def _claim_backup(name):
    """备用源连接可用时声明接管（优先级 P2P > USGS）。"""
    with _backup_lock:
        cur = _backup_source["name"]
        if name == "USGS" and cur == "P2P":
            return
        _backup_source["name"] = name
    SharedState.update_status({"backup_active": True, "backup_source": name,
                               "last_check": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})

def _release_backup(name):
    """备用源断开时仅释放自己持有的标记；他人持有时不动。"""
    with _backup_lock:
        if _backup_source["name"] != name:
            return
        _backup_source["name"] = None
    SharedState.update_status({"backup_active": False, "backup_source": ""})

# ==== 计算函数 ====
def calculate_distance(lat1, lng1, lat2, lng2):
    rad_lat1, rad_lng1, rad_lat2, rad_lng2 = map(math.radians, [lat1, lng1, lat2, lng2])
    d_lat = rad_lat2 - rad_lat1
    d_lng = rad_lng2 - rad_lng1
    a = math.sin(d_lat/2)**2 + math.cos(rad_lat1) * math.cos(rad_lat2) * math.sin(d_lng/2)**2
    return 2 * math.asin(math.sqrt(a)) * 6371

def calculate_intensity(mag, distance, depth=0):
    """烈度计算已迁移到 intensity_engine（GB18306-2015 四分区衰减 + GB/T 17742-2020 仪器烈度）。
    此包装仅兼容旧调用；预警链路请使用 calc_intensity_detail()（带坐标自动分区、查 Vs30）。"""
    from intensity_engine import calculate_intensity as _engine_compat
    return _engine_compat(mag, distance, depth)


def calc_intensity_detail(loc, eq_lat, eq_lng, mag, depth, event_time=None,
                          report_no=None, is_final=False, event_key=None):
    """调用新引擎评估单点烈度，返回 (local_intensity, detail_dict)。
    report_no/is_final 用于 σ_M/σ_R 动态化（报次越早不确定度越大）。"""
    res = engine_estimate_intensity(
        mag, eq_lat, eq_lng, depth or 0,
        float(loc["MY_LAT"]), float(loc["MY_LNG"]),
        zone=loc.get("ZONE") or None,
        event_time=event_time,
        report_no=report_no, is_final=is_final,
        event_key=event_key,
    )
    return res["intensity"], res



def trigger_bark_alert(location, mag, intensity, countdown, loc_cfg, lat=0, lng=0, depth=0,
                       is_test=False, distance_km=0, engine_detail=None):
    title = f"🚨地震预警({'测试' if is_test else loc_cfg['name']})"
    body = (f"【避险通知】{location}发生{mag}级地震！\n"
            f"预计{countdown}秒后影响 {loc_cfg['name'].split('(')[0]}\n"
            f"预估烈度: {intensity:.1f}级\n"
            f"震级: M{mag}\n"
            f"位置: {location}\n"
            f"纬度: {lat:.4f}\n"
            f"经度: {lng:.4f}\n"
            f"深度: {depth:.1f}km")
    base_push_url = loc_cfg.get("PUSH_URL", "").strip()
    if not base_push_url:
        return False
    sound_type = loc_cfg.get("SOUND_TYPE", "alarm")
    call_duration = loc_cfg.get("CALL_DURATION", "0")
    if sound_type == "normal":
        level, sound, call = "passive", "", "0"
    elif call_duration == "1":
        level, sound, call = "critical", sound_type, "1"
    else:
        level, sound, call = "active", sound_type, "0"
    if is_test:
        level, sound, call = "active", (sound_type if sound_type != "normal" else "electronic"), "0"
    url = f"{base_push_url}/{title}/{body}"
    panel_base = (loc_cfg.get("PANEL_URL") or "https://eew.example.com").rstrip("/")
    kappa = 0.0
    mech = 0
    fault = ""
    cands_json = ""
    p6 = 0.0
    p4 = 0.0
    p5 = 0.0
    ictrl = ""
    if engine_detail:
        try:
            kappa = float(engine_detail.get("envelope_factor") or 0)
            mech = 1 if engine_detail.get("mechanism_used") else 0
            fault = str(engine_detail.get("fault_name") or "")
            p6 = float(engine_detail.get("p_ge_6") or 0)
            p4 = float(engine_detail.get("p_ge_4") or 0)
            p5 = float(engine_detail.get("p_ge_5") or 0)
            ictrl = str(engine_detail.get("intensity_control") or "")
            cands_json = json.dumps([
                {"n": c.get("name"), "s": c.get("strike"), "d": c.get("distance_km"), "p": c.get("prob")}
                for c in (engine_detail.get("fault_candidates") or [])[:3]
            ], ensure_ascii=False)
        except Exception:
            pass
    detail_qs = urlencode({
        'name': loc_cfg.get('name', ''),
        'loc': location, 'mag': mag, 'lat': lat, 'lng': lng,
        'depth': depth, 'intensity': intensity, 'cd': countdown,
        'dist': distance_km, 'ts': int(time.time()), 'test': 1 if is_test else 0,
        'kappa': kappa, 'mech': mech, 'fault': fault, 'cands': cands_json,
        'p4': p4, 'p5': p5, 'p6': p6, 'ictrl': ictrl,
    })
    detail_url = f"{panel_base}/event?{detail_qs}"
    params = {"level": level, "volume": "5", "group": "Earthquake", "sound": sound, "call": call, "url": detail_url}
    try:
        res = requests.get(url, params=params, timeout=10)
        return res.status_code == 200
    except Exception as e:
        logger.error("推送异常: %s", e)
        return False

# ==== 日志写入 ====
EVENT_LOG_PATH = os.path.expanduser("~/earthquake-eew/earthquake_events.json")

def log_ws_event(level, message):
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = "[{}] [{}] {}\n".format(ts, level, message)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
        with open(LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > 1000:
            with open(LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines[-500:])
    except Exception:
        pass

def log_earthquake_event(event_data, results, is_final=False):
    try:
        events = []
        if os.path.exists(EVENT_LOG_PATH):
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        event = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": event_data.get("api") or event_data.get("type", "unknown"),
            "location": event_data.get("HypoCenter", event_data.get("Hypocenter", event_data.get("Location", "未知"))),
            "magnitude": event_data.get("Magnitude", event_data.get("Magunitude", event_data.get("Mag", 0))),
            "latitude": event_data.get("Latitude", 0),
            "longitude": event_data.get("Longitude", 0),
            "depth": event_data.get("Depth", 0),
            "is_final": is_final,
            "results": results
        }
        events.append(event)
        events = events[-500:]
        # 原子写：先落临时文件再替换，避免 monitor 侧 /api/events 读到写一半的 JSON
        tmp_path = EVENT_LOG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, EVENT_LOG_PATH)
    except Exception as e:
        logger.error("记录地震事件失败: %s", e)

# ==== 地震事件处理 ====
processed_events = {}   # 去重表（dict 保持插入序，便于淘汰最旧条目）
MAX_PROCESSED = 1000
_trigger_log = {}   # event_key -> set(已推送策略名)，用于“后续报重算但不重复推送”
_event_state = {}   # event_key -> {"mag": 当前采用震级, "reports": 报次}


def _evict_oldest(d, cap):
    """超过容量时按插入序淘汰最旧的 1/4 条目。
    此前是整表 clear()：极端情况下进行中的事件会因去重记录被清空而重复推送。"""
    if len(d) <= cap:
        return
    drop = len(d) - cap + max(1, cap // 4)
    for k in list(d.keys())[:drop]:
        d.pop(k, None)


def _should_push(key, strategy_name):
    """首次触发推送；同一事件的后续报只对“新达到阈值”的策略补推，避免重复打扰。"""
    if not key:
        return True
    pushed = _trigger_log.setdefault(key, set())
    if strategy_name in pushed:
        return False
    pushed.add(strategy_name)
    _evict_oldest(_trigger_log, 500)
    return True

def process_eqlist(event_data):
    """处理 wolfx 地震列表（cenc_eqlist/jma_eqlist）：仅记录日志，不触发预警推送"""
    msg_type = event_data.get("type", "unknown")
    results_all = []
    for key, eq in event_data.items():
        if not key.startswith("No") or not isinstance(eq, dict):
            continue
        try:
            event_id = str(eq.get("EventID", "") or "")
            if event_id:
                if event_id in processed_events:
                    continue
                processed_events[event_id] = True
                _evict_oldest(processed_events, MAX_PROCESSED)

            eq_lat = parse_magnitude(eq.get("latitude", 0))
            eq_lng = parse_magnitude(eq.get("longitude", 0))
            mag = parse_magnitude(eq.get("magnitude", 0))
            mag, _mag_type = engine_normalize_magnitude(mag, msg_type)
            eq_loc = eq.get("location") or eq.get("placeName") or "未知"
            depth = parse_depth(eq.get("depth", 0))
            event_time = event_time_epoch(eq)

            if mag <= 0 or eq_lat < -90 or eq_lat > 90 or eq_lng < -180 or eq_lng > 180:
                continue

            list_event = {
                "type": "eew",
                "api": msg_type,
                "HypoCenter": eq_loc,
                "Magnitude": mag,
                "Latitude": eq_lat,
                "Longitude": eq_lng,
                "Depth": depth,
                "EventID": event_id,
            }
            event_results = []
            for loc in SharedState.get_config():
                local_intensity, ires = calc_intensity_detail(loc, eq_lat, eq_lng, mag, depth, event_time)
                distance = ires["dist_km"]
                countdown = int(ires["r_used_km"] / S_WAVE_SPEED)
                event_results.append({
                    "strategy": loc["name"],
                    "distance_km": round(distance, 1),
                    "local_intensity": round(local_intensity, 1),
                    "countdown_s": countdown,
                    "pga_cm_s2": ires["pga_cm_s2"],
                    "pgv_cm_s": ires["pgv_cm_s"],
                    "zone": ires["zone"],
                    "vs30": ires["vs30"],
                    "far_field": ires["far_field"],
                    "r_used_km": ires["r_used_km"],
                    "source_model": ires["source_model"],
                    "rupture_km": ires["rupture_km"],
                    "triggered": False,  # 列表数据仅记录，不触发预警
                })
                # 修复：此日志原先缩进在 for 循环外——配置为空时 loc/ires 未定义抛 NameError
                # 被 except 吞掉，导致该地震整条记录不落盘；非空时也只打印最后一个策略
                logger.info("计算链路: %s | %s", loc["name"], ires["chain"])
            log_earthquake_event(list_event, event_results)
            results_all.append(event_results)
        except Exception as e:
            logger.error("处理地震列表数据失败: %s", e)
    if results_all:
        SharedState.update_status({"last_data": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    return results_all


def process_event(event_data, dedup_key=None):
    msg_type = event_data.get("type", "unknown")
    event_results = []

    # 地震列表消息：仅记录，不触发预警
    if msg_type in ("cenc_eqlist", "jma_eqlist"):
        return process_eqlist(event_data)

    # 只处理 EEW 类型（兼容 eew / cenc_eew / jma_eew 等）
    if not is_eew_type(msg_type):
        return event_results

    api_source = event_data.get("api", msg_type)
    eq_lat = parse_magnitude(event_data.get("Latitude", 0))
    eq_lng = parse_magnitude(event_data.get("Longitude", 0))
    mag = parse_magnitude(event_data.get("Magnitude", event_data.get("Magunitude", event_data.get("Mag", 0))))
    mag, _mag_type = engine_normalize_magnitude(mag, api_source)
    eq_loc = event_data.get("HypoCenter") or event_data.get("Hypocenter") or event_data.get("Location") or "未知"
    depth = parse_depth(event_data.get("Depth", 0))
    event_id = str(event_data.get("EventID") or event_data.get("ID") or event_data.get("id") or "")
    is_final = bool(event_data.get("isFinal", False))
    is_cancel = bool(event_data.get("isCancel", False))
    event_time = event_time_epoch(event_data)

    if mag <= 0 or eq_lat < -90 or eq_lat > 90 or eq_lng < -180 or eq_lng > 180:
        logger.warning("跳过无效地震数据: %s M%.1f (%.2f, %.2f)", eq_loc, mag, eq_lat, eq_lng)
        return event_results

    # 同一事件按 EventID 去重（P2P/USGS 通过 dedup_key 传入）：
    # 后续报“重算并记录”，不重复推送（_should_push 控制）
    key = dedup_key or ("eew:" + event_id if event_id else None)
    is_repeat = bool(key) and key in processed_events
    if key:
        processed_events[key] = True
        _evict_oldest(processed_events, MAX_PROCESSED)
    if is_repeat:
        logger.info("EEW 后续报重算: %s (isFinal=%s)", key, is_final)

    # 震级抖动控制：早期报/最终报/大跳变采用，小抖动抑制
    if key:
        st = _event_state.get(key)
        if st is None:
            st = {"mag": mag, "reports": 1}
            _event_state[key] = st
        else:
            st["reports"] += 1
            ok, reason = engine_jitter_accept(st["mag"], mag, st["reports"], is_final)
            if ok:
                if abs(mag - st["mag"]) >= 0.001:
                    logger.info("震级更新采用: %.2f -> %.2f (%s)", st["mag"], mag, reason)
                st["mag"] = mag
            else:
                logger.info("震级抖动抑制: %.2f -> %.2f 未采用 (%s)", st["mag"], mag, reason)
                mag = st["mag"]
        if len(_event_state) > 500:
            _evict_oldest(_event_state, 500)

    if is_cancel:
        logger.info("EEW 取消报跳过: %s", eq_loc)
        return event_results

    logger.info("EEW [%s]: %s M%.1f(%s) depth=%skm%s", api_source, eq_loc, mag, _mag_type, depth, " (最终报)" if is_final else "")
    log_ws_event("INFO", "EEW [{}]: {} M{}({}) depth={}km{}".format(api_source, eq_loc, mag, _mag_type, depth, " (最终报)" if is_final else ""))

    for loc in SharedState.get_config():
        local_intensity, ires = calc_intensity_detail(
            loc, eq_lat, eq_lng, mag, depth, event_time,
            report_no=(st["reports"] if key and st else None), is_final=is_final,
            event_key=(key or event_id or None))
        distance = ires["dist_km"]
        countdown = int(ires["r_used_km"] / S_WAVE_SPEED)
        min_i = float(loc["MIN_INTENSITY"])
        max_i = float(loc["MAX_INTENSITY"])
        max_distance = float(loc.get("MAX_DISTANCE_KM", MAX_DISTANCE_KM))
        triggered = (min_i <= local_intensity <= max_i or (ires["r_used_km"] < 50 and min_i <= local_intensity)) and countdown > 0 and distance <= max_distance
        event_results.append({
            "strategy": loc["name"],
            "distance_km": round(distance, 1),
            "local_intensity": round(local_intensity, 1),
            "countdown_s": countdown,
            "pga_cm_s2": ires["pga_cm_s2"],
            "pgv_cm_s": ires["pgv_cm_s"],
            "zone": ires["zone"],
            "vs30": ires["vs30"],
            "far_field": ires["far_field"],
            "r_used_km": ires["r_used_km"],
            "source_model": ires["source_model"],
            "rupture_km": ires["rupture_km"],
            "triggered": triggered,
        })
        if triggered and _should_push(key, loc["name"]):
            logger.info("触发预警: %s, 距离%.0fkm, 预估烈度%.1f(分区%s Vs30%.0f PGA%.3fcm/s²), 倒计时%ds",
                        loc["name"], distance, local_intensity, ires["zone"], ires["vs30"], ires["pga_cm_s2"], countdown)
            trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc, eq_lat, eq_lng, depth,
                               distance_km=distance, engine_detail=ires)
        logger.info("计算链路: %s | %s", loc["name"], ires["chain"])

    SharedState.update_status({"last_event": "{} M{}".format(eq_loc, mag)})
    log_earthquake_event(event_data, event_results, is_final=is_final)
    # 实测台站对照库：记录本次事件预测快照（供后续与台站实测做延迟对比）
    if _append_prediction_snapshot is not None:
        try:
            _append_prediction_snapshot(
                key or event_id or ("eew:%.2f,%.2f" % (eq_lat, eq_lng)),
                eq_lat, eq_lng, mag, depth, event_results, time_epoch=event_time)
        except Exception as e:
            logger.warning("预测快照记录失败: %s", e)

    return event_results

# ==== 主 wolfx WebSocket 循环 ====
WOLFX_WATCHDOG_S = 150.0   # 文档保证服务端每分钟发心跳；连续 ~2 个周期无任何消息即视为僵尸连接

def wolfx_loop():
    reconnect_count = 0
    backoff, max_backoff = 5, 600   # 连续失败时指数退避(5→600s)，此前固定 5s 会对上游故障形成重连风暴
    while True:
        ws = None
        try:
            logger.info("正在连接 wolfx WebSocket: %s", WS_URL)
            log_ws_event("INFO", "正在连接 {}".format(WS_URL))
            ws = create_connection(WS_URL, timeout=30, header={"User-Agent": "Mozilla/5.0"})
            ws.sock.settimeout(75)
            reconnect_count += 1
            backoff = 5
            last_msg_ts = time.time()
            _wolfx_status.update({"ws_connected": True, "ws_error": "", "ws_reconnects": reconnect_count})
            with _backup_lock:
                _backup_source["name"] = None   # 主源恢复，接管标记随之失效
            SharedState.update_status({"ws_connected": True, "ws_error": "", "ws_reconnects": reconnect_count, "last_connect": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "backup_active": False, "backup_source": ""})
            log_ws_event("INFO", "连接成功 (第{}次)".format(reconnect_count))
            logger.info("wolfx 连接成功 (第%d次)", reconnect_count)
            
            while True:
                try:
                    result = ws.recv()
                except (socket.timeout, TimeoutError):
                    # 读超时≠断线；但长时间收不到任何消息（含心跳）说明 TCP 可能已半开僵死，
                    # 此前只会无限 continue 空转。主动断开触发重连。
                    if time.time() - last_msg_ts > WOLFX_WATCHDOG_S:
                        log_ws_event("WARN", "wolfx {}s 内无任何消息(含心跳)，主动重连".format(int(WOLFX_WATCHDOG_S)))
                        raise Exception("watchdog: no message for %ds" % int(WOLFX_WATCHDOG_S))
                    continue
                except Exception:
                    raise
                
                last_msg_ts = time.time()
                if not result:
                    logger.warning("收到 WebSocket close 帧")
                    raise Exception("Server closed connection")
                
                if "heartbeat" in result:
                    try:
                        ws.send("ping")
                    except Exception:
                        pass
                    continue
                
                SharedState.update_status({"last_data": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
                try:
                    event_data = json.loads(result)
                    if not isinstance(event_data, dict):
                        log_ws_event("WARN", "wolfx 收到非JSON消息: {}".format(str(result)[:200]))
                        continue
                    msg_type = event_data.get("type", "unknown")
                    log_ws_event("INFO", "wolfx 收到消息: type={}, len={}".format(msg_type, len(result)))
                    logger.info("wolfx 收到消息: type=%s len=%d", msg_type, len(result))
                    process_event(event_data)
                except json.JSONDecodeError:
                    log_ws_event("WARN", "wolfx 收到无法解析的消息: {}".format(str(result)[:200]))
                    
        except Exception as e:
            _wolfx_status.update({"ws_connected": False, "ws_error": str(e)[:200]})
            SharedState.update_status({"ws_connected": False, "ws_error": str(e)[:200]})
            log_ws_event("ERROR", "连接异常: {}: {}".format(type(e).__name__, e))
            logger.error("wolfx 异常: %s\n%s", e, traceback.format_exc())
        finally:
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass
        
        logger.info("等待 %d 秒后重连...", backoff)
        time.sleep(backoff)
        backoff = min(backoff * 2, max_backoff)

# ==== P2P 备用 ====
def p2p_loop():
    backoff, max_backoff = 30, 600
    while True:
        ws = None
        try:
            logger.info("[P2P] 正在连接: %s", P2P_URL)
            ws = create_connection(P2P_URL, timeout=30)
            ws.sock.settimeout(300)  # 5分钟读超时，避免create_connection的30s导致频繁重连
            logger.info("[P2P] 连接成功")
            backoff = 30
            if not _wolfx_status.get("ws_connected"):
                _claim_backup("P2P")
            
            while True:
                try:
                    result = ws.recv()
                except (socket.timeout, TimeoutError):
                    # P2P 静默期读超时：保持连接继续等，而不是断开重连（此前每 ~5 分钟自断一次）
                    continue
                if not result:
                    continue
                data = json.loads(result)
                if data.get("code") == 551:
                    eq = data.get("earthquake", {})
                    h = eq.get("hypocenter", {}) or {}
                    eq_lat, eq_lng = h.get("latitude", 0), h.get("longitude", 0)
                    mag = h.get("magnitude", 0)
                    eq_loc = h.get("name") or "日本近海"
                    eq_depth = h.get("depth", 0)
                    if eq_lat == 0 and eq_lng == 0:
                        continue
                    # 主源在线时跳过备份源
                    if _wolfx_status.get("ws_connected"):
                        continue
                    logger.info("[P2P] 地震: %s M%.1f depth=%skm", eq_loc, mag, eq_depth)
                    event_data = {"type":"eew","api":"p2pquake","Location":eq_loc,"Mag":mag,"Latitude":eq_lat,"Longitude":eq_lng,"Depth":eq_depth, "time": eq.get("time")}
                    # 字段可能为 None：{:.2f} 格式化 None 会抛 ValueError 并拖垮整个 P2P 连接
                    dedup_key = "p2p:{}|{:.2f}|{:.2f}".format(eq.get("time", ""), float(eq_lat or 0), float(eq_lng or 0))
                    process_event(event_data, dedup_key=dedup_key)
                    SharedState.update_status({"last_data": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "last_event": "{} M{}".format(eq_loc, mag)})
                    _claim_backup("P2P")
        except Exception as e:
            if "429" in str(e) or "1015" in str(e):
                logger.warning("[P2P] Cloudflare 限流，延长等待")
                backoff = max(backoff * 3, 60)
            logger.error("[P2P] 异常: %s", e)
            time.sleep(backoff)
            backoff = min(backoff * 2, max_backoff)
        finally:
            if ws:
                try: ws.close()
                except: pass
            # 连接断开：释放自己持有的接管标记（防止 backup_active 卡 True 压制健康告警）
            if not _wolfx_status.get("ws_connected"):
                _release_backup("P2P")

# ==== USGS 备用 ====
def usgs_loop():
    while True:
        time.sleep(10)
        # 主源在线时跳过备份源
        if _wolfx_status.get("ws_connected"):
            continue
        try:
            resp = requests.get(USGS_API, timeout=10)
            ok = (resp.status_code == 200)
        except Exception as e:
            logger.error("[USGS] 异常: %s", e)
            ok = False
        if not ok:
            # 拉取失败：若接管方是自己则释放标记，让健康监控如实反映"所有源均无数据"
            _release_backup("USGS")
            continue
        _claim_backup("USGS")
        try:
            for feature in resp.json().get("features", []):
                props = feature.get("properties", {})
                coords = feature.get("geometry", {}).get("coordinates", [0,0,0])
                if time.time() - props.get("time",0)/1000 > 300:
                    continue
                event_data = {
                    "type": "eew",
                    "api": "usgs",
                    "Location": props.get("place", ""),
                    "Mag": props.get("mag", 0),
                    "Latitude": coords[1],
                    "Longitude": coords[0],
                    "Depth": coords[2] if len(coords) > 2 else 0,
                    "time": props.get("time", 0) / 1000.0,
                }
                dedup_key = "usgs:{}".format(feature.get("id", ""))
                process_event(event_data, dedup_key=dedup_key)
        except Exception as e:
            logger.error("[USGS] 解析/处理异常: %s", e)

# ==== 启动 ====
_wolfx_status = {"ws_connected": False, "ws_error": "", "ws_reconnects": 0}  # 供心跳线程读取

def status_heartbeat():
    """每30秒向monitor同步一次完整采集状态（含备用源标记），防止monitor重启后状态丢失。
    此前只同步 _wolfx_status 三个键，backup_active/backup_source 一旦写过便永远留在 monitor 侧。"""
    while True:
        time.sleep(30)
        with _backup_lock:
            snap = dict(_wolfx_status)
            snap["backup_active"] = _backup_source["name"] is not None
            snap["backup_source"] = _backup_source["name"] or ""
        SharedState.update_status(snap)

if __name__ == "__main__":
    logger.info("=== ws_server 启动 ===")
    threading.Thread(target=_status_report_worker, daemon=True, name="status-reporter").start()
    threading.Thread(target=p2p_loop, daemon=True, name="p2p-backup").start()
    threading.Thread(target=usgs_loop, daemon=True, name="usgs-backup").start()
    threading.Thread(target=status_heartbeat, daemon=True, name="status-hb").start()
    # USGS 机制解延迟更新（延迟几分钟后拉取，按 50km/10min/0.5级 匹配覆盖断层走向）
    start_usgs_mech_poller(
        engine_module,
        min_mag=5.0, delay_s=180, poll_s=60, lookback_h=3.0,
        on_update=lambda n: SharedState.update_status({"usgs_mech_updated": n}),
    )
    wolfx_loop()
