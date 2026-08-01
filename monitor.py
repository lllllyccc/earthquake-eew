import psutil
import json
import math
import requests
import os
import time
import logging
import threading
from html import escape
from datetime import datetime
import socket
import traceback
import sys
from urllib.parse import urlencode
from websocket import create_connection
from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intensity_engine as engine_module
from intensity_engine import (
    estimate_intensity as engine_estimate_intensity,
    grid_intensity as engine_grid_intensity,
    prune_bounds as engine_prune_bounds,
    normalize_magnitude as engine_normalize_magnitude,
    apply_config as engine_apply_config,
    engine_params as engine_params,
)
from usgs_mechanism import start_poller as start_usgs_mech_poller
from usgs_mechanism import event_time_epoch

engine_apply_config()  # 读取 engine_config.json（环境变量优先）

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(os.path.expanduser("~/earthquake-eew/earthquake.log"), encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("eew")

CONFIG_PATH = os.path.expanduser("~/earthquake-eew/config.json")
SERVER_PORT = int(os.environ.get("EEW_PORT", "8090"))
_config_lock = threading.Lock()

ws_status = {
    "connected": False,
    "last_connect": None,
    "last_data": None,
    "last_event": None,
    "reconnect_count": 0,
    "error": None
}

backup_status = {
    "active": False,
    "source": "",
    "last_check": None,
    "last_event_id": None
}

mech_status = {"last_check": None, "updated": 0}

processed_events = set()
MAX_PROCESSED_EVENTS = 1000

# ==================== 1. 配置读写逻辑 ====================
def load_config():
    default = [
        {
            "id": 1, 
            "name": "攀枝花东区 (微震轻感)", 
            "MY_LAT": 26.57, 
            "MY_LNG": 101.71, 
            "MIN_INTENSITY": 1.0, 
            "MAX_INTENSITY": 2.9,
            "MAX_DISTANCE_KM": 1000.0,
            "SOUND_TYPE": "electronic",
            "CALL_DURATION": "0",
            "PUSH_URL": "",
            "PANEL_URL": ""
        }
    ]
    with _config_lock:
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                    cfg = json.load(f)
                    for c in cfg:
                        if "MAX_INTENSITY" not in c:
                            c["MAX_INTENSITY"] = 12.0
                        if "MAX_DISTANCE_KM" not in c:
                            c["MAX_DISTANCE_KM"] = 1000.0
                        c.setdefault("PANEL_URL", "")
                    return cfg
            except Exception as e:
                logger.error("读取配置文件失败: %s", e)
        return default

def save_config(config_data):
    with _config_lock:
        try:
            with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
                json.dump(config_data, f, indent=4, ensure_ascii=False)
        except Exception as e:
            logger.error("保存配置文件失败: %s", e)

# ==================== 2. 核心计算与烈度区间判定 ====================
P_WAVE_SPEED = 6.0
S_WAVE_SPEED = 3.5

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


def calc_intensity_detail(loc, eq_lat, eq_lng, mag, depth, event_time=None):
    """调用新引擎评估单点烈度，返回 (local_intensity, detail_dict)。
    detail 含 pga/pgv/zone/vs30 等字段，供日志与事件记录使用。"""
    res = engine_estimate_intensity(
        mag, eq_lat, eq_lng, depth or 0,
        float(loc["MY_LAT"]), float(loc["MY_LNG"]),
        zone=loc.get("ZONE") or None,
        event_time=event_time,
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
        logger.warning("策略 %s 未配置 PUSH_URL，跳过推送", loc_cfg.get("name"))
        return False
    
    sound_type = loc_cfg.get("SOUND_TYPE", "alarm")
    call_duration = loc_cfg.get("CALL_DURATION", "0")
    
    if sound_type == "normal":
        level = "passive"
        sound = ""
        call = "0"
    elif call_duration == "1":
        level = "critical"
        sound = sound_type
        call = "1"
    else:
        level = "active"
        sound = sound_type
        call = "0"

    if is_test:
        level = "active"
        sound = sound_type if sound_type != "normal" else "electronic"
        call = "0"
    
    url = f"{base_push_url}/{title}/{body}"
    panel_base = (loc_cfg.get("PANEL_URL") or "https://eew.example.com").rstrip("/")
    kappa = 0.0
    mech = 0
    fault = ""
    cands_json = ""
    p6 = 0.0
    if engine_detail:
        try:
            kappa = float(engine_detail.get("envelope_factor") or 0)
            mech = 1 if engine_detail.get("mechanism_used") else 0
            fault = str(engine_detail.get("fault_name") or "")
            p6 = float(engine_detail.get("p_ge_6") or 0)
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
        'kappa': kappa, 'mech': mech, 'fault': fault, 'cands': cands_json, 'p6': p6,
    })
    detail_url = f"{panel_base}/event?{detail_qs}"
    params = {
        "level": level,
        "volume": "5", "group": "Earthquake",
        "sound": sound,
        "call": call,
        "url": detail_url
    }
    try: 
        res = requests.get(url, params=params, timeout=10)
        if res.status_code == 200:
            logger.info("预警推送成功: %s, 烈度 %.1f", loc_cfg["name"], intensity)
        else:
            logger.warning("预警推送失败: %s, HTTP %d", loc_cfg["name"], res.status_code)
        return res.status_code == 200
    except Exception as e:
        logger.error("预警推送异常: %s - %s", loc_cfg["name"], e)
        return False

WS_LOG_PATH = os.path.expanduser("~/earthquake-eew/ws_connection.log")

def log_ws_event(level, message):
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [{level}] {message}\n"
        with open(WS_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line)
        with open(WS_LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > 1000:
            with open(WS_LOG_PATH, "w", encoding="utf-8") as f:
                f.writelines(lines[-500:])
    except Exception as e:
        logger.error("写入WS日志失败: %s", e)

def process_eew_data(raw_message):
    """处理地震预警数据，提取出来供 wolfx 和 P2P 共用"""
    event_data = json.loads(raw_message)
    msg_type = event_data.get("type", "unknown")
    
    if msg_type not in ("heartbeat", "pong"):
        log_ws_event("INFO", f"收到数据: type={msg_type}")
    
    if msg_type == "eew":
        api_source = event_data.get("api", msg_type)
        locations_list = load_config()
        
        eq_lat = float(event_data.get("Latitude", 0))
        eq_lng = float(event_data.get("Longitude", 0))
        mag = float(event_data.get("Magnitude", event_data.get("Mag", 0)))
        mag, _mag_type = engine_normalize_magnitude(mag, api_source)
        eq_loc = event_data.get("HypoCenter", event_data.get("Location", "未知"))
        depth = float(event_data.get("Depth", 0) or 0)
        logger.info("收到EEW [%s]: %s %.1f级 (%.2f, %.2f) 深度%skm", api_source, eq_loc, mag, eq_lat, eq_lng, depth)
        event_time = event_time_epoch(event_data)
        
        event_results = []
        for loc in locations_list:
            local_intensity, ires = calc_intensity_detail(loc, eq_lat, eq_lng, mag, depth, event_time)
            distance = ires["dist_km"]
            countdown = int(ires["r_used_km"] / S_WAVE_SPEED)
            
            min_i = float(loc["MIN_INTENSITY"])
            max_i = float(loc["MAX_INTENSITY"])
            
            in_range = min_i <= local_intensity <= max_i
            is_close_quake = ires["r_used_km"] < 50 and min_i <= local_intensity
            triggered = (in_range or is_close_quake) and countdown > 0
            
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
                "triggered": triggered
            })
            
            if triggered:
                logger.info("触发预警: %s, 距离%.0fkm, 预估烈度%.1f(分区%s Vs30%.0f PGA%.3fcm/s²), 倒计时%ds",
                            loc["name"], distance, local_intensity, ires["zone"], ires["vs30"], ires["pga_cm_s2"], countdown)
                trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc, eq_lat, eq_lng, depth,
                                   distance_km=distance, engine_detail=ires)
            logger.info("计算链路: %s | %s", loc["name"], ires["chain"])
        
        log_earthquake_event(event_data, event_results)
        ws_status["last_event"] = f"{eq_loc} M{mag}"
    
    elif msg_type in ("cenc_eqlist", "jma_eqlist"):
        for key, eq_data in event_data.items():
            if not key.startswith("No"):
                continue
            try:
                event_id = eq_data.get("EventID", "")
                if event_id in processed_events:
                    continue
                
                eq_time = eq_data.get("time", "")
                if eq_time:
                    try:
                        from datetime import datetime as dt
                        eq_dt = dt.strptime(eq_time, "%Y-%m-%d %H:%M:%S")
                        if (datetime.now() - eq_dt).total_seconds() > 600:
                            processed_events.add(event_id)
                            continue
                    except Exception:
                        pass
                
                eq_lat = float(eq_data.get("latitude", 0))
                eq_lng = float(eq_data.get("longitude", 0))
                mag = float(eq_data.get("magnitude", 0))
                mag, _mag_type = engine_normalize_magnitude(mag, msg_type)
                eq_loc = eq_data.get("location", "未知")
                depth = float(eq_data.get("depth", 0) or 0)
                logger.info("收到地震信息 [%s]: %s M%.1f 深度%skm", msg_type, eq_loc, mag, depth)
                
                processed_events.add(event_id)
                if len(processed_events) > MAX_PROCESSED_EVENTS:
                    processed_events.clear()
                
                locations_list = load_config()
                event_results = []
                for loc in locations_list:
                    local_intensity, ires = calc_intensity_detail(loc, eq_lat, eq_lng, mag, depth)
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
                        "triggered": False
                    })
                    logger.info("计算链路: %s | %s", loc["name"], ires["chain"])
                
                list_event = {
                    "type": "eew",
                    "api": msg_type,
                    "HypoCenter": eq_loc,
                    "Magnitude": mag,
                    "Latitude": eq_lat,
                    "Longitude": eq_lng,
                    "Depth": depth
                }
                log_earthquake_event(list_event, event_results)
                ws_status["last_event"] = f"{eq_loc} M{mag}"
            except Exception as e:
                logger.error("处理地震列表数据失败: %s", e)


def earthquake_monitor_thread():
    """主数据源: wolfx.jp WebSocket (socket级别超时避免 settimeout bug)"""
    ws_url = "wss://ws-api.wolfx.jp/all_eew"
    reconnect_count = 0
    
    while True:
        ws = None
        try:
            logger.info("[Wolfx] 正在连接 WebSocket: %s", ws_url)
            log_ws_event("INFO", "正在连接 {}".format(ws_url))
            ws_status["error"] = None
            
            ws = create_connection(ws_url, timeout=30, header={"User-Agent": "Mozilla/5.0"})
            # 直接在底层 socket 设超时，不用 ws.settimeout()（它有bug）
            ws.sock.settimeout(75)  # 超过服务端 heartbeat 间隔(60s)
            
            ws_status["connected"] = True
            reconnect_count += 1
            ws_status["reconnect_count"] = reconnect_count
            ws_status["last_connect"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            log_ws_event("INFO", "连接成功 (第{}次)".format(reconnect_count))
            logger.info("[Wolfx] WebSocket 连接成功")
            
            while True:
                try:
                    result = ws.recv()
                except (socket.timeout, TimeoutError):
                    # socket 超时是正常的（heartbeat间隔~60s)，继续等待
                    continue
                except Exception:
                    # 其他异常视为连接断开
                    raise
                
                if not result:
                    # None 表示收到 WebSocket close frame
                    log_ws_event("WARN", "收到close帧，准备重连")
                    raise Exception("WebSocket closed by server")
                
                if "heartbeat" in result:
                    log_ws_event("DEBUG", "收到heartbeat")
                    continue
                
                ws_status["last_data"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                try:
                    process_eew_data(result)
                except Exception as e:
                    logger.error("处理 wolfx 数据失败: %s", e)
                    
        except BaseException as e:
            ws_status["connected"] = False
            ws_status["error"] = str(e)[:200]
            error_msg = "连接异常: {}: {}".format(type(e).__name__, e)
            log_ws_event("ERROR", error_msg)
            logger.error("[Wolfx] %s\n%s", error_msg, traceback.format_exc())
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
        finally:
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass
        
        logger.info("[Wolfx] 等待 5 秒后重连...")
        time.sleep(5)

# ==================== 备用数据源：轮询 USGS 地震 API ====================
def backup_polling_thread():
    USGS_API = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_hour.geojson"
    POLL_INTERVAL = 10
    
    while True:
        time.sleep(POLL_INTERVAL)
        
        if ws_status["connected"]:
            backup_status["active"] = False
            continue
        
        backup_status["active"] = True
        backup_status["source"] = "USGS"
        backup_status["last_check"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        try:
            resp = requests.get(USGS_API, timeout=10)
            if resp.status_code != 200:
                continue
            
            data = resp.json()
            features = data.get("features", [])
            
            for feature in features:
                eq_id = feature.get("id", "")
                if eq_id == backup_status.get("last_event_id"):
                    continue
                
                props = feature.get("properties", {})
                coords = feature.get("geometry", {}).get("coordinates", [0, 0, 0])
                
                eq_lat = coords[1]
                eq_lng = coords[0]
                mag = props.get("mag", 0)
                mag, _mag_type = engine_normalize_magnitude(mag, "usgs_backup")
                eq_loc = props.get("place", "未知")
                eq_time = props.get("time", 0) / 1000
                eq_depth = coords[2] if len(coords) > 2 else 0
                
                if time.time() - eq_time > 300:
                    continue
                
                backup_status["last_event_id"] = eq_id
                backup_status["active"] = True
                
                logger.info("[备用源] 收到地震数据: %s M%.1f (%.2f, %.2f)", eq_loc, mag, eq_lat, eq_lng)
                
                locations_list = load_config()
                event_results = []
                for loc in locations_list:
                    local_intensity, ires = calc_intensity_detail(loc, eq_lat, eq_lng, mag, eq_depth, event_time=eq_time)
                    distance = ires["dist_km"]
                    countdown = int(ires["r_used_km"] / S_WAVE_SPEED)
                    
                    min_i = float(loc["MIN_INTENSITY"])
                    max_i = float(loc["MAX_INTENSITY"])
                    
                    in_range = min_i <= local_intensity <= max_i
                    is_close_quake = ires["r_used_km"] < 50 and min_i <= local_intensity
                    triggered = (in_range or is_close_quake) and countdown > 0
                    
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
                        "triggered": triggered
                    })
                    
                    if triggered:
                        logger.info("[备用源] 触发预警: %s, 距离%.0fkm, 预估烈度%.1f(分区%s Vs30%.0f PGA%.3fcm/s²)",
                                    loc["name"], distance, local_intensity, ires["zone"], ires["vs30"], ires["pga_cm_s2"])
                        trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc, eq_lat, eq_lng,
                                           distance_km=distance, engine_detail=ires)
                    logger.info("计算链路: %s | %s", loc["name"], ires["chain"])
                
                backup_event = {
                    "type": "eew",
                    "api": "usgs_backup",
                    "Location": eq_loc,
                    "Mag": mag,
                    "Latitude": eq_lat,
                    "Longitude": eq_lng,
                    "Depth": eq_depth
                }
                log_earthquake_event(backup_event, event_results)
                ws_status["last_event"] = f"{eq_loc} M{mag}"
                ws_status["last_data"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                
        except Exception as e:
            logger.error("[备用源] 轮询异常: %s", e)

# ==================== 备用数据源：P2P 地震情报 WebSocket ====================
def p2pquake_websocket_thread():
    P2P_WS_URL = "wss://api.p2pquake.net/v2/ws"
    backoff = 30       # 初始退避 30 秒，避免 Cloudflare 429
    max_backoff = 600  # 最大退避 10 分钟
    
    while True:
        ws = None
        try:
            logger.info("[P2P] 正在连接: %s", P2P_WS_URL)
            ws = create_connection(P2P_WS_URL, timeout=30)
            logger.info("[P2P] 连接成功")
            backoff = 30
            
            if not ws_status["connected"]:
                backup_status["active"] = True
                backup_status["source"] = "P2P"
                backup_status["last_check"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            
            while True:
                result = ws.recv()
                if not result:
                    continue
                
                data = json.loads(result)
                
                if data.get("code") == 551:
                    eq = data.get("earthquake", {})
                    hypocenter = eq.get("hypocenter", {})
                    
                    eq_lat = hypocenter.get("latitude", 0)
                    eq_lng = hypocenter.get("longitude", 0)
                    mag = hypocenter.get("magnitude", 0)
                    mag, _mag_type = engine_normalize_magnitude(mag, "p2pquake")
                    eq_loc = hypocenter.get("name", "日本近海")
                    eq_depth = hypocenter.get("depth", 0)
                    max_scale = eq.get("maxScale", 0)
                    
                    if eq_lat == 0 and eq_lng == 0:
                        continue
                    
                    logger.info("[P2P] 收到地震: %s M%.1f (%.2f, %.2f)", eq_loc, mag, eq_lat, eq_lng)
                    
                    if ws_status["connected"]:
                        continue
                    
                    backup_status["active"] = True
                    backup_status["source"] = "P2P"
                    backup_status["last_check"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    
                    locations_list = load_config()
                    event_results = []
                    event_time = event_time_epoch(eq)
                    for loc in locations_list:
                        local_intensity, ires = calc_intensity_detail(loc, eq_lat, eq_lng, mag, eq_depth, event_time)
                        distance = ires["dist_km"]
                        countdown = int(ires["r_used_km"] / S_WAVE_SPEED)
                        
                        min_i = float(loc["MIN_INTENSITY"])
                        max_i = float(loc["MAX_INTENSITY"])
                        
                        in_range = min_i <= local_intensity <= max_i
                        is_close_quake = ires["r_used_km"] < 50 and min_i <= local_intensity
                        triggered = (in_range or is_close_quake) and countdown > 0
                        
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
                            "triggered": triggered
                        })
                        
                        if triggered:
                            logger.info("[P2P] 触发预警: %s, 距离%.0fkm, 预估烈度%.1f(分区%s Vs30%.0f PGA%.3fcm/s²)",
                                        loc["name"], distance, local_intensity, ires["zone"], ires["vs30"], ires["pga_cm_s2"])
                            trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc, eq_lat, eq_lng,
                                               distance_km=distance, engine_detail=ires)
                        logger.info("计算链路: %s | %s", loc["name"], ires["chain"])
                    
                    p2p_event = {
                        "type": "eew",
                        "api": "p2pquake",
                        "Location": eq_loc,
                        "Mag": mag,
                        "Depth": eq_depth,
                        "Latitude": eq_lat,
                        "Longitude": eq_lng
                    }
                    log_earthquake_event(p2p_event, event_results)
                    ws_status["last_event"] = f"{eq_loc} M{mag}"
                    ws_status["last_data"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    
        except Exception as e:
            if backup_status.get("active") and backup_status.get("source") == "P2P":
                backup_status["active"] = False
            
            err_str = str(e)
            # 检测 Cloudflare 429 限流，尊重 Retry-After
            retry_after = None
            if "429" in err_str or "1015" in err_str:
                logger.warning("[P2P] 被 Cloudflare 限流 (429)，延长等待时间")
                backoff = max(backoff * 3, 60)  # 限流时至少等 60 秒
            
            logger.error("[P2P] 连接异常: %s", e)
            logger.info("[P2P] 等待 %d 秒后重连...", backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, max_backoff)
        finally:
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass

# ==================== 3. 升级版分级控制面板 ====================
app = FastAPI()

@app.on_event("startup")
def _start_background_threads():
    """后台线程已移至 ws_server.py 独立进程运行"""
    # USGS 机制解延迟更新（本进程的面板/网格计算也要用到，独立注册一份）
    start_usgs_mech_poller(
        engine_module,
        min_mag=5.0, delay_s=180, poll_s=60, lookback_h=3.0,
    )
    logger.info("monitor Web 面板已启动 (数据采集由 ws-server 进程负责)")

# ==== ws_server.py 需要的 API ====
from pydantic import BaseModel

class WsStatusUpdate(BaseModel):
    ws_connected: bool | None = None
    ws_error: str | None = None
    ws_reconnects: int | None = None
    ws_last_data: str | None = None
    last_event: str | None = None
    last_connect: str | None = None
    last_data: str | None = None
    backup_active: bool | None = None
    backup_source: str | None = None
    last_check: str | None = None
    usgs_mech_updated: int | None = None

@app.post("/api/ws_status")
def update_ws_status(data: WsStatusUpdate):
    """ws_server 通过此接口更新共享状态"""
    d = data.model_dump(exclude_none=True)
    key_map = {
        "ws_connected": "connected",
        "ws_error": "error",
        "ws_reconnects": "reconnect_count",
        "backup_active": "active",
        "backup_source": "source",
        "usgs_mech_updated": "updated",
    }
    for k, v in d.items():
        mapped = key_map.get(k, k)
        if mapped in ws_status:
            ws_status[mapped] = v
        elif mapped in backup_status:
            backup_status[mapped] = v
        elif mapped in mech_status:
            mech_status[mapped] = v
    return {"ok": True}

@app.get("/api/config")
def api_config():
    """ws_server 通过此接口读取监控配置"""
    return load_config()

# ==== 原有 API ====
@app.get("/api/status")
def api_status():
    return {
        "server_ok": True,
        "ws_connected": ws_status["connected"],
        "ws_last_data": ws_status.get("last_data"),
        "ws_last_event": ws_status.get("last_event"),
        "ws_error": ws_status.get("error"),
        "ws_reconnects": ws_status.get("reconnect_count", 0),
        "ws_source": ws_status.get("source", "websocket"),
        "backup_active": backup_status.get("active", False),
        "backup_source": backup_status.get("source", ""),
        "backup_last_check": backup_status.get("last_check"),
        "usgs_mech_updated": mech_status.get("updated", 0),
        "usgs_mech_last_check": mech_status.get("last_check"),
        "cpu": psutil.cpu_percent(),
        "memory": psutil.virtual_memory().percent
    }


@app.get("/api/intensity_grid")
def api_intensity_grid(mag: float, lat: float, lng: float, depth: float = 0,
                       lat1: float = None, lng1: float = None,
                       lat2: float = None, lng2: float = None,
                       res_km: float = 10.0, half_deg: float = 3.0):
    """网格化烈度批量计算（GB18306-2015 四分区衰减 + GB/T 17742-2020 仪器烈度）。
    不传 lat1/lng1/lat2/lng2 时按动态剪枝边界生成（M<7 圆形；M>=7 沿破裂走向膨胀矩形）。
    网格点数上限 40000，超出自动调粗分辨率，防止内存/响应超限。"""
    try:
        if None in (lat1, lng1, lat2, lng2):
            lat1, lng1, lat2, lng2 = engine_prune_bounds(mag, lat, lng, depth)
        lat1, lat2 = min(lat1, lat2), max(lat1, lat2)
        lng1, lng2 = min(lng1, lng2), max(lng1, lng2)
        # 网格点数上限保护：自动放大步长
        est = max(1, int((lat2 - lat1) * 111.0 / res_km)) * max(1, int((lng2 - lng1) * 111.0 / res_km))
        if est > 40000:
            res_km = res_km * (est / 40000.0) ** 0.5
        grid, meta = engine_grid_intensity(mag, lat, lng, depth, lat1, lng1, lat2, lng2, res_km=res_km)
        meta["magnitude"] = mag
        meta["depth"] = depth
        meta["epicenter"] = {"lat": lat, "lng": lng}
        meta["intensity"] = grid.tolist() if hasattr(grid, "tolist") else grid
        return meta
    except Exception as e:
        logger.error("网格烈度计算失败: %s", e)
        return {"error": str(e)}


def get_server_status():
    try:
        monitor_status = "✅ 运行中"
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', SERVER_PORT)) != 0:
                monitor_status = "❌ 已停止"
        
        return f"监控: {monitor_status} | CPU: {psutil.cpu_percent()}% | 内存: {psutil.virtual_memory().percent}%"
    except Exception as e:
        logger.error("获取服务器状态失败: %s", e)
        return "状态获取失败"
@app.get("/", response_class=HTMLResponse)
def index():
    cfgs = load_config()
    server_status = get_server_status()
    eng = engine_params()
    try:
        health = engine_module.engine_health()
    except Exception:
        health = {}
    engine_html = f"""
    <div class="strategy-card" style="margin-bottom:16px;">
        <div class="strategy-header">
            <div>
                <div class="strategy-name">引擎参数</div>
                <div class="strategy-meta">远场外推 {eng['FAR_FIELD_KM']:.0f}km · 无感截断 PGA/PGV {eng['PGA_FLOOR_CM_S2']:.2f}/{eng['PGV_FLOOR_CM_S']:.2f} cm/s²·cm/s · 剪枝烈度 {eng['PRUNE_INTENSITY']:.1f} · 分区缓冲 {eng['ZONE_BUFFER_KM']:.0f}km · 震级抖动(上修/下调) {eng['MAG_JUMP_TOLERANCE']:.1f}/{eng['MAG_DOWNGRADE_TOLERANCE']:.1f} · 断层搜索 {eng['FAULT_RADIUS_KM']:.0f}km · κ {eng['KAPPA_MIN']:.1f}~{eng['KAPPA_MAX']:.1f} · 机制解 {eng['MECH_MATCH_DIST_KM']:.0f}km/{eng['MECH_MATCH_TIME_S']:.0f}s/{eng['MECH_MATCH_MAG']:.1f}级 · σ合成上限 {eng['SIGMA_MAX']:.1f} · 健康: 断层库{health.get('faults', '?')}条 Vs30钻孔{'✓' if health.get('vs30_borehole') else '✗'}/全球{'✓' if health.get('vs30_global') else '✗'} ML{'有' if health.get('ml_model') else '无'}</div>
            </div>
        </div>
        <div class="strategy-body open">
            <div style="font-size:13px;color:var(--text2);padding:12px 14px;">
                调整方式：<code>engine_config.json</code> 或环境变量（环境变量优先）——
                FAR_FIELD_KM / PGA_FLOOR_CM_S2 / PRUNE_INTENSITY / NO_FEEL_INTENSITY /
                INTENSITY_FLOOR / ZONE_BUFFER_KM / MAG_JUMP_TOLERANCE / MAG_DOWNGRADE_TOLERANCE /
                FAULT_RADIUS_KM / FAULT_CANDIDATE_MAX / FAULT_PROB_SIGMA_KM / KAPPA_MIN / KAPPA_MAX /
                AZIMUTH_SIGMA_DEG / MECH_MATCH_DIST_KM / MECH_MATCH_TIME_S / MECH_MATCH_MAG / SUBDUCTION_PRIOR_MAG /
                PGV_FLOOR_CM_S / MAG_SIGMA / R_SIGMA_KM / SIGMA_EXTRA_DEEP / SIGMA_EXTRA_FAR
            </div>
        </div>
    </div>
    """
    cards_html = ""
    for c in cfgs:
        push_url_val = c.get("PUSH_URL", "")
        safe_name = escape(str(c['name']))
        cards_html += f"""
        <div class="strategy-card">
            <div class="strategy-header" onclick="toggleStrategy({c['id']})">
                <div>
                    <div class="strategy-name">{safe_name}</div>
                    <div class="strategy-meta">烈度 {c['MIN_INTENSITY']} – {c['MAX_INTENSITY']} · 距离≤{c.get('MAX_DISTANCE_KM', 1000.0)}km · {'防空警报' if c['SOUND_TYPE']=='alarm' else '电子音' if c['SOUND_TYPE']=='electronic' else '普通通知'} · {'持续呼叫' if c['CALL_DURATION']=='1' else '单次提醒'}</div>
                </div>
                <div class="strategy-actions">
                    <a href="/test/{c['id']}" class="btn btn-test" onclick="event.stopPropagation()">测试</a>
                    <a href="/delete/{c['id']}" class="btn btn-danger" onclick="event.stopPropagation(); return confirm('确定删除？')">删除</a>
                    <span id="chevron-{c['id']}" class="chevron">▾</span>
                </div>
            </div>
            <div id="strategy-{c['id']}" class="strategy-body">
                <div>
                <form action="/update/{c['id']}" method="post">
                    <div class="form-row">
                        <div class="form-group"><label>纬度</label><input type="number" step="0.0001" name="lat" value="{c['MY_LAT']}" required></div>
                        <div class="form-group"><label>经度</label><input type="number" step="0.0001" name="lng" value="{c['MY_LNG']}" required></div>
                    </div>
                    <div class="form-group"><label>Bark PUSH URL</label><input type="text" name="push_url" value="{push_url_val}" required></div>
                    <div class="form-group"><label>详情页地址</label><input type="text" name="panel_url" value="{c.get('PANEL_URL', '')}" placeholder="https://eew.example.com"><div style="font-size:12px;color:var(--text2);margin-top:4px;">点击推送通知跳转的详情页地址，留空使用默认 https://eew.example.com</div></div>
                    <div class="form-row">
                        <div class="form-group"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="{c['MIN_INTENSITY']}" required></div>
                        <div class="form-group"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="{c['MAX_INTENSITY']}" required></div>
                    </div>
                    <div class="form-group"><label>距离上限 (km)</label><input type="number" step="10" min="0" name="max_distance" value="{c.get('MAX_DISTANCE_KM', 1000.0)}" required><div style="font-size:12px;color:var(--text2);margin-top:4px;">超过该距离的地震不会触发预警</div></div>
                    <div class="form-row">
                        <div class="form-group">
                            <label>警报声音</label>
                            <select name="sound">
                                <option value="alarm" {"selected" if c['SOUND_TYPE']=='alarm' else ""}>防空警报</option>
                                <option value="electronic" {"selected" if c['SOUND_TYPE']=='electronic' else ""}>电子音</option>
                                <option value="normal" {"selected" if c['SOUND_TYPE']=='normal' else ""}>普通通知</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>持续呼叫</label>
                            <select name="call">
                                <option value="0" {"selected" if c['CALL_DURATION']=='0' else ""}>关闭</option>
                                <option value="1" {"selected" if c['CALL_DURATION']=='1' else ""}>开启</option>
                            </select>
                        </div>
                    </div>
                    <button type="submit" class="btn btn-primary" style="padding:10px 20px;">保存修改</button>
                </form>
                </div>
            </div>
        </div>
        """

    return f"""
    <!DOCTYPE html>
    <html lang="zh-CN">
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
        <title>控制台 — 地震预警</title>
        <style>
            :root {{
                --blue: #007AFF; --red: #FF3B30; --orange: #FF9500;
                --green: #34C759; --teal: #5AC8FA; --indigo: #5856D6;
                --gray: #8E8E93; --gray2: #AEAEB2; --gray3: #C7C7CC;
                --gray4: #D1D1D6; --gray5: #E5E5EA; --gray6: #F2F2F7;
                --bg: #F2F2F7; --bg-card: #FFFFFF;
                --text: #000000; --text2: rgba(60,60,67,0.6); --text3: rgba(60,60,67,0.3);
                --sep: rgba(60,60,67,0.12);
                --shadow-sm: 0 1px 3px rgba(0,0,0,0.04);
                --shadow-md: 0 4px 14px rgba(0,0,0,0.08);
                --shadow-lg: 0 8px 30px rgba(0,0,0,0.12);
                --radius-sm: 8px; --radius-md: 12px; --radius-lg: 16px; --radius-xl: 20px;
            }}
            *, *::before, *::after {{ margin: 0; padding: 0; box-sizing: border-box; }}
            html {{ font: 100%/1.5 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", "PingFang SC", sans-serif; -webkit-font-smoothing: antialiased; }}
            body {{ background: var(--bg); color: var(--text); min-height: 100vh; }}

            /* ── Navigation · Frosted Glass ── */
            nav {{
                position: sticky; top: 0; z-index: 100;
                background: rgba(242,242,247,0.72);
                backdrop-filter: blur(20px) saturate(180%);
                -webkit-backdrop-filter: blur(20px) saturate(180%);
                border-bottom: 0.5px solid var(--sep);
            }}
            .nav-inner {{
                max-width: 860px; margin: 0 auto; padding: 0 24px;
                display: flex; align-items: center; justify-content: space-between;
                height: 52px;
            }}
            .nav-brand {{
                font-size: 17px; font-weight: 590; letter-spacing: -0.02em;
                color: var(--red); display: flex; align-items: center; gap: 6px;
            }}
            .nav-brand .dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--red); }}
            .nav-links {{ display: flex; gap: 2px; }}
            .nav-link {{
                padding: 6px 14px; border-radius: 7px; text-decoration: none;
                font-size: 14px; font-weight: 450; color: var(--text2);
                transition: background 0.2s ease;
            }}
            .nav-link:hover {{ background: rgba(0,0,0,0.04); color: var(--text); }}
            .nav-link.active {{ background: rgba(0,0,0,0.08); color: var(--text); font-weight: 510; }}

            /* ── Layout ── */
            .main {{ max-width: 860px; margin: 0 auto; padding: 28px 24px 48px; }}

            /* ── Status Grid ── */
            .dashboard {{
                display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px;
                margin-bottom: 32px;
            }}
            .stat-card {{
                background: var(--bg-card); border-radius: var(--radius-lg);
                padding: 18px 16px; box-shadow: var(--shadow-sm);
                transition: box-shadow 0.3s cubic-bezier(0.25,0.1,0.25,1), transform 0.15s ease;
            }}
            .stat-card:hover {{ box-shadow: var(--shadow-md); transform: translateY(-1px); }}
            .stat-icon {{
                width: 32px; height: 32px; border-radius: 8px;
                display: flex; align-items: center; justify-content: center;
                font-size: 16px; margin-bottom: 10px;
            }}
            .stat-icon.green  {{ background: rgba(52,199,89,0.12); }}
            .stat-icon.blue   {{ background: rgba(0,122,255,0.10); }}
            .stat-icon.orange {{ background: rgba(255,149,0,0.12); }}
            .stat-icon.red    {{ background: rgba(255,59,48,0.10); }}
            .stat-value {{
                font-size: 20px; font-weight: 590; letter-spacing: -0.01em;
                color: var(--text); margin-bottom: 2px; line-height: 1.2;
            }}
            .stat-label {{ font-size: 12px; font-weight: 450; color: var(--text2); }}

            /* ── Section ── */
            .section {{ margin-bottom: 32px; }}
            .section-header {{
                display: flex; align-items: center; justify-content: space-between;
                margin-bottom: 16px;
            }}
            .section-title {{
                font-size: 22px; font-weight: 590; letter-spacing: -0.02em;
                color: var(--text); line-height: 1.2;
            }}

            /* ── Buttons ── */
            .btn {{
                display: inline-flex; align-items: center; justify-content: center;
                padding: 8px 18px; border-radius: var(--radius-sm);
                font-size: 14px; font-weight: 500; line-height: 1.4;
                text-decoration: none; cursor: pointer; border: none;
                transition: background 0.2s ease, transform 0.1s ease, opacity 0.2s ease;
                -webkit-tap-highlight-color: transparent;
            }}
            .btn:active {{ transform: scale(0.97); transition: transform 0.08s ease; }}
            .btn:hover {{ transition: background 0.2s ease; }}
            .btn-primary {{ background: var(--blue); color: #fff; }}
            .btn-primary:hover {{ opacity: 0.88; }}
            .btn-ghost {{ background: rgba(0,0,0,0.04); color: var(--text); }}
            .btn-ghost:hover {{ background: rgba(0,0,0,0.07); }}
            .btn-danger {{ color: var(--red); }}
            .btn-danger:hover {{ background: rgba(255,59,48,0.08); }}
            .btn-test {{ color: var(--orange); }}
            .btn-test:hover {{ background: rgba(255,149,0,0.08); }}

            /* ── Strategy Card ── */
            .strategy-card {{
                background: var(--bg-card); border-radius: var(--radius-lg);
                margin-bottom: 12px; overflow: hidden;
                box-shadow: var(--shadow-sm);
                transition: box-shadow 0.3s cubic-bezier(0.25,0.1,0.25,1);
            }}
            .strategy-card:hover {{ box-shadow: var(--shadow-md); }}
            .strategy-header {{
                padding: 16px 20px; display: flex; align-items: center;
                justify-content: space-between; cursor: pointer;
                transition: background 0.15s ease;
                -webkit-tap-highlight-color: transparent;
            }}
            .strategy-header:active {{ background: rgba(0,0,0,0.02); }}
            .strategy-name {{
                font-size: 15px; font-weight: 510; color: var(--text);
                letter-spacing: -0.01em;
            }}
            .strategy-meta {{
                font-size: 13px; font-weight: 400; color: var(--text2); margin-top: 2px;
            }}
            .strategy-actions {{ display: flex; align-items: center; gap: 6px; }}
            .strategy-actions .btn {{ padding: 5px 12px; font-size: 13px; border-radius: 6px; }}
            .chevron {{
                font-size: 11px; color: var(--text3); margin-left: 4px;
                transition: transform 0.35s cubic-bezier(0.25, 0.46, 0.45, 0.94);
                display: inline-flex; align-items: center;
            }}
            .chevron.open {{ transform: rotate(180deg); }}
            .strategy-body {{
                display: grid;
                grid-template-rows: 0fr;
                opacity: 0;
                transition: grid-template-rows 0.35s cubic-bezier(0.25, 0.46, 0.45, 0.94),
                            opacity 0.25s ease;
            }}
            .strategy-body > div {{ overflow: hidden; }}
            .strategy-body.open {{ grid-template-rows: 1fr; opacity: 1; }}
            .strategy-body form {{ display: flex; flex-direction: column; gap: 14px; padding-top: 16px; border-top: 1px solid var(--sep); }}

            /* ── Forms ── */
            .form-row {{ display: flex; gap: 12px; }}
            .form-row > div {{ flex: 1; }}
            .form-group {{ }}
            .form-group label {{
                display: block; font-size: 13px; font-weight: 500; color: var(--text2);
                margin-bottom: 6px; letter-spacing: -0.01em;
            }}
            .form-group input,
            .form-group select {{
                width: 100%; padding: 10px 14px;
                border: 1px solid var(--gray4); border-radius: var(--radius-sm);
                font-size: 15px; font-family: inherit; color: var(--text);
                background: var(--bg-card);
                transition: border-color 0.2s ease, box-shadow 0.2s ease;
                -webkit-appearance: none; appearance: none;
            }}
            .form-group select {{
                background-image: url("data:image/svg+xml,%3Csvg width='10' height='6' viewBox='0 0 10 6' fill='none' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M1 1l4 4 4-4' stroke='%238E8E93' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
                background-repeat: no-repeat; background-position: right 12px center;
                padding-right: 32px;
            }}
            .form-group input:focus,
            .form-group select:focus {{
                outline: none; border-color: var(--blue);
                box-shadow: 0 0 0 3px rgba(0,122,255,0.15);
            }}
            .form-group input::placeholder {{ color: var(--gray3); }}

            /* ── Add Form ── */
            .add-form {{
                display: grid;
                grid-template-rows: 0fr;
                opacity: 0;
                background: var(--bg-card); border-radius: var(--radius-lg);
                box-shadow: var(--shadow-sm);
                transition: grid-template-rows 0.4s cubic-bezier(0.25, 0.46, 0.45, 0.94),
                            opacity 0.3s ease;
            }}
            .add-form > div {{ overflow: hidden; }}
            .add-form.open {{ grid-template-rows: 1fr; opacity: 1; }}
            .add-form form {{ padding: 20px; }}

            /* ── Reduced Motion ── */
            @media (prefers-reduced-motion: reduce) {{
                *, *::before, *::after {{
                    animation-duration: 0.01ms !important; animation-iteration-count: 1 !important;
                    transition-duration: 0.01ms !important;
                }}
            }}

            /* ── Responsive ── */
            @media (max-width: 640px) {{
                .dashboard {{ grid-template-columns: repeat(2, 1fr); }}
                .form-row {{ flex-direction: column; }}
                .nav-inner {{ padding: 0 16px; }}
                .nav-link {{ padding: 6px 10px; font-size: 13px; }}
            }}
        </style>
    </head>
    <body>
        <nav>
            <div class="nav-inner">
                <div class="nav-brand"><span class="dot"></span>地震预警</div>
                <div class="nav-links">
                    <a href="/" class="nav-link active">控制台</a>
                    <a href="/map" class="nav-link">地图</a>
                    <a href="/logs" class="nav-link">日志</a>
                    <a href="/logs/ws" class="nav-link">连接</a>
                </div>
            </div>
        </nav>

        <div class="main">
            <div class="dashboard">
                <div class="stat-card">
                    <div class="stat-icon {'green' if ws_status['connected'] else ('orange' if backup_status.get('active') else 'red')}">🌐</div>
                    <div class="stat-value">{'wolfx.jp' if ws_status['connected'] else (backup_status.get('source', '备用') if backup_status.get('active') else '断开')}</div>
                    <div class="stat-label">数据源</div>
                </div>
                <div class="stat-card">
                    <div class="stat-icon blue">⟳</div>
                    <div class="stat-value">{ws_status.get('reconnect_count', 0)}</div>
                    <div class="stat-label">重连次数</div>
                </div>
                <div class="stat-card">
                    <div class="stat-icon orange">⚡</div>
                    <div class="stat-value">{len(cfgs)}</div>
                    <div class="stat-label">监控策略</div>
                </div>
                <div class="stat-card">
                    <div class="stat-icon green">⌬</div>
                    <div class="stat-value" style="font-size:14px; line-height:1.3;">{ws_status.get('last_event', '—')[:14] if ws_status.get('last_event') else '—'}</div>
                    <div class="stat-label">最近事件</div>
                </div>
            </div>

            <div class="section">
                <div class="section-header">
                    <span class="section-title">监控策略</span>
                    <button class="btn btn-primary" onclick="toggleAddForm()" style="padding:7px 16px; font-size:13px; border-radius:7px;">+ 添加</button>
                </div>

                <div id="addForm" class="add-form">
                    <div>
                    <form action="/add" method="post">
                        <div class="form-group">
                            <label>策略名称</label>
                            <input type="text" name="name" placeholder="如：成都 (微震轻感提醒)" required>
                        </div>
                        <div class="form-row">
                            <div class="form-group"><label>纬度</label><input type="number" step="0.0001" name="lat" placeholder="30.5728" required></div>
                            <div class="form-group"><label>经度</label><input type="number" step="0.0001" name="lng" placeholder="104.0668" required></div>
                        </div>
                        <div class="form-group">
                            <label>Bark PUSH URL</label>
                            <input type="text" name="push_url" placeholder="https://api.day.app/你的Key" required>
                        </div>
                        <div class="form-group">
                            <label>详情页地址</label>
                            <input type="text" name="panel_url" placeholder="https://eew.example.com">
                        </div>
                        <div class="form-row">
                            <div class="form-group"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="1.0" required></div>
                            <div class="form-group"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="12.0" required></div>
                        </div>
                        <div class="form-group"><label>距离上限 (km)</label><input type="number" step="10" min="0" name="max_distance" value="1000.0" required><div style="font-size:12px;color:var(--text2);margin-top:4px;">超过该距离的地震不会触发预警</div></div>
                        <div class="form-row">
                            <div class="form-group">
                                <label>警报声音</label>
                                <select name="sound">
                                    <option value="alarm">防空警报</option>
                                    <option value="electronic">电子音</option>
                                    <option value="normal">普通通知</option>
                                </select>
                            </div>
                            <div class="form-group">
                                <label>持续呼叫</label>
                                <select name="call">
                                    <option value="0">关闭</option>
                                    <option value="1">开启</option>
                                </select>
                            </div>
                        </div>
                        <button type="submit" class="btn btn-primary" style="width:100%; padding:12px;">确认添加</button>
                    </form>
                    </div>
                </div>

                {engine_html}
                {cards_html}
            </div>
        </div>

        <script>
        function toggleAddForm() {{
            var el = document.getElementById('addForm');
            el.classList.toggle('open');
            if (el.classList.contains('open')) {{
                el.querySelector('input[name="name"]').focus();
            }}
        }}
        function toggleStrategy(id) {{
            var body = document.getElementById('strategy-' + id);
            var chevron = document.getElementById('chevron-' + id);
            body.classList.toggle('open');
            chevron.classList.toggle('open');
        }}
        function updateDashboard() {{
            fetch('/api/status').then(function(r) {{ return r.json(); }}).then(function(data) {{
                var cards = document.querySelectorAll('.stat-card');
                if (cards.length >= 2) {{
                    var icon = cards[0].querySelector('.stat-icon');
                    var value = cards[0].querySelector('.stat-value');
                    if (data.ws_connected) {{
                        icon.className = 'stat-icon green';
                        value.textContent = 'wolfx.jp';
                    }} else if (data.backup_active) {{
                        icon.className = 'stat-icon orange';
                        value.textContent = data.backup_source || '备用';
                    }} else {{
                        icon.className = 'stat-icon red';
                        value.textContent = '断开';
                    }}
                    cards[1].querySelector('.stat-value').textContent = data.ws_reconnects;
                }}
            }}).catch(function() {{}});
        }}
        setInterval(updateDashboard, 10000);
        </script>
    </body>
    </html>
    """

# ==================== 新增：手动推送服务器状态接口 ====================
@app.get("/push_status")
def push_server_status():
    cfgs = load_config()
    if not cfgs:
        return HTMLResponse('<script>alert("推送失败：未配置任何监控策略！");window.location.href="/";</script>')
    
    unique_urls = set()
    for c in cfgs:
        base_push_url = c.get("PUSH_URL", "").strip()
        if base_push_url:
            unique_urls.add(base_push_url)
            
    if not unique_urls:
        return HTMLResponse('<script>alert("推送失败：配置中未找到有效的 PUSH API！");window.location.href="/";</script>')
    
    status_text = get_server_status()
    
    success_count = 0
    for base_push_url in unique_urls:
        title = "📊 服务器运行状态报告"
        body = f"【当前状态】{status_text}"
        url = f"{base_push_url}/{title}/{body}"
        params = {
            "group": "ServerStatus",
            "icon": "https://cdn-icons-png.flaticon.com/512/1810/1810673.png",
            "sound": "calm"
        }
        try:
            res = requests.get(url, params=params, timeout=10)
            if res.status_code == 200:
                success_count += 1
        except Exception as e:
            logger.error("推送服务器状态失败: %s", e)
            
    alert_msg = f"成功向 {success_count} 个独立设备推送了服务器状态！" if success_count > 0 else "推送失败，请检查 PUSH API 配置！"
    return HTMLResponse(f'<script>alert("{escape(alert_msg)}");window.location.href="/";</script>')
@app.post("/update/{loc_id}")
def update_loc(loc_id: int, lat: float = Form(...), lng: float = Form(...), min_intensity: float = Form(...), max_intensity: float = Form(...), max_distance: float = Form(...), sound: str = Form(...), call: str = Form(...), push_url: str = Form(...), panel_url: str = Form("")):
    cfgs = load_config()
    for c in cfgs:
        if c["id"] == loc_id:
            c["MY_LAT"] = lat
            c["MY_LNG"] = lng
            c["MIN_INTENSITY"] = min_intensity
            c["MAX_INTENSITY"] = max_intensity
            c["MAX_DISTANCE_KM"] = max_distance
            c["SOUND_TYPE"] = sound
            c["CALL_DURATION"] = call
            c["PUSH_URL"] = push_url
            c["PANEL_URL"] = panel_url
            break
    save_config(cfgs)
    return HTMLResponse(f'<script>alert("{escape("当前策略配置更新成功！")}");window.location.href="/";</script>')

@app.post("/add")
def add_loc(name: str = Form(...), lat: float = Form(...), lng: float = Form(...), min_intensity: float = Form(...), max_intensity: float = Form(...), max_distance: float = Form(...), sound: str = Form(...), call: str = Form(...), push_url: str = Form(...), panel_url: str = Form("")):
    cfgs = load_config()
    new_id = max([c["id"] for c in cfgs]) + 1 if cfgs else 1
    cfgs.append({
        "id": new_id, "name": name, "MY_LAT": lat, "MY_LNG": lng,
        "MIN_INTENSITY": min_intensity, "MAX_INTENSITY": max_intensity, "MAX_DISTANCE_KM": max_distance,
        "SOUND_TYPE": sound, "CALL_DURATION": call, "PUSH_URL": push_url, "PANEL_URL": panel_url
    })
    save_config(cfgs)
    logger.info("新增监控策略: %s (ID: %d)", name, new_id)
    return RedirectResponse(url="/", status_code=303)

@app.get("/delete/{loc_id}")
def delete_loc(loc_id: int):
    cfgs = load_config()
    deleted = [c for c in cfgs if c["id"] == loc_id]
    cfgs = [c for c in cfgs if c["id"] != loc_id]
    save_config(cfgs)
    if deleted:
        logger.info("删除监控策略: %s (ID: %d)", deleted[0]["name"], loc_id)
    return RedirectResponse(url="/", status_code=303)

@app.get("/test/{loc_id}")
def test_loc(loc_id: int):
    cfgs = load_config()
    for c in cfgs:
        if c["id"] == loc_id:
            success = trigger_bark_alert(location="[策略测试]", mag=6.0, intensity=(c["MIN_INTENSITY"] + c["MAX_INTENSITY"])/2 if c["MAX_INTENSITY"] < 12 else c["MIN_INTENSITY"], countdown=12, loc_cfg=c, is_test=True)
            alert_msg = f"【{c['name']}】分级策略测试已发送，请查收！" if success else "发送失败！"
            return HTMLResponse(f'<script>alert("{escape(alert_msg)}");window.location.href="/";</script>')
    return RedirectResponse(url="/", status_code=303)

EVENT_PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>地震预警详情</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  body { font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",sans-serif;
         background:#1C1C1E; color:#fff; min-height:100vh; padding:24px 20px 40px; }
  .header { display:flex; align-items:center; justify-content:space-between; margin-bottom:8px; }
  .title { font-size:22px; font-weight:700; }
  .badge { font-size:12px; padding:3px 10px; border-radius:999px; background:#FF3B30; color:#fff; font-weight:600; }
  .sub { color:#8E8E93; font-size:14px; margin-bottom:24px; }
  .card { background:#2C2C2E; border-radius:16px; padding:20px; margin-bottom:16px; }
  .countdown-box { text-align:center; padding:28px 20px 22px; }
  .countdown { font-size:96px; font-weight:800; line-height:1; font-variant-numeric:tabular-nums; color:#FF3B30; }
  .cd-label { font-size:14px; color:#8E8E93; margin-top:10px; }
  .cd-status { font-size:16px; color:#FF9500; margin-top:8px; min-height:22px; }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
  .item .k { font-size:12px; color:#8E8E93; margin-bottom:4px; }
  .item .v { font-size:17px; font-weight:600; }
  .item .v.small { font-size:13px; font-weight:500; line-height:1.55; color:#FFD60A; }
  .foot { text-align:center; font-size:12px; color:#636366; margin-top:8px; line-height:1.6; }
</style>
</head>
<body>
  <div class="header">
    <div class="title">🚨 地震预警</div>
    <div id="badge"></div>
  </div>
  <div class="sub" id="loc-line"></div>
  <div class="card countdown-box">
    <div class="countdown" id="cd">--</div>
    <div class="cd-label">预计到达倒计时（秒）</div>
    <div class="cd-status" id="cd-status">加载中...</div>
  </div>
  <div class="card">
    <div class="grid" id="grid"></div>
  </div>
  <div class="foot">数据为实时估算，请以官方发布信息为准，并立即采取避险措施。</div>
<script type="application/json" id="data">__DATA__</script>
<script>
(function () {
  var d = JSON.parse(document.getElementById('data').textContent);
  document.getElementById('loc-line').textContent = d.loc + (d.name ? ' · ' + d.name : '');
  var badge = document.getElementById('badge');
  if (d.test) { badge.textContent = '测试'; badge.className = 'badge'; }
  var items = [];
  function add(k, v) { items.push('<div class="item"><div class="k">' + k + '</div><div class="v">' + v + '</div></div>'); }
  function addSmall(k, v) { items.push('<div class="item"><div class="k">' + k + '</div><div class="v small">' + v + '</div></div>'); }
  add('震级', d.mag ? 'M' + d.mag.toFixed(1) : '—');
  add('预估烈度', d.intensity > 0 ? d.intensity.toFixed(1) + ' 级' : '—');
  add('距你距离', d.dist > 0 ? d.dist.toFixed(1) + ' km' : '—');
  add('震源深度', d.depth > 0 ? d.depth.toFixed(1) + ' km' : '—');
  add('纬度', d.lat ? d.lat.toFixed(4) : '—');
  add('经度', d.lng ? d.lng.toFixed(4) : '—');
  add('预警时间', d.push);
  add('预计到达', d.arrive);
  if (d.kappa > 0) add('包络系数 κ', d.kappa.toFixed(2));
  if (d.p6 > 0) add('P(烈度≥6)', (d.p6 * 100).toFixed(0) + '%');
  if (d.mech) add('机制解', 'USGS 机制解已更新');
  if (d.cands && d.cands.length) {
    addSmall('断层候选', d.cands.map(function (c) {
      return c.n + (c.s != null ? ' ' + c.s.toFixed(0) + '°' : '') +
             (c.d != null ? ' · ' + c.d.toFixed(0) + 'km' : '') +
             (c.p != null ? ' · ' + (c.p * 100).toFixed(0) + '%' : '');
    }).join('<br>'));
  } else if (d.fault) {
    addSmall('断层候选', d.fault);
  }
  document.getElementById('grid').innerHTML = items.join('');
  var target = (d.ts + d.cd) * 1000;
  var cdEl = document.getElementById('cd');
  var stEl = document.getElementById('cd-status');
  function tick() {
    var left = Math.max(0, Math.ceil((target - Date.now()) / 1000));
    if (left > 0) {
      cdEl.textContent = left;
      stEl.textContent = '预计 ' + left + ' 秒后影响，请就近避险';
    } else {
      cdEl.textContent = '0';
      stEl.textContent = '地震波已到达 / 预警结束';
    }
  }
  setInterval(tick, 200);
  tick();
})();
</script>
</body>
</html>"""


@app.get("/event", response_class=HTMLResponse)
def event_detail(name: str = "", loc: str = "", mag: float = 0, lat: float = 0, lng: float = 0,
                 depth: float = 0, intensity: float = 0, cd: int = 0, dist: float = 0,
                 ts: int = 0, test: int = 0, kappa: float = 0, mech: int = 0,
                 fault: str = "", cands: str = "", p6: float = 0):
    try:
        cands_list = json.loads(cands) if cands else []
    except Exception:
        cands_list = []
    data = {
        "name": name, "loc": loc or "未知", "mag": mag, "lat": lat, "lng": lng,
        "depth": depth, "intensity": intensity, "cd": cd, "dist": dist, "ts": ts,
        "test": test,
        "kappa": float(kappa or 0), "mech": int(mech or 0), "fault": fault or "",
        "cands": cands_list, "p6": float(p6 or 0),
        "push": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "—",
        "arrive": datetime.fromtimestamp(ts + cd).strftime("%H:%M:%S") if ts and cd else "—",
    }
    return HTMLResponse(EVENT_PAGE_HTML.replace("__DATA__", json.dumps(data, ensure_ascii=False)))

EVENT_LOG_PATH = os.path.expanduser("~/earthquake-eew/earthquake_events.json")


def log_earthquake_event(event_data, results):
    try:
        events = []
        if os.path.exists(EVENT_LOG_PATH):
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        
        event = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": event_data.get("api") or event_data.get("type", "unknown"),
            "location": event_data.get("Location", "未知"),
            "magnitude": event_data.get("Mag", 0),
            "latitude": event_data.get("Latitude", 0),
            "longitude": event_data.get("Longitude", 0),
            "depth": event_data.get("Depth", 0),
            "is_final": bool(event_data.get("isFinal", False)),
            "results": results
        }
        events.append(event)
        events = events[-500:]
        
        with open(EVENT_LOG_PATH, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error("记录地震事件失败: %s", e)

@app.get("/logs", response_class=HTMLResponse)
def view_logs(min_mag: float = 0, triggered_only: int = 0):
    events = []
    if os.path.exists(EVENT_LOG_PATH):
        try:
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        except Exception:
            pass
    events = list(reversed(events))

    filtered = []
    for ev in events:
        mag = float(ev.get("magnitude", 0))
        if mag < min_mag:
            continue
        if triggered_only and not any(r["triggered"] for r in ev.get("results", [])):
            continue
        filtered.append(ev)

    cards_html = ""
    for ev in filtered:
        results_html = ""
        for r in ev.get("results", []):
            status = "🔴 已触发" if r["triggered"] else "⚪ 未触发"
            results_html += f"""
            <div class="result-row">
                <span class="result-name">{escape(r['strategy'])}</span>
                <span style="color:var(--text2);">距离 {r['distance_km']}km</span>
                <span style="color:var(--text2);">烈度 {r['local_intensity']}</span>
                <span style="color:var(--text2);">倒计时 {r['countdown_s']}s</span>
                <span class="{'result-status-true' if r['triggered'] else 'result-status-false'}">{'● 已触发' if r['triggered'] else '○ 未触发'}</span>
            </div>"""
        
        mag = ev.get("magnitude", 0)
        mag_class = "mag-major" if float(mag) >= 5 else "mag-moderate" if float(mag) >= 3 else "mag-minor"
        triggered_any = any(r["triggered"] for r in ev.get("results", []))
        card_class = "card-triggered" if triggered_any else "card-normal"
        depth_val = ev.get("depth")
        depth_str = "—" if depth_val is None else f"{depth_val}km"
        
        cards_html += f"""
        <div class="event-card {card_class}">
            <div class="event-header">
                <div>
                    <span class="{mag_class}">M{escape(str(mag))}</span>
                    <span class="event-loc">{escape(ev.get('location', '未知'))}</span>
                </div>
                <span class="event-time">{escape(ev.get('time', ''))}</span>
            </div>
            <div class="event-meta">来源: {escape(ev.get('source', ''))} | 坐标: {ev.get('latitude', 0)}, {ev.get('longitude', 0)} | 深度: {depth_str} | {'最终报' if ev.get('is_final') else '速报'}</div>
            <div class="results-box">{results_html}</div>
        </div>"""

    if not filtered:
        cards_html = '<div class="empty">暂无匹配的地震记录</div>' if events else '<div class="empty">暂无地震记录，等待 WebSocket 推送数据...</div>'

    checked_triggered = "checked" if triggered_only else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
    <title>预警日志 — 地震预警</title>
    <style>
        :root {{
            --blue: #007AFF; --red: #FF3B30; --orange: #FF9500;
            --green: #34C759; --gray: #8E8E93; --gray4: #D1D1D6; --gray5: #E5E5EA; --gray6: #F2F2F7;
            --bg: #F2F2F7; --bg-card: #FFFFFF;
            --text: #000000; --text2: rgba(60,60,67,0.6); --text3: rgba(60,60,67,0.3);
            --sep: rgba(60,60,67,0.12);
            --shadow-sm: 0 1px 3px rgba(0,0,0,0.04);
            --shadow-md: 0 4px 14px rgba(0,0,0,0.08);
            --radius-sm: 8px; --radius-md: 12px; --radius-lg: 16px;
        }}
        *, *::before, *::after {{ margin: 0; padding: 0; box-sizing: border-box; }}
        html {{ font: 100%/1.5 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", "PingFang SC", sans-serif; -webkit-font-smoothing: antialiased; }}
        body {{ background: var(--bg); color: var(--text); min-height: 100vh; }}

        nav {{
            position: sticky; top: 0; z-index: 100;
            background: rgba(242,242,247,0.72);
            backdrop-filter: blur(20px) saturate(180%);
            -webkit-backdrop-filter: blur(20px) saturate(180%);
            border-bottom: 0.5px solid var(--sep);
        }}
        .nav-inner {{
            max-width: 860px; margin: 0 auto; padding: 0 24px;
            display: flex; align-items: center; justify-content: space-between;
            height: 52px;
        }}
        .nav-brand {{ font-size: 17px; font-weight: 590; letter-spacing: -0.02em; color: var(--red); display: flex; align-items: center; gap: 6px; }}
        .nav-brand .dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--red); }}
        .nav-links {{ display: flex; gap: 2px; }}
        .nav-link {{ padding: 6px 14px; border-radius: 7px; text-decoration: none; font-size: 14px; font-weight: 450; color: var(--text2); transition: background 0.2s ease; }}
        .nav-link:hover {{ background: rgba(0,0,0,0.04); color: var(--text); }}
        .nav-link.active {{ background: rgba(0,0,0,0.08); color: var(--text); font-weight: 510; }}

        .main {{ max-width: 860px; margin: 0 auto; padding: 28px 24px 48px; }}

        .section-header {{
            display: flex; align-items: center; justify-content: space-between;
            margin-bottom: 16px;
        }}
        .section-title {{ font-size: 22px; font-weight: 590; letter-spacing: -0.02em; color: var(--text); }}
        .section-sub {{ font-size: 14px; font-weight: 400; color: var(--text2); margin-left: 8px; }}

        /* Filter Bar */
        .filter-bar {{
            display: flex; gap: 12px; align-items: center; flex-wrap: wrap;
            background: var(--bg-card); padding: 14px 18px; border-radius: var(--radius-lg);
            box-shadow: var(--shadow-sm); margin-bottom: 20px;
        }}
        .filter-bar label {{ font-size: 13px; font-weight: 450; color: var(--text2); }}
        .filter-bar input, .filter-bar select {{
            padding: 8px 12px; border: 1px solid var(--gray4); border-radius: var(--radius-sm);
            font-size: 14px; font-family: inherit; color: var(--text);
            background: var(--bg-card); transition: border-color 0.2s ease, box-shadow 0.2s ease;
        }}
        .filter-bar input:focus, .filter-bar select:focus {{
            outline: none; border-color: var(--blue);
            box-shadow: 0 0 0 3px rgba(0,122,255,0.15);
        }}
        .filter-bar input[type="checkbox"] {{ width: 16px; height: 16px; accent-color: var(--blue); margin-right: 4px; }}

        .btn {{
            display: inline-flex; align-items: center; padding: 8px 16px;
            border-radius: var(--radius-sm); font-size: 13px; font-weight: 500;
            text-decoration: none; cursor: pointer; border: none;
            transition: background 0.2s ease, transform 0.1s ease;
            -webkit-tap-highlight-color: transparent;
        }}
        .btn:active {{ transform: scale(0.97); }}
        .btn-primary {{ background: var(--blue); color: #fff; }}
        .btn-primary:hover {{ opacity: 0.88; }}
        .btn-ghost {{ background: rgba(0,0,0,0.04); color: var(--text); }}
        .btn-ghost:hover {{ background: rgba(0,0,0,0.07); }}

        /* Event Card */
        .event-card {{
            background: var(--bg-card); border-radius: var(--radius-lg);
            padding: 20px; margin-bottom: 12px; box-shadow: var(--shadow-sm);
            transition: box-shadow 0.3s cubic-bezier(0.25,0.1,0.25,1);
            border-left: none;
        }}
        .event-card:hover {{ box-shadow: var(--shadow-md); }}
        .card-triggered {{ box-shadow: var(--shadow-sm), inset 4px 0 0 var(--red); }}
        .card-normal {{ box-shadow: var(--shadow-sm), inset 4px 0 0 var(--gray5); }}
        .event-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }}
        .event-loc {{ font-size: 16px; font-weight: 510; color: var(--text); letter-spacing: -0.01em; margin-left: 8px; }}
        .event-time {{ color: var(--text2); font-size: 13px; font-weight: 400; }}
        .event-meta {{ color: var(--text2); font-size: 12px; margin-bottom: 12px; font-weight: 400; }}

        .mag-major {{ background: var(--red); color: #fff; padding: 3px 8px; border-radius: 5px; font-weight: 590; font-size: 13px; letter-spacing: -0.01em; }}
        .mag-moderate {{ background: var(--orange); color: #fff; padding: 3px 8px; border-radius: 5px; font-weight: 590; font-size: 13px; letter-spacing: -0.01em; }}
        .mag-minor {{ background: var(--gray); color: #fff; padding: 3px 8px; border-radius: 5px; font-weight: 590; font-size: 13px; letter-spacing: -0.01em; }}

        .results-box {{ background: var(--gray6); border-radius: var(--radius-sm); padding: 12px 16px; }}
        .result-row {{
            display: flex; gap: 16px; padding: 10px 0; border-bottom: 0.5px solid var(--sep);
            font-size: 13px; flex-wrap: wrap; align-items: center;
        }}
        .result-row:last-child {{ border-bottom: none; }}
        .result-name {{ font-weight: 500; color: var(--text); min-width: 120px; font-size: 13px; }}
        .result-status-true {{ color: var(--red); font-weight: 500; }}
        .result-status-false {{ color: var(--text3); }}

        .empty {{ text-align: center; color: var(--text2); padding: 60px 20px; font-size: 15px; font-weight: 400; }}

        @media (prefers-reduced-motion: reduce) {{
            *, *::before, *::after {{
                animation-duration: 0.01ms !important; transition-duration: 0.01ms !important;
            }}
        }}
        @media (max-width: 640px) {{
            .nav-inner {{ padding: 0 16px; }}
            .nav-link {{ padding: 6px 10px; font-size: 13px; }}
            .filter-bar {{ flex-direction: column; align-items: flex-start; }}
        }}
    </style>
</head>
<body>
    <nav>
        <div class="nav-inner">
            <div class="nav-brand"><span class="dot"></span>地震预警</div>
            <div class="nav-links">
                <a href="/" class="nav-link">控制台</a>
                <a href="/map" class="nav-link">地图</a>
                <a href="/logs" class="nav-link active">日志</a>
                <a href="/logs/ws" class="nav-link">连接</a>
            </div>
        </div>
    </nav>
    <div class="main">
        <div class="section-header">
            <span class="section-title">预警日志<span class="section-sub">{len(filtered)}/{len(events)} 条</span></span>
            <a href="/logs" class="btn btn-ghost">刷新</a>
        </div>
        <form class="filter-bar" method="get" action="/logs">
            <label>最低震级</label>
            <input type="number" name="min_mag" step="0.5" min="0" max="10" value="{min_mag}" style="width:72px;">
            <label style="display:flex;align-items:center;gap:4px;"><input type="checkbox" name="triggered_only" value="1" {checked_triggered}>仅已触发</label>
            <button type="submit" class="btn btn-primary">筛选</button>
            <a href="/logs" class="btn btn-ghost">重置</a>
        </form>
        {cards_html}
    </div>
</body>
</html>"""

@app.get("/logs/ws", response_class=HTMLResponse)
def view_ws_logs(level: str = "all"):
    lines = []
    if os.path.exists(WS_LOG_PATH):
        try:
            with open(WS_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.readlines()
                lines = all_lines[-300:] if len(all_lines) > 300 else all_lines
        except Exception:
            pass
    lines = list(reversed(lines))

    filtered = []
    for l in lines:
        l = l.strip()
        if not l:
            continue
        if level == "error" and "[ERROR]" not in l:
            continue
        if level == "warn" and "[WARN]" not in l:
            continue
        if level == "info" and "[INFO]" not in l:
            continue
        filtered.append(l)

    log_html = ""
    for l in filtered:
        if "[ERROR]" in l:
            cls = "log-error"
        elif "[WARN]" in l:
            cls = "log-warn"
        else:
            cls = "log-info"
        log_html += f'<div class="log-line {cls}">{escape(l)}</div>'

    if not log_html:
        log_html = '<div class="empty">暂无连接日志</div>'

    opts = [("all", "全部"), ("info", "INFO"), ("warn", "WARN"), ("error", "ERROR")]
    options_html = "".join(
        f'<option value="{v}" {"selected" if level==v else ""}>{l}</option>'
        for v, l in opts
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
    <title>连接日志 — 地震预警</title>
    <style>
        :root {{
            --blue: #007AFF; --red: #FF3B30; --orange: #FF9500;
            --green: #34C759; --gray: #8E8E93; --gray4: #D1D1D6; --gray6: #F2F2F7;
            --bg: #F2F2F7; --bg-card: #FFFFFF;
            --text: #000000; --text2: rgba(60,60,67,0.6); --text3: rgba(60,60,67,0.3);
            --sep: rgba(60,60,67,0.12);
            --shadow-sm: 0 1px 3px rgba(0,0,0,0.04);
            --radius-sm: 8px; --radius-md: 12px; --radius-lg: 16px;
        }}
        *, *::before, *::after {{ margin: 0; padding: 0; box-sizing: border-box; }}
        html {{ font: 100%/1.5 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", "PingFang SC", sans-serif; -webkit-font-smoothing: antialiased; }}
        body {{ background: var(--bg); color: var(--text); min-height: 100vh; }}

        nav {{
            position: sticky; top: 0; z-index: 100;
            background: rgba(242,242,247,0.72);
            backdrop-filter: blur(20px) saturate(180%);
            -webkit-backdrop-filter: blur(20px) saturate(180%);
            border-bottom: 0.5px solid var(--sep);
        }}
        .nav-inner {{
            max-width: 860px; margin: 0 auto; padding: 0 24px;
            display: flex; align-items: center; justify-content: space-between;
            height: 52px;
        }}
        .nav-brand {{ font-size: 17px; font-weight: 590; letter-spacing: -0.02em; color: var(--red); display: flex; align-items: center; gap: 6px; }}
        .nav-brand .dot {{ width: 8px; height: 8px; border-radius: 50%; background: var(--red); }}
        .nav-links {{ display: flex; gap: 2px; }}
        .nav-link {{ padding: 6px 14px; border-radius: 7px; text-decoration: none; font-size: 14px; font-weight: 450; color: var(--text2); transition: background 0.2s ease; }}
        .nav-link:hover {{ background: rgba(0,0,0,0.04); color: var(--text); }}
        .nav-link.active {{ background: rgba(0,0,0,0.08); color: var(--text); font-weight: 510; }}

        .main {{ max-width: 860px; margin: 0 auto; padding: 28px 24px 48px; }}

        .section-header {{
            display: flex; align-items: center; justify-content: space-between;
            margin-bottom: 16px;
        }}
        .section-title {{ font-size: 22px; font-weight: 590; letter-spacing: -0.02em; color: var(--text); }}

        .filter-bar {{
            display: flex; gap: 12px; align-items: center; flex-wrap: wrap;
            background: var(--bg-card); padding: 14px 18px; border-radius: var(--radius-lg);
            box-shadow: var(--shadow-sm); margin-bottom: 20px;
        }}
        .filter-bar label {{ font-size: 13px; font-weight: 450; color: var(--text2); }}
        .filter-bar select {{
            padding: 8px 12px; border: 1px solid var(--gray4); border-radius: var(--radius-sm);
            font-size: 14px; font-family: inherit; color: var(--text);
            background: var(--bg-card); transition: border-color 0.2s ease, box-shadow 0.2s ease;
            -webkit-appearance: none; appearance: none;
        }}
        .filter-bar select:focus {{
            outline: none; border-color: var(--blue);
            box-shadow: 0 0 0 3px rgba(0,122,255,0.15);
        }}

        .btn {{
            display: inline-flex; align-items: center; padding: 8px 16px;
            border-radius: var(--radius-sm); font-size: 13px; font-weight: 500;
            text-decoration: none; cursor: pointer; border: none;
            transition: background 0.2s ease, transform 0.1s ease;
            -webkit-tap-highlight-color: transparent;
        }}
        .btn:active {{ transform: scale(0.97); }}
        .btn-primary {{ background: var(--blue); color: #fff; }}
        .btn-primary:hover {{ opacity: 0.88; }}
        .btn-ghost {{ background: rgba(0,0,0,0.04); color: var(--text); }}
        .btn-ghost:hover {{ background: rgba(0,0,0,0.07); }}

        .log-box {{
            background: var(--bg-card); border-radius: var(--radius-lg);
            box-shadow: var(--shadow-sm); padding: 20px;
            max-height: 70vh; overflow-y: auto;
            -webkit-overflow-scrolling: touch;
        }}
        .log-line {{
            font-family: "SF Mono", "Menlo", "Monaco", "Consolas", monospace;
            font-size: 13px; padding: 9px 0; border-bottom: 0.5px solid var(--sep);
            line-height: 1.5; letter-spacing: -0.01em;
        }}
        .log-line:last-child {{ border-bottom: none; }}
        .log-info {{ color: var(--text2); }}
        .log-warn {{ color: var(--orange); font-weight: 450; }}
        .log-error {{ color: var(--red); font-weight: 450; }}
        .empty {{ text-align: center; color: var(--text2); padding: 60px 20px; font-size: 15px; }}

        @media (prefers-reduced-motion: reduce) {{
            *, *::before, *::after {{
                animation-duration: 0.01ms !important; transition-duration: 0.01ms !important;
            }}
        }}
        @media (max-width: 640px) {{
            .nav-inner {{ padding: 0 16px; }}
            .nav-link {{ padding: 6px 10px; font-size: 13px; }}
            .filter-bar {{ flex-direction: column; align-items: flex-start; }}
            .log-box {{ max-height: 60vh; }}
        }}
    </style>
</head>
<body>
    <nav>
        <div class="nav-inner">
            <div class="nav-brand"><span class="dot"></span>地震预警</div>
            <div class="nav-links">
                <a href="/" class="nav-link">控制台</a>
                <a href="/map" class="nav-link">地图</a>
                <a href="/logs" class="nav-link">日志</a>
                <a href="/logs/ws" class="nav-link active">连接</a>
            </div>
        </div>
    </nav>
    <div class="main">
        <div class="section-header">
            <span class="section-title">连接日志</span>
            <a href="/logs/ws" class="btn btn-ghost">刷新</a>
        </div>
        <form class="filter-bar" method="get" action="/logs/ws">
            <label>日志级别</label>
            <select name="level">{options_html}</select>
            <button type="submit" class="btn btn-primary">筛选</button>
            <a href="/logs/ws" class="btn btn-ghost">重置</a>
        </form>
        <div class="log-box">{log_html}</div>
    </div>
</body>
</html>"""

@app.get("/api/map_data")
def api_map_data():
    devices = []
    cfgs = load_config()
    for c in cfgs:
        devices.append({
            "name": c.get("name", ""),
            "lat": c.get("MY_LAT", 0),
            "lng": c.get("MY_LNG", 0),
            "min_intensity": c.get("MIN_INTENSITY", 0),
            "max_intensity": c.get("MAX_INTENSITY", 12)
        })
    
    earthquakes = []
    if os.path.exists(EVENT_LOG_PATH):
        try:
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
            for ev in events[-100:]:
                earthquakes.append({
                    "time": ev.get("time", ""),
                    "location": ev.get("location", ""),
                    "magnitude": ev.get("magnitude", 0),
                    "lat": ev.get("latitude", 0),
                    "lng": ev.get("longitude", 0),
                    "triggered": any(r.get("triggered") for r in ev.get("results", []))
                })
        except Exception:
            pass
    
    return {"devices": devices, "earthquakes": list(reversed(earthquakes))}

@app.get("/map", response_class=HTMLResponse)
def view_map():
    return """<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
    <title>预警地图 — 地震预警</title>
    <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
    <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
    <style>
        :root {
            --blue: #007AFF; --red: #FF3B30; --orange: #FF9500;
            --green: #34C759; --gray2: #AEAEB2; --gray4: #D1D1D6;
            --bg: #F2F2F7; --bg-card: #FFFFFF;
            --text: #000000; --text2: rgba(60,60,67,0.6); --text3: rgba(60,60,67,0.3);
            --sep: rgba(60,60,67,0.12);
            --shadow-lg: 0 8px 30px rgba(0,0,0,0.12);
            --radius-md: 12px; --radius-lg: 16px;
        }
        *, *::before, *::after { margin: 0; padding: 0; box-sizing: border-box; }
        html { font: 100%/1.5 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", "PingFang SC", sans-serif; -webkit-font-smoothing: antialiased; }
        body { background: var(--bg); color: var(--text); min-height: 100vh; overflow: hidden; }

        nav {
            position: fixed; top: 0; left: 0; right: 0; z-index: 1000; height: 52px;
            background: rgba(242,242,247,0.72);
            backdrop-filter: blur(20px) saturate(180%);
            -webkit-backdrop-filter: blur(20px) saturate(180%);
            border-bottom: 0.5px solid var(--sep);
        }
        .nav-inner {
            max-width: 100%; margin: 0 auto; padding: 0 24px;
            display: flex; align-items: center; justify-content: space-between;
            height: 52px;
        }
        .nav-brand { font-size: 17px; font-weight: 590; letter-spacing: -0.02em; color: var(--red); display: flex; align-items: center; gap: 6px; }
        .nav-brand .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--red); }
        .nav-links { display: flex; gap: 2px; }
        .nav-link { padding: 6px 14px; border-radius: 7px; text-decoration: none; font-size: 14px; font-weight: 450; color: var(--text2); transition: background 0.2s ease; }
        .nav-link:hover { background: rgba(0,0,0,0.04); color: var(--text); }
        .nav-link.active { background: rgba(0,0,0,0.08); color: var(--text); font-weight: 510; }

        #map { width: 100%; height: calc(100vh - 52px); margin-top: 52px; }

        /* Legend — floating card */
        .legend {
            position: fixed; bottom: 24px; left: 24px; z-index: 1000;
            background: rgba(255,255,255,0.82);
            backdrop-filter: blur(20px) saturate(180%);
            -webkit-backdrop-filter: blur(20px) saturate(180%);
            padding: 16px 18px; border-radius: var(--radius-lg);
            box-shadow: var(--shadow-lg);
            border: 0.5px solid rgba(255,255,255,0.3);
        }
        .legend-title { font-size: 12px; font-weight: 590; color: var(--text2); margin-bottom: 10px; letter-spacing: 0.02em; text-transform: uppercase; }
        .legend-item { display: flex; align-items: center; gap: 10px; margin: 7px 0; font-size: 13px; font-weight: 450; color: var(--text); }
        .legend-dot { width: 10px; height: 10px; border-radius: 50%; border: 2px solid rgba(255,255,255,0.8); box-shadow: 0 1px 3px rgba(0,0,0,0.15); }
        .legend-tri { width: 0; height: 0; border-left: 5px solid transparent; border-right: 5px solid transparent; border-bottom: 10px solid; }

        /* Leaflet overrides */
        .leaflet-popup-content-wrapper {
            border-radius: var(--radius-md) !important;
            box-shadow: 0 4px 20px rgba(0,0,0,0.12) !important;
            font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif !important;
        }
        .leaflet-popup-content { margin: 12px 16px !important; font-size: 14px; line-height: 1.5; }
        .leaflet-popup-content b { font-weight: 590; letter-spacing: -0.01em; }

        @media (prefers-reduced-motion: reduce) {
            *, *::before, *::after {
                animation-duration: 0.01ms !important; transition-duration: 0.01ms !important;
            }
        }
        @media (max-width: 640px) {
            .nav-inner { padding: 0 16px; }
            .nav-link { padding: 6px 10px; font-size: 13px; }
            .legend { bottom: 16px; left: 12px; padding: 12px 14px; }
        }
    </style>
</head>
<body>
    <nav>
        <div class="nav-inner">
            <div class="nav-brand"><span class="dot"></span>地震预警</div>
            <div class="nav-links">
                <a href="/" class="nav-link">控制台</a>
                <a href="/map" class="nav-link active">地图</a>
                <a href="/logs" class="nav-link">日志</a>
                <a href="/logs/ws" class="nav-link">连接</a>
            </div>
        </div>
    </nav>
    <div id="map"></div>
    <div class="legend">
        <div class="legend-title">图例</div>
        <div class="legend-item"><div class="legend-dot" style="background:var(--blue);"></div> 监控设备</div>
        <div class="legend-item"><div class="legend-tri" style="border-bottom-color:var(--red);"></div> 已触发预警</div>
        <div class="legend-item"><div class="legend-tri" style="border-bottom-color:var(--orange);"></div> 未触发预警</div>
    </div>
    <script>
        var map = L.map('map', { zoomControl: true }).setView([30, 104], 5);
        L.tileLayer('https://webrd01.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}', {
            attribution: '&copy; <a href="https://www.amap.com/">高德地图</a>',
            maxZoom: 18
        }).addTo(map);

        var deviceIcon = L.divIcon({
            html: '<div style="background:#007AFF;width:12px;height:12px;border-radius:50%;border:2px solid rgba(255,255,255,0.9);box-shadow:0 2px 6px rgba(0,122,255,0.35);"></div>',
            iconSize: [12, 12], iconAnchor: [6, 6], className: ''
        });

        function eqIcon(color) {
            return L.divIcon({
                html: '<div style="width:0;height:0;border-left:7px solid transparent;border-right:7px solid transparent;border-bottom:13px solid '+color+';filter:drop-shadow(0 2px 6px rgba(0,0,0,0.2));"></div>',
                iconSize: [15, 13], iconAnchor: [7, 13], className: ''
            });
        }

        fetch('/api/map_data').then(function(r) { return r.json(); }).then(function(data) {
            var bounds = [];

            data.devices.forEach(function(d) {
                var m = L.marker([d.lat, d.lng], {icon: deviceIcon}).addTo(map);
                m.bindPopup('<b>' + d.name + '</b><br><span style="color:rgba(60,60,67,0.6);font-size:12px;">烈度 ' + d.min_intensity + ' – ' + d.max_intensity + '</span>');
                bounds.push([d.lat, d.lng]);
            });

            data.earthquakes.forEach(function(e) {
                var color = e.triggered ? '#FF3B30' : '#FF9500';
                var m = L.marker([e.lat, e.lng], {icon: eqIcon(color)}).addTo(map);
                var badge = e.triggered ? ' <span style="background:#FF3B30;color:#fff;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:590;">已触发</span>' : '';
                m.bindPopup('<b>M' + e.magnitude + ' ' + e.location + '</b>' + badge + '<br><span style="color:rgba(60,60,67,0.6);font-size:12px;">' + e.time + '</span>');
                bounds.push([e.lat, e.lng]);
            });

            if (bounds.length > 0) {
                map.fitBounds(bounds, {padding: [50, 50], maxZoom: 12});
            }
        }).catch(function() {});
    </script>
</body>
</html>"""
