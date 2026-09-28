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
    """推送地址来源：SQLite 策略表（多租户）；旧 config.json 仅作回退。"""
    urls = []
    seen = set()
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import db as db_module
        for s in db_module.strategies_legacy():
            url = (s.get("PUSH_URL") or "").strip()
            if url and url not in seen:
                urls.append(url)
                seen.add(url)
    except Exception:
        pass
    if urls:
        return urls
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                for c in cfg:
                    url = c.get("PUSH_URL", "").strip()
                    if url and url not in seen:
                        urls.append(url)
                        seen.add(url)
        except Exception:
            pass
    return urls

def push_alert(title, body, group="EEW_Alert", call="1"):
    """推送告警；返回是否至少成功推送到一个设备（此前不检查结果，失败也被视为已告警）。"""
    ok = False
    for url in load_push_urls():
        try:
            full_url = f"{url}/{title}/{body}"
            params = {"group": group, "level": "critical", "sound": "alarm", "call": call}
            r = requests.get(full_url, params=params, timeout=10)
            if r.status_code == 200:
                ok = True
        except Exception:
            pass
    return ok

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

    ALERT_COOLDOWN_S = 5400   # 同类告警冷却 90 分钟

    def try_alert(alert_type, title, body, call="0"):
        """超过阈值场景调用：推送成功才写冷却时间戳。
        此前先写后推——Bark 推送失败时该类告警会被压制整整一个冷却周期(90分钟)。"""
        if now_ts - last_alerts.get(alert_type, 0) <= ALERT_COOLDOWN_S:
            return
        if push_alert(title, body, call=call):
            last_alerts[alert_type] = now_ts
        else:
            logger.error("告警推送失败，不写冷却、下轮重试: %s", title)

    service_ok = check_service_status()
    if not service_ok:
        time.sleep(10)
        service_ok = check_service_status()
    if not service_ok:
        time.sleep(10)
        service_ok = check_service_status()
    if not service_ok:
        minutes = track_anomaly("service_down")
        if minutes >= ANOMALY_THRESHOLD_MINUTES:
            try_alert("service_down", "⚠️ 预警服务持续异常", f"时间: {now_str}\n服务已中断{int(minutes)}分钟！")
        logger.warning("服务未运行 (%d分钟)", int(minutes))
        return
    
    clear_anomaly("service_down")

    ws = check_ws_status()
    if ws is None:
        time.sleep(5)
        ws = check_ws_status()
    if ws is None:
        minutes = track_anomaly("api_fail")
        if minutes >= ANOMALY_THRESHOLD_MINUTES:
            try_alert("api_fail", "⚠️ 状态API持续异常", f"时间: {now_str}\nAPI已中断{int(minutes)}分钟！")
        logger.warning("状态API无响应 (%d分钟)", int(minutes))
        return
    
    clear_anomaly("api_fail")

    if not ws["connected"]:
        if ws.get("backup_active"):
            clear_anomaly("ws_disconnect")
            logger.info("主源断开，备用源运行中")
        else:
            minutes = track_anomaly("ws_disconnect")
            if minutes >= ANOMALY_THRESHOLD_MINUTES:
                try_alert("ws_disconnect", "⚠️ 数据源持续异常", f"时间: {now_str}\n所有数据源已中断{int(minutes)}分钟！")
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
                    if minutes >= ANOMALY_THRESHOLD_MINUTES:
                        try_alert("data_silence", "⚠️ 数据持续中断", f"时间: {now_str}\n已{int(minutes)}分钟未收到数据！")
                logger.warning("数据中断%d分钟", int(silence_minutes))
                return
        except Exception as e:
            # 时间解析失败不能静默落入"状态正常"分支，否则静默检测整体失效；
            # 保留现有 anomaly 计时，下轮重试
            logger.error("last_data 解析失败: %r (%s)", ws["last_data"], e)
            return

    else:
        # 服务在线但从未收到过任何数据：此前每轮都打"状态正常"，属于检测盲区
        logger.warning("尚未收到任何数据（自启动起无 last_data 记录）")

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
