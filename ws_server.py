#!/usr/bin/env python3
"""
独立 WebSocket 地震数据采集服务
连接 wolfx.jp / P2P / USGS，计算预警并通过 HTTP 写入 monitor.py 的共享状态
"""
import json, math, time, socket, logging, threading, requests, os, sys, traceback
from datetime import datetime
from websocket import create_connection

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

# ==== 共享状态（通过 HTTP API 读写） ====
class SharedState:
    @staticmethod
    def update_status(data):
        for attempt in range(5):
            try:
                requests.post(f"http://127.0.0.1:{MONITOR_PORT}/api/ws_status", json=data, timeout=5)
                return
            except Exception:
                if attempt < 4:
                    time.sleep(2)
        logger.warning("更新状态失败(重试5次)")
    
    @staticmethod
    def get_config():
        try:
            r = requests.get(f"http://127.0.0.1:{MONITOR_PORT}/api/config", timeout=5)
            return r.json() if r.status_code == 200 else []
        except Exception:
            return []

# ==== 计算函数 ====
def calculate_distance(lat1, lng1, lat2, lng2):
    rad_lat1, rad_lng1, rad_lat2, rad_lng2 = map(math.radians, [lat1, lng1, lat2, lng2])
    d_lat = rad_lat2 - rad_lat1
    d_lng = rad_lng2 - rad_lng1
    a = math.sin(d_lat/2)**2 + math.cos(rad_lat1) * math.cos(rad_lat2) * math.sin(d_lng/2)**2
    return 2 * math.asin(math.sqrt(a)) * 6371

def calculate_intensity(mag, distance, depth=0):
    hypocentral_dist = math.sqrt(distance**2 + depth**2)
    if mag < 4.8: a, b, c, d = 2.5, 3.8, 12.0, -1.2
    elif mag < 5.2: a, b, c, d = 2.5, 3.8, 12.0, -1.2
    elif mag < 5.8: a, b, c, d = 2.5, 3.6, 10.0, -1.3
    elif mag < 6.2: a, b, c, d = 2.5, 3.6, 10.0, -1.3
    elif mag < 6.8: a, b, c, d = 2.3, 3.7, 10.0, -1.0
    elif mag < 7.2: a, b, c, d = 2.3, 3.7, 10.0, -1.0
    else: a, b, c, d = 2.0, 3.8, 10.0, -0.8
    return max(0, a * mag - b * math.log10(hypocentral_dist + c) + d)

def trigger_bark_alert(location, mag, intensity, countdown, loc_cfg, lat=0, lng=0, depth=0, is_test=False):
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
    url = f"{base_push_url}/{title}/{body}"
    params = {"level": level, "volume": "5", "group": "Earthquake", "sound": sound, "call": call}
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

def log_earthquake_event(event_data, results):
    try:
        events = []
        if os.path.exists(EVENT_LOG_PATH):
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        event = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": event_data.get("api", "unknown"),
            "location": event_data.get("HypoCenter", event_data.get("Location", "未知")),
            "magnitude": event_data.get("Magnitude", event_data.get("Mag", 0)),
            "latitude": event_data.get("Latitude", 0),
            "longitude": event_data.get("Longitude", 0),
            "results": results
        }
        events.append(event)
        events = events[-500:]
        with open(EVENT_LOG_PATH, "w", encoding="utf-8") as f:
            json.dump(events, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.error("记录地震事件失败: %s", e)

# ==== 地震事件处理 ====
processed_events = set()
MAX_PROCESSED = 1000

def process_event(event_data):
    msg_type = event_data.get("type", "unknown")
    event_results = []
    
    if msg_type == "eew":
        api_source = event_data.get("api", "unknown")
        eq_lat = float(event_data.get("Latitude", 0))
        eq_lng = float(event_data.get("Longitude", 0))
        mag = float(event_data.get("Magnitude", event_data.get("Mag", 0)))
        eq_loc = event_data.get("HypoCenter", event_data.get("Location", "未知"))
        depth = float(event_data.get("Depth", 0) or 0)
        
        if mag <= 0 or eq_lat < -90 or eq_lat > 90 or eq_lng < -180 or eq_lng > 180:
            logger.warning("跳过无效地震数据: %s M%.1f (%.2f, %.2f)", eq_loc, mag, eq_lat, eq_lng)
            return event_results
        logger.info("EEW [%s]: %s M%.1f depth=%skm", api_source, eq_loc, mag, depth)
        
        for loc in SharedState.get_config():
            distance = calculate_distance(float(loc["MY_LAT"]), float(loc["MY_LNG"]), eq_lat, eq_lng)
            local_intensity = calculate_intensity(mag, distance, depth)
            countdown = int(distance / S_WAVE_SPEED)
            min_i = float(loc["MIN_INTENSITY"])
            max_i = float(loc["MAX_INTENSITY"])
            triggered = (min_i <= local_intensity <= max_i or (distance < 50 and min_i <= local_intensity)) and countdown > 0 and distance <= MAX_DISTANCE_KM
            event_results.append({"strategy": loc["name"], "distance_km": round(distance,1), "local_intensity": round(local_intensity,1), "countdown_s": countdown, "triggered": triggered})
            if triggered:
                trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc, eq_lat, eq_lng, depth)
        
        SharedState.update_status({"last_event": "{} M{}".format(eq_loc, mag)})
        log_earthquake_event(event_data, event_results)
    
    return event_results

# ==== 主 wolfx WebSocket 循环 ====
def wolfx_loop():
    reconnect_count = 0
    while True:
        ws = None
        try:
            logger.info("正在连接 wolfx WebSocket: %s", WS_URL)
            log_ws_event("INFO", "正在连接 {}".format(WS_URL))
            ws = create_connection(WS_URL, timeout=30, header={"User-Agent": "Mozilla/5.0"})
            ws.sock.settimeout(75)
            reconnect_count += 1
            _wolfx_status.update({"ws_connected": True, "ws_error": "", "ws_reconnects": reconnect_count})
            SharedState.update_status({"ws_connected": True, "ws_error": "", "ws_reconnects": reconnect_count, "last_connect": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            log_ws_event("INFO", "连接成功 (第{}次)".format(reconnect_count))
            logger.info("wolfx 连接成功 (第%d次)", reconnect_count)
            
            while True:
                try:
                    result = ws.recv()
                except (socket.timeout, TimeoutError):
                    continue
                except Exception:
                    raise
                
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
                    process_event(event_data)
                except json.JSONDecodeError:
                    pass
                    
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
        
        logger.info("等待 5 秒后重连...")
        time.sleep(5)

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
            SharedState.update_status({"backup_active": True, "backup_source": "P2P", "last_check": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            
            while True:
                result = ws.recv()
                if not result:
                    continue
                data = json.loads(result)
                if data.get("code") == 551:
                    eq = data.get("earthquake", {})
                    h = eq.get("hypocenter", {})
                    eq_lat, eq_lng, mag, eq_loc = h.get("latitude",0), h.get("longitude",0), h.get("magnitude",0), h.get("name","日本近海")
                    if eq_lat == 0 and eq_lng == 0:
                        continue
                    logger.info("[P2P] 地震: %s M%.1f", eq_loc, mag)
                    event_data = {"type":"eew","api":"p2pquake","Location":eq_loc,"Mag":mag,"Latitude":eq_lat,"Longitude":eq_lng}
                    process_event(event_data)
                    SharedState.update_status({"last_data": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "last_event": "{} M{}".format(eq_loc, mag)})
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

# ==== USGS 备用 ====
def usgs_loop():
    while True:
        time.sleep(10)
        try:
            resp = requests.get(USGS_API, timeout=10)
            if resp.status_code != 200:
                continue
            for feature in resp.json().get("features", []):
                props = feature.get("properties", {})
                coords = feature.get("geometry", {}).get("coordinates", [0,0,0])
                if time.time() - props.get("time",0)/1000 > 300:
                    continue
                event_data = {"type":"eew","api":"usgs","Location":props.get("place",""),"Mag":props.get("mag",0),"Latitude":coords[1],"Longitude":coords[0]}
                process_event(event_data)
        except Exception as e:
            logger.error("[USGS] 异常: %s", e)

# ==== 启动 ====
_wolfx_status = {"ws_connected": False, "ws_error": "", "ws_reconnects": 0}  # 供心跳线程读取

def status_heartbeat():
    """每30秒向monitor同步一次wolfx连接状态，防止monitor重启后状态丢失"""
    while True:
        time.sleep(30)
        SharedState.update_status(dict(_wolfx_status))

if __name__ == "__main__":
    logger.info("=== ws_server 启动 ===")
    threading.Thread(target=p2p_loop, daemon=True, name="p2p-backup").start()
    threading.Thread(target=usgs_loop, daemon=True, name="usgs-backup").start()
    threading.Thread(target=status_heartbeat, daemon=True, name="status-hb").start()
    wolfx_loop()
