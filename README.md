# 🔴 Earthquake Early Warning System

A multi-source redundant earthquake early warning system with real-time Bark push notifications.

> 地震预警系统 — 基于多数据源冗余，通过 Bark 推送实时预警通知到手机。

## Features / 功能特性

- **Triple Data Source Redundancy** — Primary (wolfx.jp) + Backup (P2P/USGS) with automatic failover
- **Multi-Strategy Alerts** — Configure multiple alert strategies per device (different intensity ranges, push modes)
- **Web Control Panel** — Japanese minimalist design with dashboard, map, and log viewer
- **Smart Health Monitoring** — Alerts only after 90 minutes of continuous anomaly
- **Auto Deployment** — GitHub Actions auto-deploy to server

> 三重数据源冗余，多策略预警，日式极简 Web 面板，智能健康检测，GitHub Actions 自动部署。

## Architecture / 架构

```
                    ┌─────────────────────────────────┐
                    │      Data Sources (Triple)       │
                    │        数据源 (三重冗余)          │
                    ├───────────┬───────────┬─────────┤
                    │ wolfx.jp  │ P2P       │ USGS    │
                    │ WebSocket │ WebSocket │ Polling │
                    └─────┬─────┴─────┬─────┴────┬────┘
                          │           │          │
                          ▼           ▼          ▼
                    ┌─────────────────────────────────┐
                    │     earthquake-eew (FastAPI)     │
                    │  · Merge multi-source EEW data   │
                    │  · Calculate estimated intensity │
                    │  · Push alerts via Bark           │
                    │  · Web panel (port 8090)          │
                    └───────────────┬─────────────────┘
                                    │
                    ┌───────────────┴─────────────────┐
                    │    status-reporter (Health)       │
                    │  · Check every 5 minutes          │
                    │  · Alert after 90min anomaly      │
                    └─────────────────────────────────┘
```

## Quick Start / 快速开始

### Requirements / 环境要求

- Python 3.10+
- A public server (Ubuntu/Debian)

### Installation / 安装

```bash
git clone https://github.com/lllllyccc/earthquake-eew.git
cd earthquake-eew

python3 -m venv venv
source venv/bin/activate

pip install -r requirements.txt

python -m uvicorn monitor:app --host 0.0.0.0 --port 8090
```

### First Setup / 首次配置

1. Open `http://your-server-ip:8090`
2. Add monitoring strategies on the dashboard
3. Fill in Bark PUSH URL (from Bark App)
4. Set coordinates and intensity range

## Web Panel / Web 面板

| Page | Description |
|------|-------------|
| 🏠 Dashboard | Real-time status + strategy management / 实时状态 + 策略管理 |
| 🗺️ Map | Leaflet map with epicenter and device locations / 地图显示震中和设备位置 |
| 📋 Logs | Earthquake event records with filters / 地震事件记录，支持筛选 |
| 🔌 Connection | WebSocket connection logs / WebSocket 连接日志 |

## Tech Stack / 技术栈

- **Backend**: Python / FastAPI / WebSocket
- **Frontend**: Vanilla HTML/CSS/JS (Japanese minimalist design / 日式极简设计)
- **Map**: Leaflet + Gaode tiles / 高德瓦片
- **Push**: Bark (iOS)
- **Deploy**: GitHub Actions + systemd

## Data Sources / 数据源

| Source | Type | Description |
|--------|------|-------------|
| [wolfx.jp](https://api.wolfx.jp) | WebSocket | Primary, China EEW real-time data / 主源，中国 EEW 实时数据 |
| [P2P Earthquake](https://api.p2pquake.net) | WebSocket | Backup, JMA Japan data / 备用，日本气象厅数据 |
| [USGS](https://earthquake.usgs.gov) | Polling | Backup, global significant earthquakes / 备用，全球显著地震 |

## Project Structure / 项目结构

```
earthquake-eew/
├── monitor.py              # Main program / 主程序
├── status_reporter.py      # Health monitor / 健康检测
├── requirements.txt        # Python dependencies
├── deploy/
│   ├── start.sh            # Startup script / 启动脚本
│   ├── earthquake-eew.service
│   └── status-reporter.service
└── .github/workflows/
    └── deploy.yml          # Auto deployment / 自动部署
```

## License / 许可

MIT License
