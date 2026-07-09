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

    def should_alert(alert_type, cooldown=300):
        last = last_alerts.get(alert_type, 0)
        if time.time() - last > cooldown:
            last_alerts[alert_type] = time.time()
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
        if should_alert("service_down"):
            push_alert("🚨 预警服务异常", f"时间: {now_str}\n地震预警服务未运行，端口8090无响应！")
        logger.warning("服务未运行")
        return

    ws = check_ws_status()
    if ws is None:
        time.sleep(5)
        ws = check_ws_status()
    if ws is None:
        if should_alert("api_fail"):
            push_alert("⚠️ 预警服务异常", f"时间: {now_str}\n服务端口正常但无法获取状态API！")
        logger.warning("状态API无响应")
        return

    if not ws["connected"]:
        if ws.get("backup_active"):
            logger.info("主源断开，备用源运行中")
        else:
            if should_alert("ws_disconnect"):
                push_alert("🔌 WebSocket断开", f"时间: {now_str}\n主源和备用源均不可用！\n错误: {ws.get('error', '未知')}\n重连次数: {ws.get('reconnects', 0)}")
            logger.warning("WebSocket断开，无备用源")
        return

    if ws["last_data"]:
        try:
            last_data_time = datetime.strptime(ws["last_data"], "%Y-%m-%d %H:%M:%S")
            silence_minutes = (now - last_data_time).total_seconds() / 60
            if silence_minutes > 10:
                if not ws.get("backup_active"):
                    if should_alert("data_silence"):
                        push_alert("📡 预警数据中断", f"时间: {now_str}\n所有数据源均超过{int(silence_minutes)}分钟未收到数据！", call="0")
                logger.warning("数据中断%d分钟", int(silence_minutes))
                return
        except Exception:
            pass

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
