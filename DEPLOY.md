# Earthquake EEW - Deployment Guide

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                        ws_server.py                             │
│  (Standalone WebSocket Data Collector)                          │
│  · wolfx.jp WebSocket (primary)                                │
│  · P2P Earthquake WebSocket (backup)                           │
│  · USGS Polling (backup)                                       │
│  · Heartbeat ping response per wolfx docs                      │
│  · ws.sock.settimeout(75) to avoid client bug                  │
└──────────────────────────┬──────────────────────────────────────┘
                           │ HTTP POST /api/ws_status
                           ▼
┌─────────────────────────────────────────────────────────────────┐
│                    earthquake-eew (FastAPI)                      │
│  · Web panel (port 8090)                                       │
│  · Strategy management & intensity calculation                 │
│  · Bark push notifications                                     │
│  · Map, logs, connection logs                                  │
│  · /api/ws_status receives data from ws_server                 │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────┴──────────────────────────────────────┐
│                  status-reporter (Health Check)                  │
│  · Check every 5 minutes                                       │
│  · Alert after 90min anomaly                                   │
│  · Weak notification (single sound)                            │
└─────────────────────────────────────────────────────────────────┘
```

## Server Info

- User: `ubuntu`
- Path: `/home/ubuntu/earthquake-eew`
- Python venv: `/home/ubuntu/earthquake-eew/venv/`
- Web panel: `http://server-ip:8090`
- Port configurable via `EEW_PORT` env var

## Services

| Service | Description | systemd |
|---------|-------------|---------|
| earthquake-eew | FastAPI web panel + alert engine | earthquake-eew.service |
| ws-server | WebSocket data collector (wolfx/P2P/USGS) | ws-server.service |
| status-reporter | Health monitor, 5min check, 90min alert | status-reporter.service |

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
- P2P backoff: 30s → 600s (Cloudflare 429 handling)

## File Structure

```
earthquake-eew/
├── monitor.py              # FastAPI web panel + alert engine
├── ws_server.py            # Standalone WebSocket data collector
├── status_reporter.py      # Health monitor
├── requirements.txt        # Python dependencies
├── push.bat                # Windows push script
├── deploy/
│   ├── start.sh            # Startup (auto-cleans port conflicts)
│   ├── earthquake-eew.service
│   ├── ws-server.service
│   └── status-reporter.service
├── .github/workflows/
│   └── deploy.yml          # GitHub Actions auto-deploy
└── DEPLOY.md               # This document
```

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
| `/api/config` | GET | Monitoring strategies (used by ws_server) |
| `/api/ws_status` | POST | WebSocket status sync (used by ws_server) |

## Common Commands

```bash
# Service status
sudo systemctl status earthquake-eew
sudo systemctl status ws-server
sudo systemctl status status-reporter

# Restart services
sudo systemctl restart earthquake-eew
sudo systemctl restart ws-server
sudo systemctl restart status-reporter

# View logs
journalctl -u earthquake-eew -f
journalctl -u ws-server -f
journalctl -u status-reporter -f

# Check WebSocket status
curl -s http://127.0.0.1:8090/api/status | python3 -m json.tool

# View connection logs
tail -20 ~/earthquake-eew/ws_connection.log

# View ws_server logs
tail -20 ~/earthquake-eew/ws_server.log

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
5. Restart all three services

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
- Web panel now has invite-code accounts (see docs/compose/spec/account-system.md); keep 8090 behind reverse-proxy/HTTPS and set EEW_ADMIN_EMAIL/EEW_ADMIN_PASSWORD on first boot
- Optional `EEW_PANEL_URL` sets the default public panel URL used in push notification detail links; a strategy's own Panel URL takes precedence, and when neither is set the detail link is omitted
- WebSocket uses `ws.sock.settimeout(75)` to avoid websocket-client CLOSE frame bug
- Earthquake list data (cenc_eqlist/jma_eqlist) only logs, does not trigger alerts
