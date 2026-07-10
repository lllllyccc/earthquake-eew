# 🔴 Earthquake Early Warning System

A multi-source redundant earthquake early warning system with real-time Bark push notifications.

## Features

- **Triple Data Source Redundancy** — Primary (wolfx.jp) + Backup (P2P/USGS) with automatic failover
- **Multi-Strategy Alerts** — Configure multiple alert strategies per device (different intensity ranges, push modes)
- **Web Control Panel** — Japanese minimalist design with dashboard, map, and log viewer
- **Smart Health Monitoring** — Alerts only after 90 minutes of continuous anomaly
- **Auto Deployment** — GitHub Actions auto-deploy to server

## Architecture

```
                    ┌─────────────────────────────────┐
                    │      Data Sources (Triple)       │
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

## Quick Start

### Requirements

- Python 3.10+
- A public server (Ubuntu/Debian)

### Installation

```bash
git clone https://github.com/lllllyccc/earthquake-eew.git
cd earthquake-eew

python3 -m venv venv
source venv/bin/activate

pip install -r requirements.txt

python -m uvicorn monitor:app --host 0.0.0.0 --port 8090
```

### First Setup

1. Open `http://your-server-ip:8090`
2. Add monitoring strategies on the dashboard
3. Fill in Bark PUSH URL (from Bark App)
4. Set coordinates and intensity range

## Web Panel

| Page | Description |
|------|-------------|
| 🏠 Dashboard | Real-time status + strategy management |
| 🗺️ Map | Leaflet map with epicenter and device locations |
| 📋 Logs | Earthquake event records with filters |
| 🔌 Connection | WebSocket connection logs |

## Tech Stack

- **Backend**: Python / FastAPI / WebSocket
- **Frontend**: Vanilla HTML/CSS/JS (Japanese minimalist design)
- **Map**: Leaflet + Gaode tiles
- **Push**: Bark (iOS)
- **Deploy**: GitHub Actions + systemd

## Data Sources

| Source | Type | Description |
|--------|------|-------------|
| [wolfx.jp](https://api.wolfx.jp) | WebSocket | Primary, China EEW real-time data |
| [P2P Earthquake](https://api.p2pquake.net) | WebSocket | Backup, JMA Japan data |
| [USGS](https://earthquake.usgs.gov) | Polling | Backup, global significant earthquakes |

## Project Structure

```
earthquake-eew/
├── monitor.py              # Main program
├── status_reporter.py      # Health monitor
├── requirements.txt        # Python dependencies
├── deploy/
│   ├── start.sh            # Startup script
│   ├── earthquake-eew.service
│   └── status-reporter.service
└── .github/workflows/
    └── deploy.yml          # Auto deployment
```

## License

MIT License
