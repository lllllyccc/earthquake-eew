# 地震预警系统 - 部署说明

## 架构概览

```
GitHub (main) ──push──> GitHub Actions ──SSH──> Ubuntu VPS
                                                 │
                              ┌───────────────────┼───────────────────┐
                              │                   │                   │
                        earthquake-eew       status-reporter      config.json
                          (FastAPI)           (健康检测)           (本地维护)
                              │                   │
                    ┌─────────┴─────────┐         │
                    │                   │         │
              WebSocket监听        Web控制台     每5分钟检测
              (wss://wolfx.jp)     (端口8090)    异常自动推送
```

## 服务器信息

- 用户: `ubuntu`
- 路径: `/home/ubuntu/earthquake-eew`
- Python 虚拟环境: `/home/ubuntu/earthquake-eew/venv/`
- Web 面板: `http://服务器IP:8090`

## 文件结构

```
earthquake-eew/
├── monitor.py              # 主程序 (FastAPI + WebSocket)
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

- 接收上游 WebSocket 地震预警数据
- 计算各监控策略的预估烈度
- 通过 Bark 推送预警通知
- 提供 Web 控制面板 (端口 8090)
- API 接口: `/api/status` (返回 JSON 状态)

启动流程: `start.sh` → 自动杀占用端口的旧进程 → 启动 uvicorn

### status-reporter (健康检测)

- 每 5 分钟检测一次服务状态
- 检测项: 端口存活 → API 可达 → WebSocket 连接 → 数据时效性
- 异常时自动推送告警到手机 (带去重，5分钟冷却)
- 每 4 小时推送一次正常状态报告

## Web 面板功能

| 页面 | 路径 | 说明 |
|------|------|------|
| 主面板 | `/` | 系统状态 + WebSocket 状态卡片 + 策略管理 |
| 预警日志 | `/logs` | 地震事件记录 (震级/距离/烈度/是否触发) |
| 推送状态 | `/push_status` | 手动推送服务器状态到手机 |
| 状态 API | `/api/status` | JSON 格式状态数据 |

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

# 手动触发健康检测
source venv/bin/activate
python status_reporter.py

# 查看 WebSocket 状态
curl http://127.0.0.1:8090/api/status

# 检查端口占用
sudo lsof -i :8090
```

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

## 告警规则

| 异常类型 | 告警标题 | 冷却时间 |
|----------|----------|----------|
| 服务未运行 | 🚨 预警服务异常 | 5 分钟 |
| API 不可达 | ⚠️ 预警服务异常 | 5 分钟 |
| WebSocket 断开 | 🔌 WebSocket断开 | 5 分钟 |
| 数据中断 >60分钟 | 📡 预警数据中断 | 5 分钟 |

## 注意事项

- `config.json` 已 gitignore，不随代码同步，需在服务器上单独维护
- `earthquake_events.json` 自动维护，最多保留 500 条记录
- `start.sh` 会在每次启动时自动清理端口冲突，无需手动 kill
- WebSocket 接收所有 EEW 源数据 (不限 cenc_eew)
