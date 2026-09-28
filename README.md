# 🔴 Earthquake Early Warning System (EEW)

A multi-source redundant earthquake early warning system powered by a **physics-based instrumental intensity engine**: the national standard GB 18306—2015 four-zone attenuation relations serve as the physical prior, fused with GEM global active-fault geometry, Vs30 site effects, and multi-source uncertainty propagation, mapped to instrumental intensity per GB/T 17742—2020, then pushed to phones via Bark with countdown and full algorithm details.

Full derivation, formulas, and validation are documented in the [research paper (Chinese)](PAPER-地震预警烈度估算方法.md), which is also rendered online inside the web console.

## ✨ Core Algorithm

### Calculation Pipeline

```
Magnitude / epicenter / depth → magnitude normalization & jitter control
  → source geometry (point/line smoothstep transition + GEM probabilistic weighting)
  → attenuation zone (GB 18306—2015 four zones, 40 km boundary blending)
  → Vs30 site effects (four-level fallback + independent PGA/PGV amplification)
  → PGA/PGV attenuation prediction (with high-frequency absorption term)
  → deep-event correction & near-field saturation → far-field dual truncation
  → instrumental intensity mapping (GB/T 17742—2020)
  → multi-source σ synthesis & exceedance probability P(I≥T)
```

### 1) Physical Prior: GB 18306—2015 Four-Zone Attenuation

- Zones are switched automatically by coordinates: **East Strong-Motion Region / Moderate Region / Xinjiang Region / Tibet-Qinghai Region**, each with its own long-axis PGA/PGV coefficients and magnitude segments (M≤6.5 / M>6.5). Official applicable range: M4.5~8.0 (moderate zone 4.5~7.0), R≤200 km, rock site.
- The attenuation includes a high-frequency medium absorption term `-D·Rhyp` for smooth continuous log-decay in the far field.
- **Zone-boundary blending**: a 40 km buffer blends coefficients near zone borders to avoid intensity steps when a target crosses a boundary.
- **Far-field extrapolation + dual truncation**: beyond 200 km the same relation is extrapolated; a point is declared "no feel" when PGA<0.5 cm/s² or PGV<0.2 cm/s (configurable).
- **Near-field saturation**: for M≥7.5, PGA is clamped to the physical limit of 1.2 g (1176 cm/s²); an optional tanh continuous-saturation mode is available.
- **Deep-event correction** transitions continuously: 60–100 km is the main correction band; 30–120 km only marks deep-source uncertainty — no hard-threshold jumps.

### 2) Source Geometry: Point/Line smoothstep + GEM Fault Probability Weighting

- **Continuous transition instead of hard switching**: M≤6.0 uses a pure point source; 6.0–7.5 uses a smoothstep weight (zero derivative at both ends, so small magnitude updates cannot cause intensity jumps); M≥7.5 fully enables the line source.
- **GEM Global Active Faults Database** (2,603 polylines): multiple candidates are probability-weighted by distance likelihood, slip rate, and a subduction-thrust prior; per-candidate ground motion is computed point-wise and mixed in log space, `lgY_mix = Σpᵢ·lgYᵢ`, with a conservative worst-case candidate bound (better to over-warn).
- **Localized rupture length**: Wells–Coppersmith M–L relations calibrated by slip type (strike-slip / reverse / generic); the **envelope factor κ(M)** ramps smoothly from 2.0 to 2.5 (M6→M8.5) to cover worst-case unilateral/bilateral rupture.
- **Fallback where no fault is hit**: azimuth-uncertainty ellipse + radial envelope, so isolated regions are not missed.
- **Delayed USGS focal-mechanism updates** (tolerance 50 km / 10 min / 0.5 mag): fused at high weight with GEM once matched, emitting a `source_conflict` flag for manual review.

### 3) Site Effects: Four-Level Vs30 Fallback

| Priority | Source | vs30_source |
|---|---|---|
| 1 | Borehole-constrained 2024 edition 30″ grid (mainland China NewSCK) | `local_borehole` |
| 2 | USGS global 30″ hybrid Vs30 model | `global_model` |
| 3 | Geomorphology proxy (basin/plain/plateau typical values) | `geomorphology_proxy` |
| 4 | Default bedrock 500 m/s | `default_fallback` |

PGA and PGV use **independent site amplification** (velocity-type ground motion is more sensitive to soft soil); every query returns `(vs30, vs30_source)` for audit logging and σ calibration.

### 4) National-Standard Mapping: GB/T 17742—2020

```
I_A = 3.17·lg(PGA[m/s²]) + 6.59
I_V = 3.00·lg(PGV[m/s])  + 9.77
```

The two estimates are averaged when they differ by ≤1 degree, and the final result is clamped to [1.0, 12.0]; the physical floor of 1.0 means "no feel", while strategy-level trigger thresholds are configured independently.

### 5) Uncertainty: Multi-Source σ Synthesis & Exceedance Probability

- A **first-order error propagation** combines `σ = f(σ_att, σ_M, σ_R, σ_site, σ_source)`, with σ_M varying by report number (0.35 on the first report → 0.10 on the final) and σ_R built on a 15 km base plus deep/far/early-report surcharges.
- Outputs include the intensity interval `[I−σ, I+σ]` and exceedance probabilities `P(I≥3/4/5/6/7)` for triggering logic and visualization.
- **Magnitude jitter control**: upward revisions are accepted at 0.2, downward ones require 0.3 confirmation, preventing repeated intensity flips from tiny automatic updates.

### 6) Residual Closure & Calibration

- A **measured station PGA/PGV library** is maintained: 10 events / 1,494 stations / 1,559 records, including Tohoku 2011 K-NET/KiK-net (1,204 stations), Turkey 2023 ×2 (337 stations), Nepal 2015 NEIC, and Chinese strong-motion records from the literature (Lushan 51BXD 1005 cm/s², Maduo Dawu, Wenchuan Wolong + Qingping, Luding T2471, Changning).
- Residual decomposition drives a **region × distance segment semi-correction** (JP/TR mid-to-far field up by half; near field and deep events untouched), plus an **event-level δ_event shadow calibration** hook (early stations only; stations with R<100 km are excluded to avoid near-field geometric artifacts).
- Results: event-averaged log-PGA bias **+0.03** (n=1545); PGV systematic under-prediction **+0.21** after correction (n=1537); China has 6 PGA samples (only 2 with PGV), so the CN correction stays 0 for now.
- Regression suite: **40/40 PASS**; great-earthquake checks: GEM weighted strikes **4/4 PASS** (Turkey 2023×2, Nepal 2015, Tohoku 2011), with city-level checks at **FAIL=1 (only the known conservative over-estimate at Pokhara) / WARN=0**.

> **Academic mode (optional)**: the default "product mode" applies two artificial controls — far-field no-feel truncation to 0, and a 60% worst-case-candidate boost (better to over-warn). Setting `EEW_ACADEMIC_INTENSITY=1` (or choosing "academic mode" in the Algorithm Lab) keeps the physical extrapolated values, removes the worst-case boost, and returns 1.0 (no-feel) as the lower bound per the national standard, so the computed intensity stays closer to the academic definition. Both `intensity` (product) and `intensity_academic` are always returned side by side.

### 7) Performance

| Scenario | Measured | Engineering target |
|---|---:|---:|
| Single point, hot call (incl. GEM candidates/mixing/σ) | 0.47 ms | <3 ms |
| M8 grid (~13,000 points, warm) | 14.6 ms | <50 ms |

Grids are computed with NumPy vectorization and magnitude-dependent pruning: **circular pruning for M<7, strike-expanded bounding-box pruning for M≥7** (so a Wenchuan-style NE-trending 300 km extreme zone is never clipped by a circle).

## System Features

- **Triple data-source redundancy** — primary wolfx.jp + backup P2P (JMA) / USGS polling with automatic failover
- **Multi-strategy alerts** — per-device strategies (intensity range, distance cap, alert sound, repeated calling)
- **Phone push detail page** — countdown plus algorithm fields (envelope κ, P(≥4/5/6), intensity control, fault candidates)
- **Algorithm showcase console** — single-page app: Dashboard / Lab / Validation / Paper / Map / Logs / Push
- **Smart health monitoring** — checks every 5 minutes; alerts only after 90 minutes of continuous anomaly
- **Auto deployment** — GitHub Actions deploys on every push

## Web Console

| Page | Description |
|---|---|
| 🏠 Dashboard | Data-source & resource status, strategy management, recent events, engine params |
| 🧪 Algorithm Lab | Single-point full-chain calc, intensity-grid heatmap (auto pruning), GEM fault candidates |
| 📊 Validation | Residual library by region/event, online report preview |
| 📄 Paper | Algorithm paper rendered online (formulas + TOC + download) |
| 🗺️ Map | Monitoring points and recent earthquakes |
| 📋 Logs | Earthquake events (expandable strategy details) and WS connection logs |
| 📲 Push | Manual server-status push |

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
2. Add monitoring strategies on the Dashboard
3. Fill in the Bark PUSH URL (from the Bark app)
4. Set coordinates, intensity trigger range, and the detail-page URL

## Project Structure

```
earthquake-eew/
├── monitor.py              # FastAPI web console + alert engine entry
├── intensity_engine.py     # Intensity estimation engine (algorithm core)
├── station_obs.py          # Measured station PGA/PGV library
├── ws_server.py            # WebSocket data collector (wolfx/P2P/USGS)
├── status_reporter.py      # Health monitor
├── usgs_mechanism.py       # USGS focal-mechanism poller
├── web/                    # SPA frontend (Dashboard/Lab/Validation/Paper/Map/Logs)
├── tools/                  # Data builders & residual-analysis scripts
├── tests/                  # Regression + great-earthquake validation
├── data/                   # Vs30 grids / station observation DB
├── reports/                # Residual analysis reports
├── PAPER-地震预警烈度估算方法.md  # Algorithm paper (Chinese)
├── deploy/                 # systemd units & startup script
└── .github/workflows/
    └── deploy.yml          # Auto deployment
```

## Data Sources

| Source | Type | Description |
|---|---|---|
| [wolfx.jp](https://api.wolfx.jp) | WebSocket | Primary, China EEW real-time data |
| [P2P Earthquake](https://api.p2pquake.net) | WebSocket | Backup, JMA Japan data |
| [USGS](https://earthquake.usgs.gov) | Polling | Backup, global significant earthquakes + mechanisms |

## Documents

- [Algorithm paper (Chinese)](PAPER-地震预警烈度估算方法.md): full formulas and validation for attenuation/source geometry/site/σ
- [Deployment guide](DEPLOY.md) / [部署文档（中文）](DEPLOY_CN.md)
- [Work log (Chinese)](docs/history/WORKLOG-2026-08-01.md): algorithm iterations and verification records

## License

MIT License
