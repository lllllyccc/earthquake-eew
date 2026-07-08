import psutil
import json
import math
import requests
import os
import threading
from websocket import create_connection
from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse

CONFIG_PATH = os.path.expanduser("~/earthquake-eew/config.json")

# ==================== 1. 配置读写逻辑 ====================
def load_config():
    # 默认加入 MAX_INTENSITY 字段
    default = [
        {
            "id": 1, 
            "name": "攀枝花东区 (微震轻感)", 
            "MY_LAT": 26.57, 
            "MY_LNG": 101.71, 
            "MIN_INTENSITY": 1.0, 
            "MAX_INTENSITY": 2.9, # 👈 烈度上限
            "SOUND_TYPE": "electronic", # 轻感用电子音
            "CALL_DURATION": "0", # 不轰炸
            "PUSH_URL": "https://api.day.app/REDACTED"
        }
    ]
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
                # 兼容旧配置，如果没有 MAX_INTENSITY 则默认给个 12.0 (即无上限)
                for c in cfg:
                    if "MAX_INTENSITY" not in c:
                        c["MAX_INTENSITY"] = 12.0
                return cfg
        except: pass
    return default

def save_config(config_data):
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(config_data, f, indent=4)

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
    if not base_push_url: return False
        
    url = f"{base_push_url}/{title}/{body}"
    params = {
        "level": "critical" if loc_cfg.get("CALL_DURATION") == "1" else "active",
        "volume": "5", "group": "Earthquake",
        "sound": loc_cfg.get("SOUND_TYPE", "alarm"),
        "call": loc_cfg.get("CALL_DURATION", "1")
    }
    try: 
        res = requests.get(url, params=params)
        return res.status_code == 200
    except: 
        return False

def earthquake_monitor_thread():
    ws_url = "wss://ws-api.wolfx.jp/all_eew"
    while True:
        try:
            ws = create_connection(ws_url)
            while True:
                result = ws.recv()
                if "heartbeat" in result: continue
                event_data = json.loads(result)
                
                if event_data.get("type") == "eew" and event_data.get("api") == "cenc_eew":
                    locations_list = load_config()
                    
                    eq_lat = float(event_data["Latitude"])
                    eq_lng = float(event_data["Longitude"])
                    mag = float(event_data["Mag"])
                    eq_loc = event_data["Location"]
                    
                    for loc in locations_list:
                        distance = calculate_distance(float(loc["MY_LAT"]), float(loc["MY_LNG"]), eq_lat, eq_lng)
                        local_intensity = 1.5 * mag - 3.5 * math.log10(distance + 1) + 1.0
                        countdown = int(distance / 4.0)
                        
                        min_i = float(loc["MIN_INTENSITY"])
                        max_i = float(loc["MAX_INTENSITY"])
                        
                        # 核心改动：不仅要大于等于最低烈度，还要小于等于最高烈度上限
                        if (min_i <= local_intensity <= max_i and countdown > 0) or (distance < 50 and countdown > 0 and min_i <= local_intensity):
                            trigger_bark_alert(eq_loc, mag, local_intensity, countdown, loc)
                            
        except Exception as e:
            import time
            time.sleep(5)

threading.Thread(target=earthquake_monitor_thread, daemon=True).start()

# ==================== 3. 升级版分级控制面板 ====================
app = FastAPI()
def get_server_status():
    """获取本机运行状态"""
    try:
        # 简单检查监控进程是否存在
        monitor_status = "✅ 运行中"
        # 这一行逻辑：检查 8090 是否被监听
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', 8090)) != 0:
                monitor_status = "❌ 已停止"
        
        return f"监控: {monitor_status} | CPU: {psutil.cpu_percent()}% | 内存: {psutil.virtual_memory().percent}%"
    except:
        return "状态获取失败"
@app.get("/", response_class=HTMLResponse)
def index():
    cfgs = load_config()
    server_status = get_server_status()
    cards_html = ""
    for c in cfgs:
        push_url_val = c.get("PUSH_URL", "")
        cards_html += f"""
        <div class="card">
            <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:2px solid #fed7d7; padding-bottom:10px; margin-bottom:15px;">
                <h3 style="margin:0; color:#c53030;">📍 {c['name']}</h3>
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
                <a href="/push_status" class="btn-push-status">🚀 推送状态到手机</a>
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
    
    # 1. 使用 set() 集合自动过滤掉重复的 PUSH_URL 链接
    unique_urls = set()
    for c in cfgs:
        base_push_url = c.get("PUSH_URL", "").strip()
        if base_push_url:
            unique_urls.add(base_push_url)
            
    if not unique_urls:
        return HTMLResponse('<script>alert("推送失败：配置中未找到有效的 PUSH API！");window.location.href="/";</script>')
    
    # 2. 获取当前最新的硬件状态文本
    status_text = get_server_status()
    
    # 3. 遍历去重后的链接，每个设备只发送一次
    success_count = 0
    for base_push_url in unique_urls:
        title = "📊 服务器运行状态报告"
        body = f"【当前状态】{status_text}"
        url = f"{base_push_url}/{title}/{body}"
        params = {
            "group": "ServerStatus",
            "icon": "https://cdn-icons-png.flaticon.com/512/1810/1810673.png", # 状态专属小图标
            "sound": "calm" # 状态报告用温和的声音
        }
        try:
            res = requests.get(url, params=params)
            if res.status_code == 200:
                success_count += 1
        except:
            pass
            
    alert_msg = f"成功向 {success_count} 个独立设备推送了服务器状态！" if success_count > 0 else "推送失败，请检查 PUSH API 配置！"
    return HTMLResponse(f'<script>alert("{alert_msg}");window.location.href="/";</script>')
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
    return HTMLResponse('<script>alert("当前策略配置更新成功！");window.location.href="/";</script>')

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
    return RedirectResponse(url="/", status_code=303)

@app.get("/delete/{loc_id}")
def delete_loc(loc_id: int):
    cfgs = load_config()
    cfgs = [c for c in cfgs if c["id"] != loc_id]
    save_config(cfgs)
    return RedirectResponse(url="/", status_code=303)

@app.get("/test/{loc_id}")
def test_loc(loc_id: int):
    cfgs = load_config()
    for c in cfgs:
        if c["id"] == loc_id:
            success = trigger_bark_alert(location="[策略测试]", mag=6.0, intensity=(c["MIN_INTENSITY"] + c["MAX_INTENSITY"])/2 if c["MAX_INTENSITY"] < 12 else c["MIN_INTENSITY"], countdown=12, loc_cfg=c, is_test=True)
            alert_msg = f"【{c['name']}】分级策略测试已发送，请查收！" if success else "发送失败！"
            return HTMLResponse(f'<script>alert("{alert_msg}");window.location.href="/";</script>')
    return RedirectResponse(url="/", status_code=303)
