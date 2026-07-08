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

ws_status = {
    "connected": False,
    "last_connect": None,
    "last_data": None,
    "last_event": None,
    "reconnect_count": 0,
    "error": None
}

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
            "PUSH_URL": ""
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
    except Exception:
        pass

def earthquake_monitor_thread():
    ws_url = "wss://ws-api.wolfx.jp/all_eew"
    while True:
        ws = None
        try:
            logger.info("正在连接 WebSocket: %s", ws_url)
            log_ws_event("INFO", f"正在连接 {ws_url}")
            ws_status["error"] = None
            ws = create_connection(ws_url, timeout=60, ping_interval=20, ping_timeout=10)
            ws_status["connected"] = True
            ws_status["last_connect"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ws_status["reconnect_count"] += 1
            log_ws_event("INFO", f"连接成功 (第{ws_status['reconnect_count']}次)")
            logger.info("WebSocket 连接成功")
            while True:
                result = ws.recv()
                if not result:
                    continue
                if "heartbeat" in result:
                    continue
                ws_status["last_data"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                event_data = json.loads(result)
                
                if event_data.get("type") == "eew":
                    api_source = event_data.get("api", "unknown")
                    locations_list = load_config()
                    
                    eq_lat = float(event_data.get("Latitude", 0))
                    eq_lng = float(event_data.get("Longitude", 0))
                    mag = float(event_data.get("Mag", 0))
                    eq_loc = event_data.get("Location", "未知")
                    logger.info("收到EEW [%s]: %s %.1f级 (%.2f, %.2f)", api_source, eq_loc, mag, eq_lat, eq_lng)
                    
                    event_results = []
                    for loc in locations_list:
                        distance = calculate_distance(float(loc["MY_LAT"]), float(loc["MY_LNG"]), eq_lat, eq_lng)
                        local_intensity = 1.5 * mag - 3.5 * math.log10(distance + 1) + 1.0
                        countdown = int(distance / 4.0)
                        
                        min_i = float(loc["MIN_INTENSITY"])
                        max_i = float(loc["MAX_INTENSITY"])
                        
                        in_range = min_i <= local_intensity <= max_i
                        is_close_quake = distance < 50 and min_i <= local_intensity
                        triggered = (in_range or is_close_quake) and countdown > 0
                        
                        event_results.append({
                            "strategy": loc["name"],
                            "distance_km": round(distance, 1),
                            "local_intensity": round(local_intensity, 1),
                            "countdown_s": countdown,
                            "triggered": triggered
                        })
                        
                        if triggered:
                            logger.info("触发预警: %s, 距离%.0fkm, 预估烈度%.1f, 倒计时%ds", loc["name"], distance, local_intensity, countdown)
                            trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc)
                    
                    log_earthquake_event(event_data, event_results)
                    ws_status["last_event"] = f"{eq_loc} M{mag}"
                            
        except Exception as e:
            ws_status["connected"] = False
            ws_status["error"] = str(e)[:100]
            log_ws_event("ERROR", f"连接断开: {e}")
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

@app.get("/api/status")
def api_status():
    return {
        "server_ok": True,
        "ws_connected": ws_status["connected"],
        "ws_last_data": ws_status.get("last_data"),
        "ws_last_event": ws_status.get("last_event"),
        "ws_error": ws_status.get("error"),
        "ws_reconnects": ws_status.get("reconnect_count", 0),
        "cpu": psutil.cpu_percent(),
        "memory": psutil.virtual_memory().percent
    }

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
    cards_html = ""
    for c in cfgs:
        push_url_val = c.get("PUSH_URL", "")
        safe_name = escape(str(c['name']))
        cards_html += f"""
        <div class="strategy-card">
            <div class="strategy-header" onclick="toggleStrategy({c['id']})">
                <div>
                    <div class="strategy-name">{safe_name}</div>
                    <div class="strategy-meta">烈度 {c['MIN_INTENSITY']} - {c['MAX_INTENSITY']} · {'防空警报' if c['SOUND_TYPE']=='alarm' else '电子音'} · {'持续呼叫' if c['CALL_DURATION']=='1' else '单次提醒'}</div>
                </div>
                <div class="strategy-actions">
                    <a href="/test/{c['id']}" class="btn-test" onclick="event.stopPropagation()">测试</a>
                    <a href="/delete/{c['id']}" class="btn-del" onclick="event.stopPropagation(); return confirm('确定删除？')">删除</a>
                    <span id="chevron-{c['id']}" class="chevron">▼</span>
                </div>
            </div>
            <div id="strategy-{c['id']}" class="strategy-body">
                <form action="/update/{c['id']}" method="post">
                    <div class="form-row">
                        <div class="form-group"><label>纬度</label><input type="number" step="0.0001" name="lat" value="{c['MY_LAT']}" required></div>
                        <div class="form-group"><label>经度</label><input type="number" step="0.0001" name="lng" value="{c['MY_LNG']}" required></div>
                    </div>
                    <div class="form-group"><label>Bark PUSH URL</label><input type="text" name="push_url" value="{push_url_val}" required></div>
                    <div class="form-row">
                        <div class="form-group"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="{c['MIN_INTENSITY']}" required></div>
                        <div class="form-group"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="{c['MAX_INTENSITY']}" required></div>
                    </div>
                    <div class="form-row">
                        <div class="form-group">
                            <label>警报声音</label>
                            <select name="sound">
                                <option value="alarm" {"selected" if c['SOUND_TYPE']=='alarm' else ""}>防空警报</option>
                                <option value="electronic" {"selected" if c['SOUND_TYPE']=='electronic' else ""}>电子音</option>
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
                    <button type="submit" class="btn-save">保存修改</button>
                </form>
            </div>
        </div>
        """

    return f"""
    <!DOCTYPE html>
    <html lang="zh-CN">
    <head>
        <meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>地震预警控制台</title>
        <style>
            * {{ margin: 0; padding: 0; box-sizing: border-box; }}
            body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #f8fafc; color: #1e293b; min-height: 100vh; }}
            
            nav {{ background: white; border-bottom: 1px solid #e2e8f0; padding: 0 20px; position: sticky; top: 0; z-index: 100; }}
            .nav-inner {{ max-width: 800px; margin: 0 auto; display: flex; align-items: center; justify-content: space-between; height: 56px; }}
            .nav-brand {{ font-size: 18px; font-weight: 700; color: #e53e3e; display: flex; align-items: center; gap: 8px; }}
            .nav-links {{ display: flex; gap: 4px; }}
            .nav-link {{ padding: 8px 16px; border-radius: 8px; text-decoration: none; font-size: 14px; font-weight: 500; color: #64748b; transition: all 0.15s; }}
            .nav-link:hover {{ background: #f1f5f9; color: #1e293b; }}
            .nav-link.active {{ background: #e53e3e; color: white; }}
            
            .main {{ max-width: 800px; margin: 0 auto; padding: 24px 20px; }}
            
            .dashboard {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 24px; }}
            .stat-card {{ background: white; border-radius: 12px; padding: 16px; border: 1px solid #e2e8f0; }}
            .stat-icon {{ width: 36px; height: 36px; border-radius: 10px; display: flex; align-items: center; justify-content: center; font-size: 18px; margin-bottom: 10px; }}
            .stat-icon.green {{ background: #dcfce7; }}
            .stat-icon.blue {{ background: #dbeafe; }}
            .stat-icon.orange {{ background: #fed7aa; }}
            .stat-icon.red {{ background: #fecaca; }}
            .stat-value {{ font-size: 20px; font-weight: 700; color: #1e293b; margin-bottom: 2px; }}
            .stat-label {{ font-size: 12px; color: #94a3b8; }}
            
            .section {{ margin-bottom: 24px; }}
            .section-header {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px; }}
            .section-title {{ font-size: 16px; font-weight: 600; color: #1e293b; }}
            
            .strategy-card {{ background: white; border: 1px solid #e2e8f0; border-radius: 12px; margin-bottom: 12px; overflow: hidden; }}
            .strategy-header {{ padding: 16px; display: flex; align-items: center; justify-content: space-between; cursor: pointer; transition: background 0.15s; }}
            .strategy-header:hover {{ background: #f8fafc; }}
            .strategy-name {{ font-weight: 600; font-size: 15px; color: #1e293b; }}
            .strategy-meta {{ font-size: 13px; color: #94a3b8; margin-top: 4px; }}
            .strategy-actions {{ display: flex; gap: 8px; }}
            .strategy-actions a {{ padding: 6px 12px; border-radius: 6px; font-size: 12px; font-weight: 500; text-decoration: none; }}
            .btn-test {{ background: #fef3c7; color: #92400e; }}
            .btn-del {{ background: #fee2e2; color: #991b1b; }}
            .strategy-body {{ padding: 0 16px 16px; display: none; border-top: 1px solid #f1f5f9; }}
            .strategy-body.open {{ display: block; padding-top: 16px; }}
            .strategy-body form {{ display: flex; flex-direction: column; gap: 12px; }}
            .form-row {{ display: flex; gap: 12px; }}
            .form-row > div {{ flex: 1; }}
            .form-group label {{ display: block; font-size: 12px; font-weight: 500; color: #64748b; margin-bottom: 6px; text-transform: uppercase; letter-spacing: 0.5px; }}
            .form-group input, .form-group select {{ width: 100%; padding: 10px 12px; border: 1px solid #e2e8f0; border-radius: 8px; font-size: 14px; transition: border-color 0.15s; }}
            .form-group input:focus, .form-group select:focus {{ outline: none; border-color: #3b82f6; box-shadow: 0 0 0 3px rgba(59,130,246,0.1); }}
            .btn-save {{ padding: 10px 20px; background: #3b82f6; color: white; border: none; border-radius: 8px; font-size: 14px; font-weight: 500; cursor: pointer; transition: background 0.15s; }}
            .btn-save:hover {{ background: #2563eb; }}
            
            .add-card {{ background: white; border: 2px dashed #cbd5e0; border-radius: 12px; padding: 20px; text-align: center; cursor: pointer; transition: all 0.15s; }}
            .add-card:hover {{ border-color: #3b82f6; background: #f8fafc; }}
            .add-card-text {{ color: #64748b; font-size: 14px; }}
            .add-form {{ display: none; background: white; border: 1px solid #e2e8f0; border-radius: 12px; padding: 20px; }}
            .add-form.open {{ display: block; }}
            
            .badge {{ display: inline-flex; align-items: center; gap: 4px; padding: 4px 10px; border-radius: 20px; font-size: 12px; font-weight: 500; }}
            .badge-green {{ background: #dcfce7; color: #166534; }}
            .badge-red {{ background: #fee2e2; color: #991b1b; }}
            .badge-gray {{ background: #f1f5f9; color: #64748b; }}
            
            .chevron {{ transition: transform 0.2s; font-size: 12px; color: #94a3b8; }}
            .chevron.open {{ transform: rotate(180deg); }}
        </style>
    </head>
    <body>
        <nav>
            <div class="nav-inner">
                <div class="nav-brand">🔴 地震预警</div>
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
                    <div class="stat-icon {'green' if ws_status['connected'] else 'red'}">🌐</div>
                    <div class="stat-value">{'已连接' if ws_status['connected'] else '断开'}</div>
                    <div class="stat-label">WebSocket 状态</div>
                </div>
                <div class="stat-card">
                    <div class="stat-icon blue">📊</div>
                    <div class="stat-value">{ws_status.get('reconnect_count', 0)}</div>
                    <div class="stat-label">重连次数</div>
                </div>
                <div class="stat-card">
                    <div class="stat-icon orange">⚡</div>
                    <div class="stat-value">{len(cfgs)}</div>
                    <div class="stat-label">监控策略</div>
                </div>
                <div class="stat-card">
                    <div class="stat-icon green">📡</div>
                    <div class="stat-value" style="font-size:14px; line-height:1.4;">{ws_status.get('last_event', '—')[:12] if ws_status.get('last_event') else '—'}</div>
                    <div class="stat-label">最近预警</div>
                </div>
            </div>
            
            <div class="section">
                <div class="section-header">
                    <span class="section-title">监控策略</span>
                    <button class="btn-save" onclick="toggleAddForm()" style="width:auto; padding:8px 16px; font-size:13px;">+ 添加策略</button>
                </div>
                
                <div id="addForm" class="add-form">
                    <form action="/add" method="post">
                        <div class="form-group">
                            <label>策略名称</label>
                            <input type="text" name="name" placeholder="例如：成都 (微震轻感提醒)" required>
                        </div>
                        <div class="form-row">
                            <div class="form-group"><label>纬度</label><input type="number" step="0.0001" name="lat" required></div>
                            <div class="form-group"><label>经度</label><input type="number" step="0.0001" name="lng" required></div>
                        </div>
                        <div class="form-group">
                            <label>Bark PUSH URL</label>
                            <input type="text" name="push_url" placeholder="https://api.day.app/你的Key" required>
                        </div>
                        <div class="form-row">
                            <div class="form-group"><label>烈度下限</label><input type="number" step="0.1" name="min_intensity" value="1.0" required></div>
                            <div class="form-group"><label>烈度上限</label><input type="number" step="0.1" name="max_intensity" value="12.0" required></div>
                        </div>
                        <div class="form-row">
                            <div class="form-group">
                                <label>警报声音</label>
                                <select name="sound">
                                    <option value="alarm">防空警报</option>
                                    <option value="electronic">电子音</option>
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
                        <button type="submit" class="btn-save">确认添加</button>
                    </form>
                </div>
                
                {cards_html}
            </div>
        </div>
        
        <script>
        function toggleAddForm() {{
            document.getElementById('addForm').classList.toggle('open');
        }}
        function toggleStrategy(id) {{
            var body = document.getElementById('strategy-' + id);
            var chevron = document.getElementById('chevron-' + id);
            body.classList.toggle('open');
            chevron.classList.toggle('open');
        }}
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

EVENT_LOG_PATH = os.path.expanduser("~/earthquake-eew/earthquake_events.json")


def log_earthquake_event(event_data, results):
    try:
        events = []
        if os.path.exists(EVENT_LOG_PATH):
            with open(EVENT_LOG_PATH, "r", encoding="utf-8") as f:
                events = json.load(f)
        
        event = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": event_data.get("api", "unknown"),
            "location": event_data.get("Location", "未知"),
            "magnitude": event_data.get("Mag", 0),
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
                <span>距离 {r['distance_km']}km</span>
                <span>烈度 {r['local_intensity']}</span>
                <span>倒计时 {r['countdown_s']}s</span>
                <span>{status}</span>
            </div>"""
        
        mag = ev.get("magnitude", 0)
        mag_class = "mag-major" if float(mag) >= 5 else "mag-moderate" if float(mag) >= 3 else "mag-minor"
        triggered_any = any(r["triggered"] for r in ev.get("results", []))
        card_class = "card-triggered" if triggered_any else "card-normal"
        
        cards_html += f"""
        <div class="event-card {card_class}">
            <div class="event-header">
                <div>
                    <span class="{mag_class}">M{escape(str(mag))}</span>
                    <span class="event-loc">{escape(ev.get('location', '未知'))}</span>
                </div>
                <span class="event-time">{escape(ev.get('time', ''))}</span>
            </div>
            <div class="event-meta">来源: {escape(ev.get('source', ''))} | 坐标: {ev.get('latitude', 0)}, {ev.get('longitude', 0)}</div>
            <div class="results-box">{results_html}</div>
        </div>"""

    if not filtered:
        cards_html = '<div class="empty">暂无匹配的地震记录</div>' if events else '<div class="empty">暂无地震记录，等待 WebSocket 推送数据...</div>'

    checked_triggered = "checked" if triggered_only else ""
    return f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>地震预警日志</title>
    <style>
        body {{ font-family: -apple-system, sans-serif; background: #0f0f1a; color: #e0e0e0; padding: 15px; margin: 0; }}
        .header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; }}
        h2 {{ margin: 0; color: #e94560; font-size: 20px; }}
        .btn {{ background: #4a5568; color: white; padding: 8px 16px; border-radius: 6px; text-decoration: none; font-size: 13px; }}
        .btn:hover {{ background: #2d3748; }}
        .filter-bar {{ display: flex; gap: 12px; align-items: center; background: #1a1a2e; padding: 12px; border-radius: 8px; margin-bottom: 15px; flex-wrap: wrap; }}
        .filter-bar label {{ font-size: 13px; color: #aaa; }}
        .filter-bar input, .filter-bar select {{ background: #12122a; border: 1px solid #333; color: #e0e0e0; padding: 5px 10px; border-radius: 4px; font-size: 13px; }}
        .filter-bar .btn {{ padding: 5px 12px; font-size: 12px; }}
        .event-card {{ background: #1a1a2e; border: 1px solid #2a2a4a; border-radius: 10px; padding: 16px; margin-bottom: 12px; }}
        .card-triggered {{ border-left: 4px solid #e94560; }}
        .card-normal {{ border-left: 4px solid #4a5568; }}
        .event-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }}
        .event-loc {{ font-size: 16px; font-weight: bold; margin-left: 10px; }}
        .event-time {{ color: #888; font-size: 13px; }}
        .event-meta {{ color: #666; font-size: 12px; margin-bottom: 10px; }}
        .mag-major {{ background: #e94560; color: white; padding: 2px 8px; border-radius: 4px; font-weight: bold; font-size: 14px; }}
        .mag-moderate {{ background: #f5a623; color: #333; padding: 2px 8px; border-radius: 4px; font-weight: bold; font-size: 14px; }}
        .mag-minor {{ background: #4a5568; color: white; padding: 2px 8px; border-radius: 4px; font-weight: bold; font-size: 14px; }}
        .results-box {{ background: #12122a; border-radius: 6px; padding: 10px; }}
        .result-row {{ display: flex; gap: 15px; padding: 6px 0; border-bottom: 1px solid #1a1a3a; font-size: 13px; flex-wrap: wrap; }}
        .result-row:last-child {{ border-bottom: none; }}
        .result-name {{ font-weight: bold; color: #4fc3f7; min-width: 150px; }}
        .empty {{ text-align: center; color: #666; padding: 40px; font-size: 14px; }}
    </style>
</head>
<body>
    <div class="header">
        <h2>地震预警日志 ({len(filtered)}/{len(events)} 条)</h2>
        <div>
            <a href="/logs" class="btn" style="margin-right:8px;">刷新</a>
            <a href="/" class="btn">返回面板</a>
        </div>
    </div>
    <form class="filter-bar" method="get" action="/logs">
        <label>最低震级:</label>
        <input type="number" name="min_mag" step="0.5" min="0" max="10" value="{min_mag}">
        <label><input type="checkbox" name="triggered_only" value="1" {checked_triggered}> 仅已触发</label>
        <button type="submit" class="btn">筛选</button>
        <a href="/logs" class="btn" style="text-decoration:none;">重置</a>
    </form>
    {cards_html}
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
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>WebSocket 连接日志</title>
    <style>
        body {{ font-family: -apple-system, sans-serif; background: #0f0f1a; color: #e0e0e0; padding: 15px; margin: 0; }}
        .header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 15px; }}
        h2 {{ margin: 0; color: #e94560; font-size: 20px; }}
        .btn {{ background: #4a5568; color: white; padding: 8px 16px; border-radius: 6px; text-decoration: none; font-size: 13px; }}
        .btn:hover {{ background: #2d3748; }}
        .filter-bar {{ display: flex; gap: 12px; align-items: center; background: #1a1a2e; padding: 12px; border-radius: 8px; margin-bottom: 15px; flex-wrap: wrap; }}
        .filter-bar label {{ font-size: 13px; color: #aaa; }}
        .filter-bar select {{ background: #12122a; border: 1px solid #333; color: #e0e0e0; padding: 5px 10px; border-radius: 4px; font-size: 13px; }}
        .filter-bar .btn {{ padding: 5px 12px; font-size: 12px; }}
        .log-box {{ background: #1a1a2e; border: 1px solid #2a2a4a; border-radius: 10px; padding: 15px; max-height: 80vh; overflow-y: auto; }}
        .log-line {{ font-family: monospace; font-size: 13px; padding: 4px 0; border-bottom: 1px solid #1a1a3a; }}
        .log-info {{ color: #4fc3f7; }}
        .log-warn {{ color: #f5a623; }}
        .log-error {{ color: #e94560; }}
        .empty {{ text-align: center; color: #666; padding: 40px; }}
    </style>
</head>
<body>
    <div class="header">
        <h2>WebSocket 连接日志 ({len(filtered)} 条)</h2>
        <div>
            <a href="/logs/ws" class="btn" style="margin-right:8px;">刷新</a>
            <a href="/" class="btn">返回面板</a>
        </div>
    </div>
    <form class="filter-bar" method="get" action="/logs/ws">
        <label>日志级别:</label>
        <select name="level">{options_html}</select>
        <button type="submit" class="btn">筛选</button>
        <a href="/logs/ws" class="btn" style="text-decoration:none;">重置</a>
    </form>
    <div class="log-box">{log_html}</div>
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
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>预警地图</title>
    <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
    <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
    <style>
        body { margin: 0; font-family: -apple-system, sans-serif; }
        #map { width: 100%; height: 100vh; }
        .top-bar { position: fixed; top: 10px; left: 50%; transform: translateX(-50%); z-index: 1000; display: flex; gap: 8px; align-items: center; background: rgba(26,26,46,0.95); padding: 8px 16px; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.3); }
        .top-bar h3 { margin: 0; color: #e94560; font-size: 15px; }
        .btn { background: #4a5568; color: white; padding: 6px 14px; border-radius: 6px; text-decoration: none; font-size: 12px; font-weight: bold; }
        .btn:hover { background: #2d3748; }
        .legend { position: fixed; bottom: 20px; left: 10px; z-index: 1000; background: rgba(26,26,46,0.95); padding: 12px; border-radius: 8px; font-size: 12px; color: #e0e0e0; }
        .legend-item { display: flex; align-items: center; gap: 8px; margin: 4px 0; }
        .legend-dot { width: 12px; height: 12px; border-radius: 50%; }
        .legend-tri { width: 0; height: 0; border-left: 6px solid transparent; border-right: 6px solid transparent; border-bottom: 12px solid; }
    </style>
</head>
<body>
    <div class="top-bar">
        <h3>预警地图</h3>
        <a href="/" class="btn">返回面板</a>
    </div>
    <div id="map"></div>
    <div class="legend">
        <div style="font-weight:bold; margin-bottom:6px;">图例</div>
        <div class="legend-item"><div class="legend-dot" style="background:#3182ce;"></div> 监控设备</div>
        <div class="legend-item"><div class="legend-tri" style="border-bottom-color:#e94560;"></div> 触发预警的地震</div>
        <div class="legend-item"><div class="legend-tri" style="border-bottom-color:#f5a623;"></div> 未触发的地震</div>
    </div>
    <script>
        var map = L.map('map').setView([30, 104], 5);
        L.tileLayer('https://webrd01.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}', {
            attribution: '&copy; 高德地图', maxZoom: 18
        }).addTo(map);

        var deviceIcon = L.divIcon({
            html: '<div style="background:#3182ce;width:14px;height:14px;border-radius:50%;border:2px solid white;box-shadow:0 1px 4px rgba(0,0,0,0.5);"></div>',
            iconSize: [14, 14], iconAnchor: [7, 7], className: ''
        });

        function eqIcon(color) {
            return L.divIcon({
                html: '<div style="width:0;height:0;border-left:8px solid transparent;border-right:8px solid transparent;border-bottom:14px solid '+color+';filter:drop-shadow(0 1px 2px rgba(0,0,0,0.5));"></div>',
                iconSize: [16, 14], iconAnchor: [8, 14], className: ''
            });
        }

        fetch('/api/map_data').then(r => r.json()).then(function(data) {
            var bounds = [];
            
            data.devices.forEach(function(d) {
                var m = L.marker([d.lat, d.lng], {icon: deviceIcon}).addTo(map);
                m.bindPopup('<b>📍 ' + d.name + '</b><br>烈度范围: ' + d.min_intensity + ' - ' + d.max_intensity);
                bounds.push([d.lat, d.lng]);
            });

            data.earthquakes.forEach(function(e) {
                var color = e.triggered ? '#e94560' : '#f5a623';
                var m = L.marker([e.lat, e.lng], {icon: eqIcon(color)}).addTo(map);
                m.bindPopup('<b>M' + e.magnitude + ' ' + e.location + '</b><br>' + e.time + (e.triggered ? '<br>🔴 已触发预警' : ''));
                bounds.push([e.lat, e.lng]);
            });

            if (bounds.length > 0) {
                map.fitBounds(bounds, {padding: [50, 50]});
            }
        });
    </script>
</body>
</html>"""
