import psutil
import requests
import socket
import json
import os
import time
import sys
from datetime import datetime

CONFIG_PATH = os.path.expanduser("~/earthquake-eew/config.json")
INTERVAL_HOURS = 4
INTERVAL_SECONDS = INTERVAL_HOURS * 3600

def load_first_push_url():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                for c in cfg:
                    url = c.get("PUSH_URL", "").strip()
                    if url:
                        return url
        except Exception:
            pass
    return None

def check_monitor_status(port=8090):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', port)) == 0:
                return "✅ 运行中"
    except Exception:
        pass
    return "❌ 已停止"

def send_status():
    bark_url = load_first_push_url()
    if not bark_url:
        print("未找到有效的 PUSH_URL 配置，无法发送状态报告")
        return

    cpu = psutil.cpu_percent(interval=1)
    mem = psutil.virtual_memory()
    monitor_status = check_monitor_status(8090)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    
    title = "🛡️ 服务器状态报告"
    content = (f"时间: {now}\n"
               f"监控: {monitor_status}\n"
               f"CPU: {cpu}%\n"
               f"内存: {mem.percent}%")

    try:
        url = f"{bark_url}/{title}/{content}?group=ServerStatus"
        requests.get(url, timeout=5)
        print(f"[{now}] 状态汇报已发送，监控状态: {monitor_status}")
    except Exception as e:
        print(f"发送失败: {e}")

if __name__ == "__main__":
    if "--daemon" in sys.argv:
        print(f"状态报告守护进程已启动，每 {INTERVAL_HOURS} 小时推送一次")
        while True:
            try:
                send_status()
            except Exception as e:
                print(f"推送异常: {e}")
            time.sleep(INTERVAL_SECONDS)
    else:
        send_status()
