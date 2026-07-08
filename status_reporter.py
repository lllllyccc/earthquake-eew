import psutil
import requests
import socket
import json
import os
import time
import sys
from datetime import datetime

CONFIG_PATH = os.path.expanduser("~/earthquake-eew/config.json")
EVENT_LOG_PATH = os.path.expanduser("~/earthquake-eew/earthquake_events.json")
INTERVAL_HOURS = 4
INTERVAL_SECONDS = INTERVAL_HOURS * 3600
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

def push_alert(title, body, group="EEW_Alert"):
    for url in load_push_urls():
        try:
            full_url = f"{url}/{title}/{body}"
            params = {"group": group, "level": "critical", "sound": "alarm", "call": "1"}
            requests.get(full_url, params=params, timeout=10)
        except Exception:
            pass

def check_service_status(port=8090):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', port)) == 0:
                return True
    except Exception:
        pass
    return False

def check_ws_status():
    try:
        resp = requests.get("http://127.0.0.1:8090/api/status", timeout=5)
        if resp.status_code == 200:
            data = resp.json()
            return {
                "connected": data.get("ws_connected", False),
                "last_data": data.get("ws_last_data"),
                "error": data.get("ws_error"),
                "reconnects": data.get("ws_reconnects", 0)
            }
    except Exception:
        pass
    return None

def check_and_alert():
    now = datetime.now()
    now_str = now.strftime("%Y-%m-%d %H:%M")

    service_ok = check_service_status()
    if not service_ok:
        push_alert("🚨 预警服务异常", f"时间: {now_str}\n地震预警服务未运行，端口8090无响应！")
        print(f"[{now_str}] ⚠️ 服务未运行，已推送告警")
        return

    ws = check_ws_status()
    if ws is None:
        push_alert("⚠️ 预警服务异常", f"时间: {now_str}\n服务端口正常但无法获取状态API！")
        print(f"[{now_str}] ⚠️ 状态API无响应，已推送告警")
        return

    if not ws["connected"]:
        push_alert("🔌 WebSocket断开", f"时间: {now_str}\n与上游预警服务器连接已断开！\n错误: {ws.get('error', '未知')}\n重连次数: {ws.get('reconnects', 0)}")
        print(f"[{now_str}] ⚠️ WebSocket断开，已推送告警")
        return

    if ws["last_data"]:
        try:
            last_data_time = datetime.strptime(ws["last_data"], "%Y-%m-%d %H:%M:%S")
            silence_minutes = (now - last_data_time).total_seconds() / 60
            if silence_minutes > 60:
                push_alert("📡 预警数据中断", f"时间: {now_str}\nWebSocket已连接但超过{int(silence_minutes)}分钟未收到数据！")
                print(f"[{now_str}] ⚠️ 数据中断{int(silence_minutes)}分钟，已推送告警")
                return
        except Exception:
            pass

    cpu = psutil.cpu_percent()
    mem = psutil.virtual_memory().percent
    title = "🛡️ 服务器状态正常"
    body = (f"时间: {now_str}\n"
            f"监控服务: ✅ 运行中\n"
            f"WebSocket: ✅ 已连接\n"
            f"最近数据: {ws.get('last_data', '—')}\n"
            f"最近预警: {ws.get('last_event', '—')}\n"
            f"CPU: {cpu}%\n"
            f"内存: {mem}%")

    for url in load_push_urls():
        try:
            full_url = f"{url}/{title}/{body}"
            requests.get(full_url, params={"group": "ServerStatus", "sound": "calm"}, timeout=10)
        except Exception:
            pass
    print(f"[{now_str}] 状态正常，已推送报告")

if __name__ == "__main__":
    if "--daemon" in sys.argv:
        print(f"状态报告守护进程已启动")
        print(f"  定时报告: 每 {INTERVAL_HOURS} 小时")
        print(f"  健康检测: 每 {CHECK_INTERVAL // 60} 分钟")
        alert_counter = 0
        while True:
            try:
                check_and_alert()
            except Exception as e:
                print(f"检测异常: {e}")
            alert_counter += CHECK_INTERVAL
            if alert_counter >= INTERVAL_SECONDS:
                alert_counter = 0
            time.sleep(CHECK_INTERVAL)
    else:
        check_and_alert()
