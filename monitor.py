import psutil
import json
import math
import requests
import os
import time
import logging
import threading
from html import escape
from websocket import create_connection
from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse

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
            "SOUND_TYPE": "electronic",
            "CALL_DURATION": "0",
            "PUSH_URL": "https://api.day.app/REDACTED"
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
def calculate_distance(lat1, lng1, lat2, lng2):
    rad_lat1, rad_lng1, rad_lat2, rad_lng2 = map(math.radians, [lat1, lng1, lat2, lng2])
    d_lat = rad_lat2 - rad_lat1
    d_lng = rad_lng2 - rad_lng1
    a = math.sin(d_lat/2)**2 + math.cos(rad_lat1) * math.cos(rad_lat2) * math.sin(d_lng/2)**2
    return 2 * math.asin(math.sqrt(a)) * 6371

def trigger_bark_alert(location, mag, intensity, countdown, loc_cfg, is_test=False):
    title = f"🚨地震预警({'测试' if is_test else loc_cfg['name']})"
    body = f"【避险通知】{location}发生{mag}级地震！预计{countdown}秒后影响 {loc_cfg['name'].split('(')[0]}，预估烈度{intensity:.1f}级！"
    
    base_push_url = loc_cfg.get("PUSH_URL", "").strip()
    if not base_push_url:
        logger.warning("策略 %s 未配置 PUSH_URL，跳过推送", loc_cfg.get("name"))
        return False
        
    url = f"{base_push_url}/{title}/{body}"
    params = {
        "level": "critical" if loc_cfg.get("CALL_DURATION") == "1" else "active",
        "volume": "5", "group": "Earthquake",
        "sound": loc_cfg.get("SOUND_TYPE", "alarm"),
        "call": loc_cfg.get("CALL_DURATION", "1")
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

def earthquake_monitor_thread():
    ws_url = "wss://ws-api.wolfx.jp/all_eew"
    while True:
        ws = None
        try:
            logger.info("正在连接 WebSocket: %s", ws_url)
            ws = create_connection(ws_url, timeout=30)
            logger.info("WebSocket 连接成功")
            while True:
                result = ws.recv()
                if "heartbeat" in result:
                    continue
                event_data = json.loads(result)
                
                if event_data.get("type") == "eew":
                    api_source = event_data.get("api", "unknown")
                    locations_list = load_config()
                    
                    eq_lat = float(event_data.get("Latitude", 0))
                    eq_lng = float(event_data.get("Longitude", 0))
                    mag = float(event_data.get("Mag", 0))
                    eq_loc = event_data.get("Location", "未知")
                    logger.info("收到EEW [%s]: %s %.1f级 (%.2f, %.2f)", api_source, eq_loc, mag, eq_lat, eq_lng)
                    
                    for loc in locations_list:
                        distance = calculate_distance(float(loc["MY_LAT"]), float(loc["MY_LNG"]), eq_lat, eq_lng)
                        local_intensity = 1.5 * mag - 3.5 * math.log10(distance + 1) + 1.0
                        countdown = int(distance / 4.0)
                        
                        min_i = float(loc["MIN_INTENSITY"])
                        max_i = float(loc["MAX_INTENSITY"])
                        
                        in_range = min_i <= local_intensity <= max_i
                        is_close_quake = distance < 50 and min_i <= local_intensity
                        
                        if (in_range or is_close_quake) and countdown > 0:
                            logger.info("触发预警: %s, 距离%.0fkm, 预估烈度%.1f, 倒计时%ds", loc["name"], distance, local_intensity, countdown)
                            trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc)
                            
        except Exception as e:
            logger.error("地震监控线程异常: %s", e, exc_info=True)
            time.sleep(5)
        finally:
            if ws:
                try:
                    ws.close()
                except Exception:
                    pass

threading.Thread(target=earthquake_monitor_thread, daemon=True).start()

# ==================== 3. 升级版分级控制面板 ====================
app = FastAPI()
def get_server_status():
    try:
        monitor_status = "✅ 运行中"
        import socket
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
    cards_html = ""
    for c in cfgs:
        push_url_val = c.get("PUSH_URL", "")
        safe_name = escape(str(c['name']))
        cards_html += f"""
        <div class="card">
            <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:2px solid #fed7d7; padding-bottom:10px; margin-bottom:15px;">
                <h3 style="margin:0; color:#c53030;">📍 {safe_name}</h3>
                <div>
                    <a href="/test/{c['id']}" class="btn-test" style="text-decoration:none; margin-right:10px;">⚡ 测试</a>
                    <a href="/delete/{c['id']}" class="btn-del" style="text-decoration:none;" onclick="return confirm('确定删除该配置吗？')">🗑️ 删除</a>
                </div>
            </div>
            <form action="/update/{c['id']}" method="post">
                <div class="form-row">
                    <div class="form-group">
                        <label>纬度</label>
                        <input type="number" step="0.0001" name="lat" value="{c['MY_LAT']}" required>
                    </div>
                    <div class="form-group">
                        <label>经度</label>
                        <input type="number" step="0.0001" name="lng" value="{c['MY_LNG']}" required>
                    </div>
                </div>
                <div class="form-group">
                    <label>📱 接收端设备 PUSH API</label>
                    <input type="text" name="push_url" value="{push_url_val}" required>
                </div>
                <div class="form-row">
                    <div class="form-group">
                        <label>触发烈度下限 (≥)</label>
                        <input type="number" step="0.1" name="min_intensity" value="{c['MIN_INTENSITY']}" required>
                    </div>
                    <div class="form-group">
                        <label>触发烈度上限 (≤)</label>
                        <input type="number" step="0.1" name="max_intensity" value="{c['MAX_INTENSITY']}" required>
                    </div>
                </div>
                <div class="form-row">
                    <div class="form-group">
                        <label>警报声音</label>
                        <select name="sound">
                            <option value="alarm" {"selected" if c['SOUND_TYPE']=='alarm' else ""}>alarm (防空警报)</option>
                            <option value="electronic" {"selected" if c['SOUND_TYPE']=='electronic' else ""}>electronic (电子音)</option>
                        </select>
                    </div>
                    <div class="form-group">
                        <label>持续呼叫 (30秒轰炸)</label>
                        <select name="call">
                            <option value="1" {"selected" if c['CALL_DURATION']=='1' else ""}>开启 (夜间强震唤醒)</option>
                            <option value="0" {"selected" if c['CALL_DURATION']=='0' else ""}>关闭 (只响一声/无痕提示)</option>
                        </select>
                    </div>
                </div>
                <button type="submit" class="btn">💾 保存当前策略</button>
            </form>
        </div>
        """

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>多策略地震预警控制台</title>
        <style>
            .status-container {{ display: flex; background: #e2e8f0; padding: 10px; border-radius: 8px; margin-bottom: 20px; align-items: center; justify-content: space-between; border: 1px solid #cbd5e0; }}
            .status-bar {{ font-size: 14px; color: #2d3748; font-weight: 500; }}
            .btn-push-status {{ background: #4a5568; color: white; border: none; padding: 6px 12px; border-radius: 6px; font-size: 12px; font-weight: bold; cursor: pointer; text-decoration: none; }}
            .btn-push-status:hover {{ background: #2d3748; }}
            body {{ font-family: -apple-system, sans-serif; background: #f4f6f9; padding: 10px; color: #333; }}
            .container {{ max-width: 600px; margin: 0 auto; }}
            .card {{ background: white; padding: 20px; border-radius: 12px; box-shadow: 0 4px 8px rgba(0,0,0,0.05); margin-bottom: 20px; }}
            .card-add {{ background: #ebf8ff; border: 2px dashed #63b3ed; }}
            h2 {{ text-align: center; color: #e53e3e; }}
            .form-group {{ margin-bottom: 12px; }}
            .form-row {{ display: flex; gap: 10px; }}
            .form-row .form-group {{ flex: 1; }}
            label {{ display: block; font-weight: bold; margin-bottom: 4px; font-size: 13px; }}
            input, select {{ width: 100%; padding: 8px; border: 1px solid #ddd; border-radius: 6px; box-sizing: border-box; font-size: 15px; }}
            .btn {{ width: 100%; padding: 10px; background: #3182ce; color: white; border: none; border-radius: 6px; font-size: 14px; font-weight: bold; cursor: pointer; }}
            .btn-add {{ background: #38a169; }}
            .btn-test {{ background: #ecc94b; color: #744210; padding: 5px 10px; border-radius: 4px; font-size: 12px; font-weight: bold; }}
            .btn-del {{ background: #e53e3e; color: white; padding: 5px 10px; border-radius: 4px; font-size: 12px; font-weight: bold; }}
        </style>
    </head>
    <body>
        <div class="container">
            <h2>🚨 烈度分级定制预警面板</h2>
            
            <div class="status-container">
                <div class="status-bar">⚙️ {server_status}</div>
                <div>
                    <a href="/logs" class="btn-push-status" style="margin-right:8px;">📋 预警日志</a>
                    <a href="/push_status" class="btn-push-status">🚀 推送状态到手机</a>
                </div>
            </div>

            {cards_html}
            <div class="card card-add">
                <h3 style="margin-top:0; color:#2b6cb0;">➕ 添加新的监控策略</h3>
                <form action="/add" method="post">
                    <div class="form-group">
                        <label>策略区分名称</label>
                        <input type="text" name="name" placeholder="例如：成都 (微震轻感提醒) 或 成都 (强震全面轰炸)" required>
                    </div>
                    <div class="form-row">
                        <div class="form-group">
                            <label>纬度</label>
                            <input type="number" step="0.0001" name="lat" required>
                        </div>
                        <div class="form-group">
                            <label>经度</label>
                            <input type="number" step="0.0001" name="lng" required>
                        </div>
                    </div>
                    <div class="form-group">
                        <label>📱 接收端设备 PUSH API</label>
                        <input type="text" name="push_url" placeholder="https://api.day.app/输入该设备的Key" required>
                    </div>
                    <div class="form-row">
                        <div class="form-group">
                            <label>触发烈度下限 (≥)</label>
                            <input type="number" step="0.1" name="min_intensity" value="1.0" required>
                        </div>
                        <div class="form-group">
                            <label>触发烈度上限 (≤)</label>
                            <input type="number" step="0.1" name="max_intensity" value="12.0" required>
                        </div>
                    </div>
                    <div class="form-row">
                        <div class="form-group">
                            <label>警报声音</label>
                            <select name="sound">
                                <option value="alarm">alarm (防空警报)</option>
                                <option value="electronic">electronic (电子音)</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label>持续呼叫</label>
                            <select name="call">
                                <option value="1">开启</option>
                                <option value="0">关闭</option>
                            </select>
                        </div>
                    </div>
                    <button type="submit" class="btn btn-add">➕ 确认添加策略</button>
                </form>
            </div>
        </div>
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
def update_loc(loc_id: int, lat: float = Form(...), lng: float = Form(...), min_intensity: float = Form(...), max_intensity: float = Form(...), sound: str = Form(...), call: str = Form(...), push_url: str = Form(...)):
    cfgs = load_config()
    for c in cfgs:
        if c["id"] == loc_id:
            c["MY_LAT"] = lat
            c["MY_LNG"] = lng
            c["MIN_INTENSITY"] = min_intensity
            c["MAX_INTENSITY"] = max_intensity
            c["SOUND_TYPE"] = sound
            c["CALL_DURATION"] = call
            c["PUSH_URL"] = push_url
            break
    save_config(cfgs)
    return HTMLResponse(f'<script>alert("{escape("当前策略配置更新成功！")}");window.location.href="/";</script>')

@app.post("/add")
def add_loc(name: str = Form(...), lat: float = Form(...), lng: float = Form(...), min_intensity: float = Form(...), max_intensity: float = Form(...), sound: str = Form(...), call: str = Form(...), push_url: str = Form(...)):
    cfgs = load_config()
    new_id = max([c["id"] for c in cfgs]) + 1 if cfgs else 1
    cfgs.append({
        "id": new_id, "name": name, "MY_LAT": lat, "MY_LNG": lng,
        "MIN_INTENSITY": min_intensity, "MAX_INTENSITY": max_intensity,
        "SOUND_TYPE": sound, "CALL_DURATION": call, "PUSH_URL": push_url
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

LOG_PATH = os.path.expanduser("~/earthquake-eew/earthquake.log")

@app.get("/logs", response_class=HTMLResponse)
def view_logs():
    lines = 200
    log_content = ""
    if os.path.exists(LOG_PATH):
        try:
            with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.readlines()
                recent = all_lines[-lines:] if len(all_lines) > lines else all_lines
                log_content = "".join(recent)
        except Exception as e:
            log_content = f"读取日志失败: {e}"
    else:
        log_content = "日志文件不存在"

    log_html = ""
    for l in log_content.splitlines():
        cls = "error" if "ERROR" in l else "warn" if "WARNING" in l else "info" if "INFO" in l else ""
        log_html += f'<div class="line {cls}">{escape(l)}</div>'

    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>预警日志</title>
    <style>
        body {{ font-family: monospace; background: #1a1a2e; color: #e0e0e0; padding: 15px; margin: 0; }}
        .header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; }}
        h2 {{ margin: 0; color: #e94560; }}
        .btn {{ background: #4a5568; color: white; padding: 8px 16px; border-radius: 6px; text-decoration: none; font-size: 14px; }}
        .btn:hover {{ background: #2d3748; }}
        .log-box {{ background: #0f0f23; border: 1px solid #333; border-radius: 8px; padding: 15px; max-height: 80vh; overflow-y: auto; white-space: pre-wrap; word-wrap: break-word; font-size: 13px; line-height: 1.6; }}
        .line {{ border-bottom: 1px solid #1a1a2e; padding: 2px 0; }}
        .line:hover {{ background: #1a1a3e; }}
        .error {{ color: #e94560; }}
        .warn {{ color: #f5a623; }}
        .info {{ color: #4fc3f7; }}
    </style>
</head>
<body>
    <div class="header">
        <h2>预警日志 (最近{lines}行)</h2>
        <div>
            <a href="/logs" class="btn" style="margin-right:8px;">刷新</a>
            <a href="/" class="btn">返回面板</a>
        </div>
    </div>
    <div class="log-box">{log_html}</div>
</body>
</html>"""
