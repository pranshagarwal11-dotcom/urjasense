# UrjaSense ⚡

**Low-cost energy intelligence for Indian spring and metal-parts SMEs: cut power per tonne without cutting output.**

Built by Pransh Agarwal (MBA Business Analytics, IIM Sambalpur; ex-Operations, Vinay Enterprises) for the Schneider Electric challenge, Phase 2 prototype.

| | |
|---|---|
| 🎥 Demo video | `demo_video/UrjaSense_Prototype_Demo.mp4` (3 min 32 s) |
| 🖥️ Live dashboard | open `index.html`, or the GitHub Pages link |
| 🧭 Architecture | `docs/UrjaSense_Architecture.pdf` |
| 📊 Deck (15 slides) | `deck/UrjaSense_Phase2_Deck_Pransh_Agarwal_IIM_Sambalpur.pdf` |
| 📝 Form answers | `FORM_ANSWERS.md` |

## Results (simulated month, same 10 t output)

| Metric | Baseline | With UrjaSense |
|---|---|---|
| Electricity | 1,500 kWh | **801 kWh (−46.6%)** |
| kWh per tonne | 150 | **80** |
| Power factor | 0.83 | **0.97** |
| CO₂ (Scope 2) | 1.07 t/month | **0.57 t/month** (5.96 t/yr avoided) |
| Saving | | **₹5,596/month, payback 5.8 months** |

**Fault-injection test:** 12/12 injected leaks detected, 0 false alerts in a clean month. Wrong wire and idle running are caught in ≤ 10 min, and bearing failure is flagged 7–10 days early.

> **Real vs simulated.** The four leaks and the ~1,500 → ~800 kWh/month baseline come from the author's plant records (Jun 2024 – Mar 2026). The 1-minute machine readings and the test faults are **simulated** from real machine parameters. The detection code, ML model and reports run unchanged on sensor data, which comes next in the pilot.

## What's inside

```
urjasense/
├── index.html                    → opens the dashboard (for GitHub Pages)
├── prototype/
│   ├── analytics/                Python engine
│   │   ├── run_pipeline.py       one command: simulate → detect → predict → report
│   │   ├── urjasense/
│   │   │   ├── config.py         plant + machine parameters, thresholds, tariff, CO₂ factor
│   │   │   ├── simulate.py       1-minute plant simulator + fault injection
│   │   │   ├── detect.py         6 detection rules (furnace guard, overload, idle, drift, vibration, PF)
│   │   │   ├── predict.py        ML bearing-failure model (gradient boosting)
│   │   │   ├── alerts.py         WhatsApp alerts via Twilio (dry-run by default)
│   │   │   └── ai4i.py           benchmark on UCI AI4I 2020 (download CSV first)
│   │   └── results/              metrics.json, test log, charts, Excel report, carbon PDF
│   ├── dashboard/                static web app (index.html, app.js, style.css, data.js)
│   └── edge/
│       ├── urjasense_edge/urjasense_edge.ino   ESP32 + PZEM-004T + furnace cut-off firmware
│       └── mqtt_ingest.py        cloud ingest for the pilot
├── docs/                         architecture diagram (PDF, PNG, HTML)
├── deck/                         15-slide Phase 2 deck
├── demo_video/                   demo video + narration script
├── screenshots/                  dashboard screenshots
└── media/                        real plant-floor clips and photos
```

## Run it

**Dashboard (no install):** double-click `index.html`, or `prototype/dashboard/index.html`. Use the *Test a leak* buttons to inject faults live.

**Analytics engine:**
```bash
cd prototype/analytics
pip install -r ../../requirements.txt
python run_pipeline.py          # ~20 s; rewrites results/ and dashboard/data.js
python -m urjasense.alerts --test   # WhatsApp alert (dry-run unless Twilio env vars are set)
```

**AI4I benchmark:** download the CSV from the [UCI repository](https://archive.ics.uci.edu/dataset/601/ai4i+2020+predictive+maintenance+dataset), save it as `prototype/analytics/data/ai4i2020.csv`, then run `python -m urjasense.ai4i`.

**Edge firmware:** open `prototype/edge/urjasense_edge/urjasense_edge.ino` in the Arduino IDE (ESP32 board package). Install the libraries PZEM004Tv30, PubSubClient and MAX6675. Set Wi-Fi and the MQTT broker. The furnace relay must only break the contactor **coil** circuit, and a licensed electrician must install it.

## How detection works

| Leak (deck slide 3) | Rule | Action |
|---|---|---|
| Furnace over-running | cycle > set (10) + 1 min | edge cuts the heater off + alert |
| Machine beyond capacity | current > 110% of nameplate for 5 min | "check wire size" alert |
| Worn bearings / clutch plates | power > week-1 normal +10% · vibration > 4.5 mm/s · ML risk > 50% | maintenance alert, 7–10 days early |
| Capacitors past their life | motor power factor < 0.92 | replace-capacitor alert |
| Idle running | on outside shift, or spinning with no load for 10 min | switch-off alert |

## Roadmap
Pilot at one plant (months 0–6) → 10 plants through industry associations plus a solar / Time-of-Day module (months 6–12) → forging, foundry, ceramics and textile clusters with SIDBI financing (year 2).
