import psutil
import json
import math
import requests
import os
import time
import logging
import threading
import hmac
from html import escape
from datetime import datetime
import socket
import traceback
import sys
from urllib.parse import urlencode
from websocket import create_connection
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import intensity_engine as engine_module
import auth as auth_module
import db as db_module
import account_api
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

ws_metrics = {}  # 从 ws_server 同步的运行时指标

processed_events = set()
MAX_PROCESSED_EVENTS = 1000

# ==================== 1. 配置读写逻辑（SQLite 多租户策略） ====================
_config_cache = {"ts": 0.0, "data": []}
_CONFIG_CACHE_TTL = 2.0


def _invalidate_config_cache():
    _config_cache["ts"] = 0.0


def load_config():
    """返回预警链路兼容的策略列表（全部活跃用户）。写操作后 2s 内自动刷新。"""
    now = time.time()
    if now - _config_cache["ts"] < _CONFIG_CACHE_TTL and _config_cache["data"] is not None:
        return _config_cache["data"]
    try:
        data = db_module.strategies_legacy()
    except Exception as e:
        logger.error("读取策略配置失败: %s", e)
        data = _config_cache.get("data") or []
    _config_cache["data"] = data
    _config_cache["ts"] = now
    return data


def save_config(config_data):
    """兼容旧接口：整体替换仅用于迁移；运行期请走 /api/strategies。"""
    logger.warning("save_config 已弃用（请使用策略 API），忽略写入")


def migrate_legacy_config():
    """将旧 config.json 策略原子迁入 admin 账号，并备份原文件。
    完成标记落在 app_settings.legacy_config_migrated；只有全部插入成功才改名备份，
    避免部分失败后残留 config.json 被误丢弃。"""
    if not os.path.exists(CONFIG_PATH):
        return
    try:
        if db_module.get_setting("legacy_config_migrated") is not None:
            os.replace(CONFIG_PATH, CONFIG_PATH + ".migrated")
            return
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfgs = json.load(f)
        if not isinstance(cfgs, list):
            logger.error("旧配置格式非法，跳过迁移")
            return
        if not cfgs:
            db_module.set_setting("legacy_config_migrated", {"at": db_module._now(), "count": 0})
            os.replace(CONFIG_PATH, CONFIG_PATH + ".migrated")
            return
        admin = db_module.get_user_by_email(os.environ.get("EEW_ADMIN_EMAIL", "admin@localhost"))
        if admin is None or admin["role"] != "admin":
            admin = None
            for u in db_module.list_users():
                if u["role"] == "admin":
                    admin = db_module.get_user(u["id"])
                    break
        if admin is None:
            logger.error("迁移旧配置失败：找不到管理员账号")
            return
        items = []
        for c in cfgs:
            items.append({
                "name": c.get("name", ""),
                "lat": c.get("MY_LAT", 0),
                "lng": c.get("MY_LNG", 0),
                "min_intensity": c.get("MIN_INTENSITY", 1.0),
                "max_intensity": c.get("MAX_INTENSITY", 12.0),
                "max_distance": c.get("MAX_DISTANCE_KM", 1000.0),
                "sound": c.get("SOUND_TYPE", "electronic"),
                "call": str(c.get("CALL_DURATION", "0")),
                "push_url": c.get("PUSH_URL", ""),
                "panel_url": c.get("PANEL_URL", ""),
                "eqlist_fallback": bool(c.get("EQLIST_FALLBACK", False)),
            })
        n = db_module.migrate_strategies_batch(admin["id"], items)
        # 全部成功后才备份原文件
        os.replace(CONFIG_PATH, CONFIG_PATH + ".migrated")
        _invalidate_config_cache()
        logger.info("已迁移 %d 条旧策略到管理员账号", n)
    except Exception as e:
        logger.error("迁移旧配置失败(保留 config.json 供重试): %s", e)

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
    try:
        import urlguard as _urlguard
        _ok, _why = _urlguard.validate_push_url(base_push_url, resolve=True)
        if not _ok:
            logger.error("策略 %s 推送地址被防护拒绝: %s", loc_cfg.get("name"), _why)
            return False
    except Exception as e:
        logger.error("推送地址校验异常: %s", e)
        return False
    
    sound_type = loc_cfg.get("SOUND_TYPE", "alarm")
    call_duration = loc_cfg.get("CALL_DURATION", "0")
    
    # Bark level: passive=不响铃不亮屏；active=横幅+亮屏；critical=强制警报
    # 「普通通知」要亮屏看得到，但用默认提示音、不响警报 → active + default
    if sound_type == "normal":
        level = "active"
        sound = "default"
        call = "0"
    elif call_duration == "1":
        level = "critical"
        sound = sound_type
        call = "1"
    else:
        level = "active"
        sound = sound_type
        call = "0"
    # 测试推送沿用策略配置的声音/级别，避免测出来的听感与真实预警不一致

    url = f"{base_push_url}/{title}/{body}"
    panel_base = (loc_cfg.get("PANEL_URL") or os.environ.get("EEW_PANEL_URL", "")).rstrip("/")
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
    params = {
        "level": level,
        "volume": "5", "group": "Earthquake",
        "sound": sound,
        "call": call,
    }
    if panel_base:
        params["url"] = f"{panel_base}/event?{detail_qs}"
    try:
        res = requests.get(url, params=params, timeout=10, allow_redirects=False)
        if res.status_code in (301, 302, 303, 307, 308):
            logger.warning("预警推送被重定向拒绝: %s", loc_cfg["name"])
            return False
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
                "user_id": loc.get("user_id"),
                "strategy_id": loc.get("id"),
                "user_id": loc.get("user_id"),
                "strategy_id": loc.get("id"),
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
                        "user_id": loc.get("user_id"),
                        "strategy_id": loc.get("id"),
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
                        "user_id": loc.get("user_id"),
                        "strategy_id": loc.get("id"),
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
                            "user_id": loc.get("user_id"),
                            "strategy_id": loc.get("id"),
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
app = FastAPI(
    docs_url=None if os.environ.get("EEW_ENV", "prod") != "dev" else "/docs",
    redoc_url=None if os.environ.get("EEW_ENV", "prod") != "dev" else "/redoc",
    openapi_url=None if os.environ.get("EEW_ENV", "prod") != "dev" else "/openapi.json",
)

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")
app.include_router(account_api.router)
_index_html_cache = {"ts": 0.0, "html": None}


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    # 前端依赖 Leaflet/marked/katex CDN，CSP 仅锁默认源与已用 CDN
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data: https://*.is.autonavi.com https://*.basemaps.cartocdn.com https://*.tile.openstreetmap.org https://unpkg.com; "
        "style-src 'self' 'unsafe-inline' https://unpkg.com https://cdn.jsdelivr.net; "
        "script-src 'self' 'unsafe-inline' https://unpkg.com https://cdn.jsdelivr.net; "
        "connect-src 'self' https://nominatim.openstreetmap.org https://photon.komoot.io",
    )
    if os.environ.get("EEW_SECURE_COOKIE", "0") == "1":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


@app.on_event("startup")
def _start_background_threads():
    """后台线程已移至 ws_server.py 独立进程运行"""
    db_module.init_db()
    msg = auth_module.ensure_bootstrap_admin()
    if msg:
        logger.warning(msg)
        print(msg, flush=True)
    migrate_legacy_config()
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
    metrics: dict | None = None

def _require_loopback(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(status_code=403, detail="仅允许本机访问")


def _require_internal(request: Request) -> None:
    """回环 + 内部令牌双检：防同机反代把外网请求伪造成 127.0.0.1。
    令牌仅接受请求头，禁止 query 串（避免落入访问日志/Referer）。"""
    _require_loopback(request)
    token = request.headers.get("x-eew-internal-token") or ""
    expected = db_module.internal_token()
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=403, detail="内部令牌无效")


@app.post("/api/ws_status")
def update_ws_status(data: WsStatusUpdate, request: Request):
    """ws_server 通过此接口更新共享状态（仅本机+内部令牌）"""
    _require_internal(request)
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
    if data.metrics:
        ws_metrics.update(data.metrics)
    return {"ok": True}

@app.get("/api/config")
def api_config(request: Request):
    """ws_server 内部读取监控配置（回环+内部令牌，含推送密钥）。
    采集侧优先直接读 SQLite；此接口仅作兼容回退，须带 X-EEW-Internal-Token。"""
    _require_internal(request)
    return load_config()

# ==== 原有 API ====
@app.get("/api/status")
def api_status(request: Request):
    # 公开仅返回连通性摘要；资源指标需登录，避免暴露打击窗口
    data = {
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
    }
    if auth_module.current_user(request) is not None:
        data["cpu"] = psutil.cpu_percent()
        data["memory"] = psutil.virtual_memory().percent
    return data


@app.get("/api/metrics")
def api_metrics(request: Request):
    """运行时指标 JSON（需登录）"""
    auth_module.require_user(request)
    avg_latency = 0.0
    if ws_metrics.get("engine_latency_ms_count", 0) > 0:
        avg_latency = ws_metrics["engine_latency_ms_sum"] / ws_metrics["engine_latency_ms_count"]
    return {
        "eew_messages": ws_metrics.get("eew_messages", 0),
        "eqlist_messages": ws_metrics.get("eqlist_messages", 0),
        "push_total": ws_metrics.get("push_total", 0),
        "push_ok": ws_metrics.get("push_ok", 0),
        "push_fail": ws_metrics.get("push_fail", 0),
        "push_retry": ws_metrics.get("push_retry", 0),
        "engine_latency_ms_avg": round(avg_latency, 2),
        "engine_latency_ms_count": ws_metrics.get("engine_latency_ms_count", 0),
        "watchdog_reconnects": ws_metrics.get("watchdog_reconnects", 0),
        "cpu": psutil.cpu_percent(),
        "memory": psutil.virtual_memory().percent,
    }


@app.get("/api/intensity_grid")
def api_intensity_grid(request: Request, mag: float, lat: float, lng: float, depth: float = 0,
                       lat1: float = None, lng1: float = None,
                       lat2: float = None, lng2: float = None,
                       res_km: float = 10.0, half_deg: float = 3.0, academic: int = 0):
    """网格化烈度批量计算（GB18306-2015 四分区衰减 + GB/T 17742-2020 仪器烈度）。
    不传 lat1/lng1/lat2/lng2 时按动态剪枝边界生成（M<7 圆形；M>=7 沿破裂走向膨胀矩形）。
    网格点数上限 40000，超出自动调粗分辨率，防止内存/响应超限。"""
    auth_module.require_user(request)
    try:
        if None in (lat1, lng1, lat2, lng2):
            lat1, lng1, lat2, lng2 = engine_prune_bounds(mag, lat, lng, depth)
        lat1, lat2 = min(lat1, lat2), max(lat1, lat2)
        lng1, lng2 = min(lng1, lng2), max(lng1, lng2)
        # 网格点数上限保护：自动放大步长
        est = max(1, int((lat2 - lat1) * 111.0 / res_km)) * max(1, int((lng2 - lng1) * 111.0 / res_km))
        if est > 40000:
            res_km = res_km * (est / 40000.0) ** 0.5
        grid, meta = engine_grid_intensity(mag, lat, lng, depth, lat1, lng1, lat2, lng2,
                                           res_km=res_km, academic=bool(academic))
        res = dict(meta)
        res["magnitude"] = mag
        res["depth"] = depth
        res["epicenter"] = {"lat": lat, "lng": lng}
        res["intensity"] = grid.tolist() if hasattr(grid, "tolist") else grid
        rows = len(grid)
        cols = len(grid[0]) if rows else 0
        lat_step = res_km / 111.0
        mean_lat = (lat1 + lat2) / 2.0
        lng_step = res_km / (111.0 * math.cos(math.radians(mean_lat))) if abs(mean_lat) < 89 else res_km / 111.0
        lats, lngs = [], []
        x = lat1
        while x <= lat2 + 1e-9:
            lats.append(round(x, 6))
            x += lat_step
        x = lng1
        while x <= lng2 + 1e-9:
            lngs.append(round(x, 6))
            x += lng_step
        res["lats"] = lats[:rows]
        res["lngs"] = lngs[:cols]
        res["lat1"] = lat1
        res["lng1"] = lng1
        res["lat2"] = lat2
        res["lng2"] = lng2
        res["rows"] = rows
        res["cols"] = cols
        return res
    except Exception as e:
        logger.error("网格烈度计算失败: %s", e)
        return {"error": str(e)}


def _json_safe(obj):
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, (int, float)):
        return obj
    try:
        return float(obj)
    except Exception:
        return str(obj)


@app.get("/api/engine/params")
def api_engine_params(request: Request):
    auth_module.require_user(request)
    try:
        return {"params": engine_params()}
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/engine/detail")
def api_engine_detail(request: Request, mag: float, lat: float, lng: float, tlat: float, tlng: float,
                      depth: float = 0, vs30: float = 0, event_time: float = 0,
                      report_no: int = 0, is_final: int = 0, academic: int = 0):
    """单点完整计算链路（算法实验室展示用）。"""
    auth_module.require_user(request)
    try:
        res = engine_estimate_intensity(
            mag, lat, lng, depth or 0, tlat, tlng,
            vs30=vs30 or None,
            event_time=event_time or None,
            report_no=report_no or None,
            is_final=bool(is_final),
            academic=bool(academic),
        )
        return _json_safe(res)
    except Exception as e:
        logger.error("单点计算失败: %s", e)
        return {"error": str(e)}


@app.get("/api/engine/candidates")
def api_engine_candidates(request: Request, lat: float, lng: float, mag: float = 7.0):
    auth_module.require_user(request)
    try:
        cands = engine_module.candidates_for(lat, lng, mag=mag)
        wstrike = None
        try:
            wstrike = engine_module._weighted_strike(cands)
        except Exception:
            pass
        return {"candidates": _json_safe(cands), "weighted_strike": wstrike}
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/events")
def api_events(request: Request, limit: int = 100, min_mag: float = 0, triggered_only: int = 0):
    """公开事件流。策略名对非本人脱敏，避免暴露住址语义。"""
    viewer = auth_module.current_user(request)
    events = []
    if os.path.exists(EVENT_LOG_PATH):
        try:
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        except Exception:
            events = []
    out = []
    for ev in reversed(events):
        try:
            mag = float(ev.get("magnitude", 0))
        except Exception:
            mag = 0
        if mag < min_mag:
            continue
        results = ev.get("results", [])
        if triggered_only and not any(r.get("triggered") for r in results):
            continue
        safe_results = []
        for r in results:
            owner = r.get("user_id")
            sid = r.get("strategy_id") or r.get("id") or ""
            show_name = viewer is not None and owner is not None and (
                viewer["id"] == owner or viewer["role"] == "admin"
            )
            raw_name = r.get("name") or r.get("strategy") or ""
            name = raw_name if show_name else (f"策略#{sid}" if sid else "策略")
            safe_results.append({
                "name": name,
                "intensity": r.get("intensity", r.get("local_intensity", 0)),
                "triggered": bool(r.get("triggered")),
                "distance_km": r.get("distance_km", 0),
            })
        out.append({
            "time": ev.get("time", ""),
            "source": ev.get("source", ""),
            "location": ev.get("location", ""),
            "magnitude": mag,
            "latitude": ev.get("latitude", 0),
            "longitude": ev.get("longitude", 0),
            "depth": ev.get("depth", 0),
            "is_final": bool(ev.get("is_final")),
            "triggered": any(r.get("triggered") for r in results),
            "results": safe_results,
        })
        if len(out) >= limit:
            break
    return {"events": out}


@app.get("/api/ws_logs")
def api_ws_logs(request: Request, level: str = "all", limit: int = 300):
    auth_module.require_user(request)
    lines = []
    if os.path.exists(WS_LOG_PATH):
        try:
            with open(WS_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.readlines()
                lines = all_lines[-limit:] if len(all_lines) > limit else all_lines
        except Exception:
            lines = []
    lines = [l.strip() for l in reversed(lines) if l.strip()]
    if level == "error":
        lines = [l for l in lines if "[ERROR]" in l]
    elif level == "warn":
        lines = [l for l in lines if "[WARN]" in l]
    elif level == "info":
        lines = [l for l in lines if "[INFO]" in l]
    return {"lines": lines}


_REGION_MAP = {
    "t2011": "日本", "nepal2015": "尼泊尔",
    "turkey2023a": "土耳其", "turkey2023b": "土耳其",
    "wenchuan2008": "中国", "changning2019": "中国", "yangbi2021": "中国",
    "lushan2013": "中国", "maduo2021": "中国", "luding2022": "中国",
}

_station_summary_cache = {"ts": 0.0, "data": None}


def _resid_stats(rows, key):
    vals = [r["residuals"].get(key) for r in rows if r["residuals"].get(key) is not None]
    if not vals:
        return {"n": 0, "bias": None}
    return {"n": len(vals), "bias": round(sum(vals) / len(vals), 3)}


@app.get("/api/stations/summary")
def api_stations_summary(request: Request, refresh: int = 0):
    now = time.time()
    if refresh or _station_summary_cache["data"] is None or now - _station_summary_cache["ts"] > 300:
        try:
            import station_obs as so
            db = so.load_db()
            results = so.compare_all()
            events = {e["id"]: e for e in db["events"]}
            key_map = {"pga": "lg_pga", "pgv": "lg_pgv", "intensity": "intensity"}
            per_event = []
            rows_all = []
            for ev_id, ev_rows in results.items():
                ev = events.get(ev_id, {})
                rows = [r for r in ev_rows if "error" not in r]
                rows_all.extend(rows)
                per_event.append({
                    "id": ev_id,
                    "name": ev.get("name", ev_id),
                    "mag": ev.get("mag", 0),
                    "region": _REGION_MAP.get(ev_id, "其他"),
                    "n": len(rows),
                    "pga": _resid_stats(rows, "lg_pga"),
                    "pgv": _resid_stats(rows, "lg_pgv"),
                    "intensity": _resid_stats(rows, "intensity"),
                })
            per_region = {}
            for r in rows_all:
                ev_id = r["record"]["event_id"]
                region = _REGION_MAP.get(ev_id, "其他")
                g = per_region.setdefault(region, {"pga": [], "pgv": [], "intensity": []})
                for k in ("pga", "pgv", "intensity"):
                    v = r["residuals"].get(key_map[k])
                    if v is not None:
                        g[k].append(v)
            regions = []
            for region, g in per_region.items():
                regions.append({
                    "region": region,
                    "pga": {"n": len(g["pga"]),
                            "bias": round(sum(g["pga"]) / len(g["pga"]), 3) if g["pga"] else None},
                    "pgv": {"n": len(g["pgv"]),
                            "bias": round(sum(g["pgv"]) / len(g["pgv"]), 3) if g["pgv"] else None},
                    "intensity": {"n": len(g["intensity"]),
                                  "bias": round(sum(g["intensity"]) / len(g["intensity"]), 3) if g["intensity"] else None},
                })
            _station_summary_cache["data"] = {
                "events": len(db.get("events", [])),
                "stations": len(db.get("stations", [])),
                "records": len(db.get("records", [])),
                "per_event": per_event,
                "per_region": regions,
                "all": {
                    "pga": _resid_stats(rows_all, "lg_pga"),
                    "pgv": _resid_stats(rows_all, "lg_pgv"),
                    "intensity": _resid_stats(rows_all, "intensity"),
                },
                "notes": [
                    "中国 ΔlgPGA 样本 6 条（芦山51BXD/玛多大武/汶川卧龙+清平/泸定T2471/长宁），含 PGV 的仅 2 条，CN 修正量保持 0",
                    "玛多大武 ΔlgPGA=-0.89：M7.4 走滑线源把 175 km 震中距压至 r_used=82.7 km，提示侧向中远场可能高估（n=1 暂不定标）",
                    "芦山 51BXD / 泸定 T2471 近断层地形放大显著（ΔlgPGA +0.49/+0.24），与官方现场考察一致",
                ],
            }
        except Exception as e:
            logger.error("台站残差汇总失败: %s", e)
            return {"error": str(e)}
        _station_summary_cache["ts"] = time.time()
    data = _station_summary_cache["data"]
    if isinstance(data, dict) and auth_module.current_user(request) is None:
        data = {k: v for k, v in data.items() if k != "notes"}
    return data


@app.get("/api/paper/meta")
def api_paper_meta():
    try:
        import glob as _glob
        base = os.path.dirname(os.path.abspath(__file__))
        path = _glob.glob(os.path.join(base, "PAPER-*.md"))[0]
        st = os.stat(path)
        return {"path": os.path.basename(path), "size": st.st_size,
                "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")}
    except Exception as e:
        return {"error": str(e)}


@app.get("/api/paper/md")
def api_paper_md(download: int = 0):
    try:
        import glob as _glob
        base = os.path.dirname(os.path.abspath(__file__))
        path = _glob.glob(os.path.join(base, "PAPER-*.md"))[0]
        with open(path, "r", encoding="utf-8") as f:
            md = f.read()
        headers = {"Content-Type": "text/markdown; charset=utf-8"}
        if download:
            headers["Content-Disposition"] = 'attachment; filename="paper.md"'
        return Response(content=md, headers=headers)
    except Exception as e:
        return Response(content="# 论文加载失败\n\n%s" % escape(str(e)), media_type="text/markdown")


@app.get("/api/reports")
def api_reports(request: Request):
    auth_module.require_user(request)
    base = os.path.dirname(os.path.abspath(__file__))
    reports_dir = os.path.join(base, "reports")
    out = []
    if os.path.isdir(reports_dir):
        for name in sorted(os.listdir(reports_dir)):
            if name.endswith(".md") and not _is_sensitive_report(name):
                p = os.path.join(reports_dir, name)
                try:
                    st = os.stat(p)
                    out.append({"name": name, "size": st.st_size,
                                "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")})
                except Exception:
                    pass
    return {"reports": out}


_SENSITIVE_REPORT_MARKERS = ("security-audit", "guest-recon", "pentest", "poc")


def _is_sensitive_report(name: str) -> bool:
    n = name.lower()
    return any(m in n for m in _SENSITIVE_REPORT_MARKERS)


@app.get("/api/reports/md")
def api_report_md(request: Request, name: str = ""):
    auth_module.require_user(request)
    base = os.path.dirname(os.path.abspath(__file__))
    reports_dir = os.path.join(base, "reports")
    safe = os.path.basename(name)
    if _is_sensitive_report(safe):
        return Response(content="# 报告不存在", media_type="text/markdown")
    path = os.path.join(reports_dir, safe)
    if not safe or not os.path.isfile(path):
        return Response(content="# 报告不存在", media_type="text/markdown")
    with open(path, "r", encoding="utf-8") as f:
        return Response(content=f.read(), headers={"Content-Type": "text/markdown; charset=utf-8"})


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
    return _serve_index_page()


def _serve_index_page():
    try:
        if _index_html_cache["html"] is None or time.time() - _index_html_cache["ts"] > 10:
            with open(os.path.join(WEB_DIR, "index.html"), "r", encoding="utf-8") as f:
                _index_html_cache["html"] = f.read()
            _index_html_cache["ts"] = time.time()
        return HTMLResponse(_index_html_cache["html"])
    except Exception as e:
        logger.error("读取前端页面失败: %s", e)
        return HTMLResponse(
            "<h3>前端页面缺失: web/index.html</h3><pre>%s</pre>" % escape(str(e)))


@app.post("/push_status")
def push_server_status(request: Request):
    user = auth_module.require_user(request)
    ok, msg = _push_server_status(user["id"])
    return HTMLResponse(f'<script>alert("{escape(msg)}");window.location.href="/";</script>')


@app.post("/api/push_status")
def api_push_status(request: Request):
    user = auth_module.require_user(request)
    ok, msg = _push_server_status(user["id"])
    return {"success": ok, "msg": msg}


def _push_server_status(user_id=None):
    cfgs = db_module.strategies_legacy(user_id) if user_id is not None else load_config()
    if not cfgs:
        return False, "推送失败：未配置任何监控策略！"
    unique_urls = set()
    for c in cfgs:
        base_push_url = c.get("PUSH_URL", "").strip()
        if base_push_url:
            unique_urls.add(base_push_url)
    if not unique_urls:
        return False, "推送失败：配置中未找到有效的 PUSH API！"
    status_text = get_server_status()
    success_count = 0
    for base_push_url in unique_urls:
        try:
            import urlguard as _urlguard
            if not _urlguard.validate_push_url(base_push_url, resolve=True)[0]:
                logger.error("状态推送地址被防护拒绝: %s", base_push_url[:40])
                continue
        except Exception:
            continue
        title = "📊 服务器运行状态报告"
        body = f"【当前状态】{status_text}"
        url = f"{base_push_url}/{title}/{body}"
        params = {
            "group": "ServerStatus",
            "icon": "https://cdn-icons-png.flaticon.com/512/1810/1810673.png",
            "sound": "calm",
        }
        try:
            res = requests.get(url, params=params, timeout=10)
            if res.status_code == 200:
                success_count += 1
        except Exception as e:
            logger.error("推送服务器状态失败: %s", e)
    if success_count > 0:
        return True, f"成功向 {success_count} 个独立设备推送了服务器状态！"
    return False, "推送失败，请检查 PUSH API 配置！"


# 旧表单路由 /add /update /delete /test 已移除：策略管理统一走 /api/strategies*（JSON + 会话鉴权）


EVENT_PAGE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<title>地震预警详情</title>
<style>
  * { margin:0; padding:0; box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  body { font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",sans-serif;
         background:#0a0e14; color:#e8eef5; min-height:100vh; padding:22px 18px 40px; }
  .header { display:flex; align-items:center; justify-content:space-between; margin-bottom:6px; }
  .title { font-size:21px; font-weight:750; }
  .badge { font-size:12px; padding:3px 10px; border-radius:999px; background:#ff4d4d; color:#fff; font-weight:650; }
  .sub { color:#93a4b8; font-size:14px; margin-bottom:18px; }
  .card { background:#121a24; border:1px solid #1f2b3a; border-radius:16px; padding:18px; margin-bottom:14px; }
  .countdown-box { text-align:center; padding:24px 16px 18px; }
  .countdown { font-size:92px; font-weight:800; line-height:1; font-variant-numeric:tabular-nums; color:#ff4d4d; }
  .cd-label { font-size:13px; color:#93a4b8; margin-top:8px; }
  .cd-status { font-size:15px; color:#ffb020; margin-top:8px; min-height:22px; }
  .grid { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
  .item .k { font-size:11.5px; color:#5c6b7d; margin-bottom:3px; }
  .item .v { font-size:16px; font-weight:650; font-family:"SF Mono",Consolas,monospace; }
  .item .v.small { font-size:12.5px; font-weight:500; line-height:1.55; color:#ffd60a; font-family:inherit; }
  .foot { text-align:center; font-size:12px; color:#5c6b7d; margin-top:6px; line-height:1.6; }
  .ctrl { display:inline-block; font-size:11.5px; padding:2px 9px; border-radius:999px; background:rgba(255,176,32,0.12); color:#ffb020; margin-top:6px; }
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
    <div id="ctrl-line"></div>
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
  var ctrl = document.getElementById('ctrl-line');
  if (d.ictrl) { ctrl.className = 'ctrl'; ctrl.textContent = '控制判定: ' + d.ictrl; }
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
  if (d.p4 > 0) add('P(烈度≥4)', (d.p4 * 100).toFixed(0) + '%');
  if (d.p5 > 0) add('P(烈度≥5)', (d.p5 * 100).toFixed(0) + '%');
  if (d.p6 > 0) add('P(烈度≥6)', (d.p6 * 100).toFixed(0) + '%');
  if (d.mech) add('机制解', 'USGS 已更新');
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
                 fault: str = "", cands: str = "", p6: float = 0,
                 p4: float = 0, p5: float = 0, ictrl: str = ""):
    try:
        cands_list = json.loads(cands) if cands else []
    except Exception:
        cands_list = []
    data = {
        "name": name, "loc": loc or "未知", "mag": mag, "lat": lat, "lng": lng,
        "depth": depth, "intensity": intensity, "cd": cd, "dist": dist, "ts": ts,
        "test": test,
        "kappa": float(kappa or 0), "mech": int(mech or 0), "fault": fault or "",
        "cands": cands_list, "p6": float(p6 or 0), "p4": float(p4 or 0), "p5": float(p5 or 0),
        "ictrl": ictrl or "",
        "push": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "—",
        "arrive": datetime.fromtimestamp(ts + cd).strftime("%H:%M:%S") if ts and cd else "—",
    }
    # 转义 "</" 防止 JSON 内容闭合 <script> 标签注入（XSS）：JSON 合法且 JS 语义不变
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return HTMLResponse(EVENT_PAGE_HTML.replace("__DATA__", payload))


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

        # 原子写：先落临时文件再替换，避免 /api/events 读到写一半的 JSON
        tmp_path = EVENT_LOG_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, EVENT_LOG_PATH)
    except Exception as e:
        logger.error("记录地震事件失败: %s", e)

@app.get("/logs", response_class=HTMLResponse)
def view_logs(min_mag: float = 0, triggered_only: int = 0):
    return RedirectResponse("/#/logs", status_code=302)


@app.get("/logs/ws", response_class=HTMLResponse)
def view_ws_logs(level: str = "all"):
    return RedirectResponse("/#/logs?tab=ws", status_code=302)


@app.get("/api/map_data")
def api_map_data(request: Request):
    devices = []
    user = auth_module.current_user(request)
    cfgs = db_module.strategies_legacy(user["id"], only_enabled=False) if user is not None else []
    for c in cfgs:
        devices.append({
            "name": c.get("name", ""),
            "lat": c.get("MY_LAT", 0),
            "lng": c.get("MY_LNG", 0),
            "min_intensity": c.get("MIN_INTENSITY", 0),
            "max_intensity": c.get("MAX_INTENSITY", 12),
            "enabled": c.get("ENABLED", True),
            "id": c.get("id"),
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
    return RedirectResponse("/#/map", status_code=302)

