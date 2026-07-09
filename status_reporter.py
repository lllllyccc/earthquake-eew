import psutil
import requests
import socket
import json
import os
import time
import sys
import logging
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(os.path.expanduser("~/earthquake-eew/status_reporter.log"), encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("status_reporter")

CONFIG_PATH = os.path.expanduser("~/earthquake-eew/config.json")
SERVER_PORT = int(os.environ.get("EEW_PORT", "8090"))
CHECK_INTERVAL = 300
ANOMALY_THRESHOLD_MINUTES = 90

anomaly_start = {}

def load_push_urls():
    urls = []
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                seen = set()
                for c in cfg:
                    url = c.get("PUSH_URL", "").strip()
                    if url and url not in seen:
                        urls.append(url)
                        seen.add(url)
        except Exception:
            pass
    return urls

def push_alert(title, body, group="EEW_Alert", call="1"):
    for url in load_push_urls():
        try:
            full_url = f"{url}/{title}/{body}"
            params = {"group": group, "level": "critical", "sound": "alarm", "call": call}
            requests.get(full_url, params=params, timeout=10)
        except Exception:
            pass

def check_service_status(port=SERVER_PORT):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', port)) == 0:
                return True
    except Exception:
        pass
    return False

def check_ws_status():
    try:
        resp = requests.get(f"http://127.0.0.1:{SERVER_PORT}/api/status", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            return {
                "connected": data.get("ws_connected", False),
                "backup_active": data.get("backup_active", False),
                "last_data": data.get("ws_last_data"),
                "error": data.get("ws_error"),
                "reconnects": data.get("ws_reconnects", 0)
            }
    except Exception:
        pass
    return None

def check_and_alert(last_alerts=None):
    if last_alerts is None:
        last_alerts = {}
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M")
    now_ts = time.time()

    def track_anomaly(anomaly_type):
        if anomaly_type not in anomaly_start:
            anomaly_start[anomaly_type] = now_ts
        return (now_ts - anomaly_start[anomaly_type]) / 60

    def clear_anomaly(anomaly_type):
        anomaly_start.pop(anomaly_type, None)

    def should_alert(alert_type, cooldown=5400):
        last = last_alerts.get(alert_type, 0)
        if now_ts - last > cooldown:
            last_alerts[alert_type] = now_ts
            return True
        return False

    service_ok = check_service_status()
    if not service_ok:
        time.sleep(10)
        service_ok = check_service_status()
    if not service_ok:
        time.sleep(10)
        service_ok = check_service_status()
    if not service_ok:
        minutes = track_anomaly("service_down")
        if minutes >= ANOMALY_THRESHOLD_MINUTES and should_alert("service_down"):
            push_alert("⚠️ 预警服务持续异常", f"时间: {now_str}\n服务已中断{int(minutes)}分钟！", call="0")
        logger.warning("服务未运行 (%d分钟)", int(minutes))
        return
    
    clear_anomaly("service_down")

    ws = check_ws_status()
    if ws is None:
        time.sleep(5)
        ws = check_ws_status()
    if ws is None:
        minutes = track_anomaly("api_fail")
        if minutes >= ANOMALY_THRESHOLD_MINUTES and should_alert("api_fail"):
            push_alert("⚠️ 状态API持续异常", f"时间: {now_str}\nAPI已中断{int(minutes)}分钟！", call="0")
        logger.warning("状态API无响应 (%d分钟)", int(minutes))
        return
    
    clear_anomaly("api_fail")

    if not ws["connected"]:
        if ws.get("backup_active"):
            clear_anomaly("ws_disconnect")
            logger.info("主源断开，备用源运行中")
        else:
            minutes = track_anomaly("ws_disconnect")
            if minutes >= ANOMALY_THRESHOLD_MINUTES and should_alert("ws_disconnect"):
                push_alert("⚠️ 数据源持续异常", f"时间: {now_str}\n所有数据源已中断{int(minutes)}分钟！", call="0")
            logger.warning("WebSocket断开，无备用源 (%d分钟)", int(minutes))
        return
    
    clear_anomaly("ws_disconnect")

    if ws["last_data"]:
        try:
            last_data_time = datetime.strptime(ws["last_data"], "%Y-%m-%d %H:%M:%S")
            silence_minutes = (now - last_data_time).total_seconds() / 60
            if silence_minutes > 10:
                if not ws.get("backup_active"):
                    minutes = track_anomaly("data_silence")
                    if minutes >= ANOMALY_THRESHOLD_MINUTES and should_alert("data_silence"):
                        push_alert("⚠️ 数据持续中断", f"时间: {now_str}\n已{int(minutes)}分钟未收到数据！", call="0")
                logger.warning("数据中断%d分钟", int(silence_minutes))
                return
        except Exception:
            pass
    
    clear_anomaly("data_silence")
    logger.info("状态正常")

if __name__ == "__main__":
    if "--daemon" in sys.argv:
        logger.info("健康检测守护进程已启动，每 %d 分钟检测一次", CHECK_INTERVAL // 60)
        last_alerts = {}
        while True:
            try:
                check_and_alert(last_alerts)
            except Exception as e:
                logger.error("检测异常: %s", e)
            time.sleep(CHECK_INTERVAL)
    else:
        check_and_alert()
