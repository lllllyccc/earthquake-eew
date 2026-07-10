# Earthquake EEW - Deployment Guide

## Architecture Overview

```
                          ┌─────────────────────────────────────┐
                          │          Data Sources (Triple)       │
                          ├─────────────┬───────────┬───────────┤
                          │ Primary     │ Backup 1  │ Backup 2  │
                          │ wolfx.jp    │ P2P       │ USGS      │
                          │ WebSocket   │ WebSocket │ Polling   │
                          └──────┬──────┴─────┬─────┴─────┬─────┘
                                 │            │           │
                                 ▼            ▼           ▼
                          ┌─────────────────────────────────────┐
                          │        earthquake-eew (FastAPI)      │
                          │  · Receive/merge multi-source EEW    │
                          │  · Calculate estimated intensity     │
                          │  · Push alerts via Bark              │
                          │  · Web panel (port 8090)             │
                          └──────────────────┬──────────────────┘
                                             │
                          ┌──────────────────┴──────────────────┐
                          │        status-reporter (Health)      │
                          │  · Check every 5 minutes             │
                          │  · Alert after 90min anomaly         │
                          └─────────────────────────────────────┘
```

## Server Info

- User: `ubuntu`
- Path: `/home/ubuntu/earthquake-eew`
- Python venv: `/home/ubuntu/earthquake-eew/venv/`
- Web panel: `http://server-ip:8090`
- Port configurable via `EEW_PORT` env var

## Data Sources

| Source | Type | URL | Description |
|--------|------|-----|-------------|
| wolfx.jp | WebSocket | `wss://ws-api.wolfx.jp/all_eew` | Primary, China EEW |
| P2P Earthquake | WebSocket | `wss://api.p2pquake.net/v2/ws` | Backup, JMA Japan |
| USGS | Polling | `earthquake.usgs.gov/.../significant_hour.geojson` | Backup, global |

**Auto-failover:**
- Primary connected → Backup standby
- Primary disconnected → Backup activates immediately
- Primary recovered → Auto-switch back
- Backoff: 1s → 2s → 4s → ... → 30s

## File Structure

```
earthquake-eew/
├── monitor.py              # Main (FastAPI + WebSocket + backups)
├── status_reporter.py      # Health monitor
├── requirements.txt        # Python dependencies
├── push.bat                # Windows push script
├── deploy/
│   ├── start.sh            # Startup (auto-cleans port conflicts)
│   ├── earthquake-eew.service
│   └── status-reporter.service
├── .github/workflows/
│   └── deploy.yml          # GitHub Actions auto-deploy
└── DEPLOY.md               # This document
```

## Services

### earthquake-eew (Main)

- Receives earthquake data from 3 sources
- Auto-switches data sources on failure
- Calculates estimated intensity per strategy
- Pushes alerts via Bark
- Web panel with real-time dashboard
- Logs earthquake events and WebSocket connections

Startup: `start.sh` → auto-kills port conflicts → starts uvicorn

### status-reporter (Health Check)

- Checks every 5 minutes
- Monitors: port alive → API reachable → WebSocket connected → data freshness
- Alerts only after 90 minutes of continuous anomaly
- Weak notification (single sound, no call)
- Normal status not pushed, only logged

## Web Panel

| Page | Path | Description |
|------|------|-------------|
| Dashboard | `/` | Status cards + strategy management (auto-refresh) |
| Map | `/map` | Leaflet map with epicenter and device locations |
| Logs | `/logs` | Earthquake events with magnitude/trigger filters |
| Connection | `/logs/ws` | WebSocket logs with level filter |
| Push Status | `/push_status` | Manual status push to phone |

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/status` | GET | Server status, data sources, CPU/memory |
| `/api/map_data` | GET | Device locations and earthquake events |

## Common Commands

```bash
# Service status
sudo systemctl status earthquake-eew
sudo systemctl status status-reporter

# Restart services
sudo systemctl restart earthquake-eew
sudo systemctl restart status-reporter

# View logs
journalctl -u earthquake-eew -f
journalctl -u status-reporter -f

# Check WebSocket status
curl -s http://127.0.0.1:8090/api/status | python3 -m json.tool

# View connection logs
tail -20 ~/earthquake-eew/ws_connection.log

# View health check logs
tail -20 ~/earthquake-eew/status_reporter.log

# Check port usage
sudo lsof -i :8090
```

## Alert Rules

| Anomaly | Title | Trigger | Notification |
|---------|-------|---------|--------------|
| Service down | ⚠️ Service anomaly | ≥90 min | Weak (single sound) |
| API unreachable | ⚠️ API anomaly | ≥90 min | Weak (single sound) |
| All sources down | ⚠️ Source anomaly | ≥90 min | Weak (single sound) |
| Data silence | ⚠️ Data interrupted | ≥90 min | Weak (single sound) |

**Note:** Short anomalies (<90 min) only log, no push notification.

## Dependency Management

Server uses venv. To add dependencies:

1. Add to `requirements.txt`
2. Server install: `source venv/bin/activate && pip install xxx`
3. Push code → GitHub Actions auto-installs

## GitHub Actions Auto-Deploy

Push to main branch triggers:

1. SSH to server
2. `git pull origin main`
3. `pip install -r requirements.txt`
4. Copy systemd files and reload
5. Restart both services

Required Secrets:

| Secret | Description |
|--------|-------------|
| `SERVER_HOST` | Server IP |
| `SERVER_USER` | SSH username (ubuntu) |
| `SERVER_SSH_KEY` | SSH private key |

## Notes

- `config.json` is gitignored, maintained separately on server
- First deploy requires configuring strategies and Bark PUSH URL in web panel
- `earthquake_events.json` auto-maintained, max 500 entries
- `ws_connection.log` auto-maintained, max 500 entries
- `start.sh` auto-cleans port conflicts on startup
- Map uses Gaode tiles, stable in China
- Web panel has no auth, restrict port 8090 via firewall
- WebSocket recv timeout set to infinite to avoid disconnection on no data
