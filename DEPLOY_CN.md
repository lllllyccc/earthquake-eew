# 地震预警系统 - 部署说明

## 架构概览

```
┌─────────────────────────────────────────────────────────────────┐
│                        ws_server.py                             │
│  (独立 WebSocket 数据采集进程)                                   │
│  · wolfx.jp WebSocket (主源)                                    │
│  · P2P 地震情报 WebSocket (备用)                                │
│  · USGS 轮询 (备用)                                             │
│  · 按 wolfx 文档回复心跳 ping                                   │
│  · ws.sock.settimeout(75) 绕过客户端库 bug                      │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTP POST /api/ws_status
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                    earthquake-eew (FastAPI)                      │
│  · Web 控制面板 (端口 8090)                                     │
│  · 策略管理与烈度计算                                           │
│  · Bark 推送预警                                               │
│  · 地图、日志、连接日志                                         │
│  · /api/ws_status 接收 ws_server 状态                          │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────┴──────────────────────────────────────┐
│                  status-reporter (健康检测)                      │
│  · 每 5 分钟检测一次                                            │
│  · 异常持续 90 分钟才告警                                       │
│  · 弱提醒 (只响一声)                                            │
└─────────────────────────────────────────────────────────────────┘
```

## 服务器信息

- 用户: `ubuntu`
- 路径: `/home/ubuntu/earthquake-eew`
- Python 虚拟环境: `/home/ubuntu/earthquake-eew/venv/`
- Web 面板: `http://服务器IP:8090`
- 端口可通过环境变量 `EEW_PORT` 修改

## 服务列表

| 服务 | 说明 | systemd |
|------|------|---------|
| earthquake-eew | FastAPI Web 面板 + 预警引擎 | earthquake-eew.service |
| ws-server | WebSocket 数据采集 (wolfx/P2P/USGS) | ws-server.service |
| status-reporter | 健康检测，5分钟检查，90分钟告警 | status-reporter.service |

## 数据源配置

| 数据源 | 类型 | URL | 说明 |
|--------|------|-----|------|
| wolfx.jp | WebSocket | `wss://ws-api.wolfx.jp/all_eew` | 主源，中国 EEW 实时数据 |
| P2P 地震情报 | WebSocket | `wss://api.p2pquake.net/v2/ws` | 备用，日本气象厅数据 |
| USGS | 轮询 | `earthquake.usgs.gov/.../significant_hour.geojson` | 备用，全球显著地震 |

**自动切换逻辑：**
- 主源连接 → 备用源待命
- 主源断开 → 立即激活备用源
- 主源恢复 → 自动切回
- P2P 退避：30s → 600s（Cloudflare 429 处理）

## 文件结构

```
earthquake-eew/
├── monitor.py              # FastAPI Web 面板 + 预警引擎
├── ws_server.py            # 独立 WebSocket 数据采集进程
├── status_reporter.py      # 健康检测守护进程
├── requirements.txt        # Python 依赖
├── push.bat                # Windows 一键推送脚本
├── deploy/
│   ├── start.sh            # 启动脚本 (自动清理端口冲突)
│   ├── earthquake-eew.service    # 主服务 systemd 配置
│   ├── ws-server.service         # 数据采集 systemd 配置
│   └── status-reporter.service   # 健康检测 systemd 配置
├── .github/workflows/
│   └── deploy.yml          # GitHub Actions 自动部署
└── DEPLOY_CN.md            # 本文档
```

## Web 面板功能

| 页面 | 路径 | 说明 |
|------|------|------|
| 控制台 | `/` | 仪表盘 + 策略管理（自动刷新） |
| 预警地图 | `/map` | Leaflet 地图显示震中和设备位置 |
| 预警日志 | `/logs` | 地震事件记录，支持震级和触发状态筛选 |
| 连接日志 | `/logs/ws` | WebSocket 连接日志，支持按级别筛选 |
| 推送状态 | `/push_status` | 手动推送服务器状态到手机 |

## API 接口

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/status` | GET | 返回服务状态、数据源状态、CPU/内存 |
| `/api/map_data` | GET | 返回设备位置和地震事件列表 |
| `/api/config` | GET | 返回监控策略 (ws_server 调用) |
| `/api/ws_status` | POST | WebSocket 状态同步 (ws_server 调用) |

## 常用运维命令

```bash
# 查看服务状态
sudo systemctl status earthquake-eew
sudo systemctl status ws-server
sudo systemctl status status-reporter

# 重启服务
sudo systemctl restart earthquake-eew
sudo systemctl restart ws-server
sudo systemctl restart status-reporter

# 查看实时日志
journalctl -u earthquake-eew -f
journalctl -u ws-server -f
journalctl -u status-reporter -f

# 查看 WebSocket 状态
curl -s http://127.0.0.1:8090/api/status | python3 -m json.tool

# 查看连接日志
tail -20 ~/earthquake-eew/ws_connection.log

# 查看 ws_server 日志
tail -20 ~/earthquake-eew/ws_server.log

# 检查端口占用
sudo lsof -i :8090
```

## 告警规则

| 异常类型 | 告警标题 | 触发条件 | 提醒方式 |
|----------|----------|----------|----------|
| 服务未运行 | ⚠️ 预警服务持续异常 | 中断 ≥90 分钟 | 弱提醒 (一声) |
| API 不可达 | ⚠️ 状态API持续异常 | 中断 ≥90 分钟 | 弱提醒 (一声) |
| 数据源全部断开 | ⚠️ 数据源持续异常 | 中断 ≥90 分钟 | 弱提醒 (一声) |
| 数据中断 | ⚠️ 数据持续中断 | ≥90 分钟无数据 | 弱提醒 (一声) |

**注意：** 短暂异常（<90分钟）不会推送告警，只记录日志。

## 依赖管理

服务器使用 venv 隔离环境。新增依赖时：

1. 加到 `requirements.txt`
2. 服务器安装: `source venv/bin/activate && pip install xxx`
3. 推送代码后 GitHub Actions 自动安装

## GitHub Actions 自动部署

push 到 main 分支后自动执行:

1. SSH 到服务器
2. `git pull origin main`
3. `pip install -r requirements.txt`
4. 复制 systemd 服务文件并 reload
5. 重启三个服务

需要配置的 Secrets:

| Secret | 说明 |
|--------|------|
| `SERVER_HOST` | 服务器 IP |
| `SERVER_USER` | SSH 用户名 (ubuntu) |
| `SERVER_SSH_KEY` | SSH 私钥 |

## 注意事项

- `config.json` 已 gitignore，不随代码同步，需在服务器上单独维护
- 首次部署需在 Web 面板配置监控策略和 Bark PUSH URL
- `earthquake_events.json` 自动维护，最多保留 500 条记录
- `ws_connection.log` 自动维护，最多保留 500 条记录
- `start.sh` 会在每次启动时自动清理端口冲突，无需手动 kill
- 地图使用高德瓦片，国内访问稳定
- Web 面板已启用邀请码账号体系（见 docs/compose/spec/account-system.md）；8090 端口应置于反向代理/HTTPS 之后，并在首次启动时设置 EEW_ADMIN_EMAIL/EEW_ADMIN_PASSWORD
- 可选环境变量 `EEW_PANEL_URL` 用于设置推送详情链接的默认面板地址；策略自身的 Panel URL 优先，两者都未设置时推送不附带详情链接
- WebSocket 使用 `ws.sock.settimeout(75)` 绕过 websocket-client 的 CLOSE frame bug
- 地震列表数据 (cenc_eqlist/jma_eqlist) 仅记录日志，不触发预警推送
