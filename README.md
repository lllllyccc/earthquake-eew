# Earthquake Early Warning (EEW) System

An earthquake early warning research and engineering prototype for multi-source real-time data ingestion, physics-based instrumental intensity estimation, and configurable alert delivery. The system ingests upstream EEW messages, estimates intensity at user-defined target locations, and exposes its results through a web console and optional Bark notifications.

The intensity-estimation module uses the four-zone ground-motion attenuation relations of GB 18306—2015 as a physical prior. It combines these with GEM active-fault geometry, Vs30 site amplification, and first-order uncertainty propagation, and maps the predicted ground-motion parameters to instrumental intensity according to GB/T 17742—2020.

The derivation, parameterization, and validation of the method are documented in the [algorithm report (Chinese)](PAPER-地震预警烈度估算方法.md), which is also rendered in the web console.

## Method

### Calculation Pipeline

```
Magnitude, epicenter, depth
  -> magnitude normalization and update stabilization
  -> source geometry (point-to-line transition and GEM candidate weighting)
  -> attenuation zone selection (GB 18306-2015; boundary blending)
  -> Vs30 site amplification
  -> PGA/PGV prediction (including high-frequency absorption)
  -> deep-source correction and near-field saturation
  -> instrumental intensity mapping (GB/T 17742-2020)
  -> uncertainty propagation and exceedance probability
```

### 1. Ground-Motion Attenuation and Zoning

- The attenuation relation is selected from the epicentral coordinates: Eastern Strong-Motion Region, Moderate Seismicity Region, Xinjiang Region, or Tibet–Qinghai Region. Each region uses its own long-axis PGA and PGV coefficients, with a magnitude split at M6.5. The published applicability ranges are M4.5–8.0 (4.5–7.0 for the Moderate Seismicity Region), epicentral distance R ≤ 200 km, and rock-site conditions. The implementation extrapolates beyond these ranges; such results require explicit interpretation.
- For regions with sufficient station data (currently the Japan and Turkey subsets), a regionally fitted GMPE can replace the GB extrapolation. This adaptation is enabled by default when `data/gmpe_regional.json` is present and can be disabled with `EEW_GMPE_REGIONAL=0`. China and other regions retain the GB 18306—2015 relation.
- An optional high-frequency absorption term, `-D·Rhyp`, is available to modify the logarithmic attenuation in the far field. Its default coefficient is `D = 0`.
- Within 40 km of a zone boundary, adjacent coefficients are blended by distance to reduce discontinuities when a target location crosses a boundary.
- The default operational configuration applies a smoothstep perception fade that maps synthetic intensity to zero over the interval [0.5, 1.5] and leaves values above 1.5 unchanged. Beyond the far-field distance threshold, when both predicted ground-motion values fall below their floors (PGA < 0.5 cm/s² and PGV < 0.2 cm/s), the result is marked with the diagnostic flag `truncated`; this flag does not by itself set the returned intensity to zero. These thresholds are configurable.
- Deep-source corrections vary continuously over 30–120 km, with 60–100 km as the primary correction interval.
- For M ≥ 7.5, PGA is capped at 1.2 g (1176 cm/s²). A tanh-based continuous-saturation option is also available.

### 2. Source Geometry and Fault Constraints

- The source model uses a pure point source for M ≤ 6.0 and a full line source for M ≥ 7.5. Between these magnitudes, a smoothstep weight blends the two geometries; the weight has zero derivative at both ends, so small magnitude updates do not produce abrupt intensity changes.
- Candidate faults from the GEM Global Active Faults Database (2,603 polylines) are weighted by distance likelihood, slip rate, and a subduction-thrust prior. Ground motion is computed for each candidate and combined in log space as `lgY_mix = Σ pᵢ·lgYᵢ`.
- By default, rupture length is computed from magnitude using the Cheng et al. (2020) continental RLD relations, classified by fault type (strike-slip, reverse, normal, or generic). The Wells–Coppersmith (1994) RLD relations can be selected with `EEW_RUPTURE_RELATION=wc94`. Computed lengths are capped at 400 km.
- The envelope factor κ(M) increases smoothly from 2.0 to 2.5 as M increases from 6.5 to 8.5, accounting for unilateral and bilateral rupture cases.
- Where no GEM fault is selected, an azimuth-uncertainty ellipse and a radial envelope provide a fallback geometry.
- Delayed USGS focal-mechanism updates are matched with tolerances of 50 km, 10 min, and 0.5 magnitude units. A matched mechanism is merged into the candidate set as a high-weight candidate, and a `source_conflict` flag is emitted when the mechanism strike and the GEM estimate disagree.

### 3. Site Amplification

| Priority | Data source | `vs30_source` |
|---|---|---|
| 1 | Borehole-constrained 30″ grid for mainland China (2024 NewSCK edition) | `local_borehole` |
| 2 | USGS global 30″ hybrid Vs30 model | `global_model` |
| 3 | Geomorphological proxy (representative values for basin, plain, and plateau) | `geomorphology_proxy` |
| 4 | Default bedrock value of 500 m/s | `default_fallback` |

PGA and PGV use separate site amplification factors because velocity-type ground motion is more sensitive to soft-soil conditions; PGV amplification is enabled by default. Each query returns the selected `(vs30, vs30_source)` pair for logging and uncertainty calibration. A nonlinear site-response module, calibrated against J-SHIS data, is also available. Its default `shadow` mode reports the nonlinear factors in the output without modifying the operational intensity; `apply` and `off` modes can be selected with `EEW_SITE_NL_MODE`.

### 4. Instrumental Intensity Mapping

The ground-motion estimates are converted to instrumental intensity by

```
I_A = 3.17·lg(PGA[m/s²]) + 6.59
I_V = 3.00·lg(PGV[m/s])  + 9.77
```

The implementation uses the arithmetic mean of the two estimates. Because this weighting does not vary with distance, the mapped intensity remains monotonic in distance; the difference `I_A − I_V` is reported separately through the `intensity_control` diagnostic. The mapped value is limited to the interval [0, 12]. The default operational lower bound is 0.0; academic mode enforces a lower bound of 1.0, which denotes not felt. Strategy-level alert thresholds are configured independently of this lower bound.

### 5. Uncertainty and Magnitude Updates

- A first-order error-propagation scheme combines the attenuation, magnitude, distance, site, and source terms: `σ = f(σ_att, σ_M, σ_R, σ_site, σ_source)`.
- The magnitude uncertainty `σ_M` varies with report sequence, from 0.35 on the first report to 0.10 on the final report. The distance uncertainty `σ_R` uses a 15 km base value with additional terms for deep events, far-field paths, and early reports.
- The engine returns the interval `[I − σ, I + σ]` and exceedance probabilities `P(I ≥ 3/4/5/6/7)` for alert logic and visualization.
- Magnitude-update stabilization accepts upward revisions of 0.2 or more. Downward revisions require a 0.3 confirmation. This reduces repeated intensity changes caused by small automatic updates.

### 6. Residual Calibration

- The baseline measured-station library (`data/station_obs.json`) contains 10 events, 1,494 stations, and 1,559 records. Sources include K-NET/KiK-net for the 2011 Tohoku event (1,204 stations), stations from the two 2023 Turkey events (337 stations), NEIC stations for the 2015 Nepal event, and Chinese strong-motion records from the literature, including Lushan 51BXD (1005 cm/s²), Maduo Dawu, Wenchuan Wolong and Qingping, Luding T2471, and Changning.
- An expanded Chinese strong-motion library (`data/station_obs_cn.json`) contains 502 events, 11,010 stations, and 35,821 records. It is used by the China calibration and data-building scripts.
- Regional GMPE coefficients for Japan and Turkey are stored in `data/gmpe_regional.json` and were fitted from the station library. The PGV residual model (`data/pgv_residual_model.json`) applies a half-scale regional and distance correction for Japan and Turkey at R ≥ 100 km; the correction is zero for China, Nepal, and other regions. The rationale and A/B comparison are documented in the reports under `reports/`.
- In the regional GMPE A/B evaluation of 2026-08-27 (`reports/regional-gmpe-ab.md`), enabling the regional layer reduced the Japan PGA log-bias from −0.172 to −0.082 and the Turkey PGV log-bias from +0.366 to −0.050. The China subset was unchanged and contained six PGA samples.
- The GEM weighted-strike check passes for all four reference great earthquakes: the two 2023 Turkey events, the 2015 Nepal event, and the 2011 Tohoku event. In the city-level comparison, the single failing case is Pokhara, which is a known conservative overestimate.

### 7. Operational and Academic Modes

The operational mode is the default. It applies two conservative transformations: (i) synthetic intensity passes through the smoothstep perception fade over [0.5, 1.5], and (ii) multi-candidate ground motion mixes the log-space expectation with weight 0.4 and the log-space worst candidate with weight 0.6 (`SOURCE_MIX_CONSERVATIVE=0.4`). Setting `EEW_ACADEMIC_INTENSITY=1`, or selecting academic mode in the Algorithm Lab, removes both transformations, uses the pure expectation of the candidate distribution, and applies the GB/T 17742—2020 lower bound of 1.0. Both `intensity` and `intensity_academic` are returned so that the two definitions can be compared directly.

### 8. Performance

| Scenario | Reference time | Engineering target |
|---|---:|---:|
| Single-point warm call, including GEM candidate search, mixing, and uncertainty | 0.47 ms | < 3 ms |
| M8 grid with about 13,000 points, warm | 14.6 ms | < 50 ms |

Grid calculations use NumPy vectorization and magnitude-dependent spatial pruning: circular bounds for M < 7 and strike-aligned expanded rectangular bounds for M ≥ 7. These figures are reference measurements on a development machine and depend on hardware and input configuration.

## System Components

- **Data acquisition (`ws_server.py`):** receives real-time messages from wolfx.jp as the primary source and from P2P (Japan) and USGS polling as backups, with automatic failover.
- **Alert processing and web service (`monitor.py`):** FastAPI application providing account and strategy management, intensity calculation, Bark notifications, and the single-page web console.
- **Data and access management (`db.py`, `auth.py`, `account_api.py`):** SQLite persistence, invitation-code registration, per-user strategy isolation, and administrative functions.
- **Health monitoring (`status_reporter.py`):** checks service status every 5 minutes and issues a notification after an anomaly persists for 90 minutes.
- **Source fusion and mechanism retrieval (`source_fusion.py`, `usgs_mechanism.py`):** cross-source event association, magnitude fusion, and delayed focal-mechanism updates.

## Web Console

| Page | Description |
|---|---|
| Dashboard | Data-source and resource status, monitoring strategies, recent events, engine parameters |
| Algorithm Lab | Single-point full-chain calculation, intensity-grid heat map, GEM fault candidates |
| Validation | Regional and event-level residual tables, online report previews |
| Report | Algorithm report rendered with formulas, table of contents, and download |
| Map | Monitoring locations and recent earthquake events |
| Logs | Earthquake events with expandable strategy details, and WebSocket connection logs |
| Push | Manual server-status notification |

## Getting Started

### Requirements

- Python 3.10 or later
- Linux (Ubuntu or Debian recommended for service deployment)
- Bark application for mobile notifications

### Installation

```bash
git clone https://github.com/lllllyccc/earthquake-eew.git
cd earthquake-eew

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Initial Configuration

Set the initial administrator credentials before the first startup:

```bash
export EEW_ADMIN_EMAIL=admin@example.com
export EEW_ADMIN_PASSWORD='replace-with-a-strong-password'
python -m uvicorn monitor:app --host 0.0.0.0 --port 8090
```

If these variables are not provided on first startup, the service creates a temporary administrator and writes the generated password to the log. Change that password immediately.

For a complete ingestion and alert pipeline, run the collector and health monitor in separate processes as well:

```bash
python ws_server.py
python status_reporter.py --daemon
```

In production, place the web service behind an HTTPS reverse proxy and set `EEW_SECURE_COOKIE=1`. The systemd units in `deploy/` provide a reference service configuration; see [DEPLOY.md](DEPLOY.md) and [DEPLOY_CN.md](DEPLOY_CN.md).

After signing in to the web console, create a monitoring strategy with the target coordinates, intensity range, Bark PUSH URL, and optional detail-page URL. Additional users can be registered with invitation codes generated from the administration interface.

### Selected Environment Variables

| Variable | Purpose |
|---|---|
| `EEW_ADMIN_EMAIL`, `EEW_ADMIN_PASSWORD` | Initial administrator credentials created on first startup |
| `EEW_DB_PATH` | SQLite database path; defaults to `data/app.db` |
| `EEW_PORT` | Web and service port; defaults to `8090` |
| `EEW_PANEL_URL` | Default public panel URL used in notification detail links. A strategy-specific Panel URL takes precedence; when neither is set, the detail link is omitted |
| `EEW_ACADEMIC_INTENSITY` | Set to `1` to enable academic mode by default |
| `EEW_INTERNAL_TOKEN` | Shared token for internal loopback APIs; generated in `data/internal_token` when absent |
| `EEW_SECURE_COOKIE` | Set to `1` behind an HTTPS reverse proxy; `0` is intended for local HTTP testing |

## Verification

```bash
python tests/regression.py
python tests/regression_wide.py
python tests/validate_megaquakes.py
python -m unittest discover -s tests -p "test_*.py"
```

`tests/regression.py` covers the historical-event and physical-consistency checks. `tests/regression_wide.py` extends the checks across source zones, site conditions, uncertainty settings, and fallback paths. `tests/validate_megaquakes.py` evaluates GEM fault selection and city-level intensity ranges for four reference great earthquakes. The unit tests cover account management, database behavior, HTTP authorization, and push-URL validation.

## Project Structure

```
earthquake-eew/
├── monitor.py                 # FastAPI application and alert processing
├── ws_server.py               # WebSocket/USGS data collector
├── intensity_engine.py        # Intensity-estimation engine
├── station_obs.py             # Measured station PGA/PGV library
├── source_fusion.py           # Cross-source event association and fusion
├── usgs_mechanism.py          # USGS focal-mechanism retrieval
├── status_reporter.py         # Service health monitoring
├── auth.py                    # Authentication and user accounts
├── db.py                      # SQLite persistence
├── account_api.py             # Account and strategy API
├── urlguard.py                # Push-URL validation
├── web/                       # Single-page frontend
├── tools/                     # Data construction and residual-analysis scripts
├── tests/                     # Regression, unit, and validation tests
├── data/                      # Vs30 grids and station observation data
├── reports/                   # Residual-analysis reports
├── docs/compose/              # Design and specification documents
├── deploy/                    # systemd units and startup scripts
├── .github/workflows/deploy.yml
├── PAPER-地震预警烈度估算方法.md
├── DEPLOY.md / DEPLOY_CN.md
└── README.md / README_CN.md
```

## Data Sources

| Source | Type | Description |
|---|---|---|
| [wolfx.jp](https://api.wolfx.jp) | WebSocket | Primary source for real-time EEW data in China |
| [P2P Earthquake](https://api.p2pquake.net) | WebSocket | Backup source for JMA earthquake information |
| [USGS](https://earthquake.usgs.gov) | Polling | Backup source for global significant earthquakes and focal mechanisms |

## Scope and Limitations

- The system is intended for research, validation, and prototype operation. Alert timeliness and correctness depend on upstream source availability, message quality, and network latency.
- The GB 18306—2015 attenuation relations are calibrated for specified magnitude, distance, and site-condition ranges. Predictions outside those ranges are produced by explicit extrapolation and should be interpreted accordingly.
- Calibration data have uneven regional coverage and event counts. The regional GMPE fits for Japan and Turkey are dominated by a small number of events, and the baseline comparison includes only small China and Nepal subsets. Regional corrections should be re-estimated as additional observations become available.
- Operational and academic modes use different far-field handling and worst-case-candidate treatment. Any reported intensity should state which mode produced it.
- The performance figures in this document are reference measurements on one development machine, not runtime guarantees.

## Documents

- [Algorithm report (Chinese)](PAPER-地震预警烈度估算方法.md): formulation, parameterization, and validation of the attenuation, source-geometry, site-effect, and uncertainty components
- [Deployment guide](DEPLOY.md) / [部署文档（中文）](DEPLOY_CN.md)

## License

MIT License
