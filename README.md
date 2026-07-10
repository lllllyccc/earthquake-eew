# 🔴 地震预警系统

基于多数据源冗余的地震预警系统，通过 Bark 推送实时预警通知到手机。

## 功能特性

- **三重数据源冗余** — 主源 (wolfx.jp) + 备用 (P2P/USGS)，自动切换
- **多策略预警** — 同一设备可配置多套预警策略（不同烈度范围、不同推送方式）
- **Web 控制面板** — 日式极简设计，支持仪表盘、地图、日志查看
- **智能健康检测** — 异常持续 90 分钟才推送告警，避免频繁打扰
- **自动部署** — GitHub Actions 自动部署到服务器

## 架构

```
                    ┌─────────────────────────────────┐
                    │        数据源 (三重冗余)          │
                    ├───────────┬───────────┬─────────┤
                    │ wolfx.jp  │ P2P       │ USGS    │
                    │ WebSocket │ WebSocket │ 轮询    │
                    └─────┬─────┴─────┬─────┴────┬────┘
                          │           │          │
                          ▼           ▼          ▼
                    ┌─────────────────────────────────┐
                    │     earthquake-eew (FastAPI)     │
                    │  · 接收/合并多源地震数据          │
                    │  · 计算预估烈度                   │
                    │  · Bark 推送预警                  │
                    │  · Web 控制面板 (端口 8090)       │
                    └───────────────┬─────────────────┘
                                    │
                    ┌───────────────┴─────────────────┐
                    │     status-reporter (健康检测)    │
                    │  · 每 5 分钟检测一次              │
                    │  · 异常持续 90 分钟才告警         │
                    └─────────────────────────────────┘
```

## 快速开始

### 环境要求

- Python 3.10+
- 一台公网服务器 (Ubuntu/Debian)

### 安装

```bash
# 克隆仓库
git clone https://github.com/lllllyccc/earthquake-eew.git
cd earthquake-eew

# 创建虚拟环境
python3 -m venv venv
source venv/bin/activate

# 安装依赖
pip install -r requirements.txt

# 启动服务
python -m uvicorn monitor:app --host 0.0.0.0 --port 8090
```

### 首次配置

1. 打开 `http://你的服务器IP:8090`
2. 在控制台页面添加监控策略
3. 填写 Bark PUSH URL（从 Bark App 获取）
4. 设置经纬度和烈度范围

## Web 面板

| 页面 | 说明 |
|------|------|
| 🏠 控制台 | 仪表盘实时状态 + 策略管理 |
| 🗺️ 地图 | Leaflet 地图显示震中和设备位置 |
| 📋 日志 | 地震事件记录，支持筛选 |
| 🔌 连接 | WebSocket 连接日志 |

## 技术栈

- **后端**: Python / FastAPI / WebSocket
- **前端**: 原生 HTML/CSS/JS（日式极简设计）
- **地图**: Leaflet + 高德瓦片
- **推送**: Bark (iOS)
- **部署**: GitHub Actions + systemd

## 数据源

| 数据源 | 类型 | 说明 |
|--------|------|------|
| [wolfx.jp](https://api.wolfx.jp) | WebSocket | 主源，中国 EEW 实时数据 |
| [P2P 地震情报](https://api.p2pquake.net) | WebSocket | 备用，日本气象厅数据 |
| [USGS](https://earthquake.usgs.gov) | 轮询 | 备用，全球显著地震 |

## 项目结构

```
earthquake-eew/
├── monitor.py              # 主程序
├── status_reporter.py      # 健康检测
├── requirements.txt        # Python 依赖
├── deploy/
│   ├── start.sh            # 启动脚本
│   ├── earthquake-eew.service
│   └── status-reporter.service
└── .github/workflows/
    └── deploy.yml          # 自动部署
```

## 许可

MIT License
