# 地震预警系统 - 部署说明

## 架构概览

```
                          ┌─────────────────────────────────────┐
                          │          数据源 (三重冗余)            │
                          ├─────────────┬───────────┬───────────┤
                          │ 主源        │ 备用1     │ 备用2     │
                          │ wolfx.jp    │ P2P       │ USGS      │
                          │ WebSocket   │ WebSocket │ 轮询      │
                          └──────┬──────┴─────┬─────┴─────┬─────┘
                                 │            │           │
                                 ▼            ▼           ▼
                          ┌─────────────────────────────────────┐
                          │        earthquake-eew (FastAPI)      │
                          │  · 接收/合并多数据源地震数据          │
                          │  · 计算各策略预估烈度                │
                          │  · Bark 推送预警                    │
                          │  · Web 控制面板 (端口 8090)          │
                          └──────────────────┬──────────────────┘
                                             │
                          ┌──────────────────┴──────────────────┐
                          │        status-reporter (健康检测)     │
                          │  · 每 5 分钟检测服务状态              │
                          │  · 异常持续 90 分钟才推送告警         │
                          │  · 弱提醒 (只响一声)                 │
                          └─────────────────────────────────────┘
```

## 服务器信息

- 用户: `ubuntu`
- 路径: `/home/ubuntu/earthquake-eew`
- Python 虚拟环境: `/home/ubuntu/earthquake-eew/venv/`
- Web 面板: `http://服务器IP:8090`
- 端口可通过环境变量 `EEW_PORT` 修改

## 数据源配置

| 数据源 | 类型 | URL | 说明 |
|--------|------|-----|------|
| wolfx.jp | WebSocket | `wss://ws-api.wolfx.jp/all_eew` | 主源，中国 EEW 实时数据 |
| P2P 地震情报 | WebSocket | `wss://api.p2pquake.net/v2/ws` | 备用，日本气象厅数据 |
| USGS | 轮询 | `earthquake.usgs.gov/.../significant_hour.geojson` | 每 10 秒检查全球显著地震 |

**自动切换逻辑：**
- 主源连接 → 备用源待命
- 主源断开 → 立即激活备用源
- 主源恢复 → 自动切回
- 退避策略：5s → 10s → 20s → ... → 120s

## 文件结构

```
earthquake-eew/
├── monitor.py              # 主程序 (FastAPI + WebSocket + 备用源)
├── status_reporter.py      # 健康检测守护进程
├── requirements.txt        # Python 依赖
├── push.bat                # Windows 一键推送脚本
├── deploy/
│   ├── start.sh            # 启动脚本 (自动清理端口冲突)
│   ├── earthquake-eew.service    # 主服务 systemd 配置
│   └── status-reporter.service   # 健康检测 systemd 配置
├── .github/workflows/
│   └── deploy.yml          # GitHub Actions 自动部署
└── DEPLOY.md               # 本文档
```

## 服务说明

### earthquake-eew (主服务)

- 接收三个数据源的地震预警数据
- 自动切换数据源（主源断开时）
- 计算各监控策略的预估烈度
- 通过 Bark 推送预警通知
- 提供 Web 控制面板（仪表盘实时刷新）
- 记录地震事件和 WebSocket 连接日志

启动流程: `start.sh` → 自动杀占用端口的旧进程 → 启动 uvicorn

### status-reporter (健康检测)

- 每 5 分钟检测一次服务状态
- 检测项: 端口存活 → API 可达 → WebSocket 连接 → 数据时效性
- 异常持续 90 分钟后才推送告警（避免频繁打扰）
- 告警使用弱提醒（只响一声，不持续呼叫）
- 正常状态不推送，只记录日志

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

## 常用运维命令

```bash
# 查看服务状态
sudo systemctl status earthquake-eew
sudo systemctl status status-reporter

# 重启服务
sudo systemctl restart earthquake-eew
sudo systemctl restart status-reporter

# 查看实时日志
journalctl -u earthquake-eew -f
journalctl -u status-reporter -f

# 查看 WebSocket 状态
curl -s http://127.0.0.1:8090/api/status | python3 -m json.tool

# 查看连接日志
tail -20 ~/earthquake-eew/ws_connection.log

# 查看健康检测日志
tail -20 ~/earthquake-eew/status_reporter.log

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
5. 重启两个服务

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
- Web 面板无认证，建议通过防火墙限制 8090 端口访问
- WebSocket recv 超时设为无限等待，避免无数据时断开
