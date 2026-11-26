"""
UrjaSense rule-based detectors (the DETECT module).

Every detector reads the minute stream in time order and only uses data up to the
current minute, so the alert times are what the plant would see live.

Detectors
  1. furnace_guard   - furnace cycle longer than the set cycle -> alert + auto cut-off (edge)
  2. overload        - motor current above 110% of nameplate for 5+ min (e.g. 24 mm wire on a 15 mm coiler)
  3. idle_running    - machine running outside shift hours, or spinning with no load
  4. energy_drift    - machine drawing >10% above its own normal band, learned in week 1
  5. vibration       - grinder vibration above ISO 10816 alert zone (4.5 mm/s)
  6. power_factor    - motor power factor below 0.92 over the last working day
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

from . import config as C

VIB_ALERT_MM_S = 4.5


@dataclass
class Alert:
    time: pd.Timestamp
    minute: int
    machine: str
    kind: str
    severity: str        # info | warning | critical
    message: str         # English
    message_hi: str      # Hinglish, for the WhatsApp alert
    action: str

    def to_dict(self):
        d = asdict(self)
        d["time"] = str(self.time)
        return d


def _in_shift(ts: pd.DatetimeIndex) -> np.ndarray:
    mins = ts.hour * 60 + ts.minute
    shift = (mins >= C.SHIFT_START_H * 60) & (mins < C.SHIFT_END_H * 60)
    lunch = (mins >= C.LUNCH[0]) & (mins < C.LUNCH[1])
    return shift & ~lunch & (ts.weekday != C.WEEKLY_OFF)


def learn_normal(df: pd.DataFrame, days: int = C.LEARN_DAYS) -> dict:
    """Week-1 baseline: median and spread of running kW for every motor."""
    first = df.iloc[: days * 1440]
    normal = {}
    for m, spec in C.MACHINES.items():
        run = first.loc[first[f"{m}_on"], f"{m}_kw"]
        if len(run) < 30:
            normal[m] = None
            continue
        med = float(run.median())
        mad = float((run - med).abs().median()) * 1.4826
        normal[m] = {"median_kw": round(med, 3), "sigma_kw": round(max(mad, 0.02 * med), 3)}
    return normal


def run_detectors(df: pd.DataFrame, normal: dict | None = None) -> list[Alert]:
    normal = normal or learn_normal(df)
    ts = df.index
    in_shift = _in_shift(ts)
    alerts: list[Alert] = []
    last_alert: dict[tuple, int] = {}

    def emit(i, machine, kind, sev, msg, msg_hi, action, cooldown=360):
        key = (machine, kind)
        if key in last_alert and i - last_alert[key] < cooldown:
            return False
        last_alert[key] = i
        alerts.append(Alert(ts[i], i, machine, kind, sev, msg, msg_hi, action))
        return True

    name = {m: s["name"] for m, s in C.MACHINES.items()}

    # 1. furnace guard
    cyc = df["furnace1_cycle_min"].to_numpy()
    limit = C.FURNACE_SET_CYCLE_MIN + C.FURNACE_CUTOFF_GRACE_MIN
    for i in np.where(cyc == limit)[0]:
        emit(int(i), "furnace1", "furnace_overrun", "warning",
             f"Furnace 1 has run {limit} min. Set cycle is {C.FURNACE_SET_CYCLE_MIN} min. Auto cut-off applied.",
             f"Furnace 1 {limit} min se chal rahi hai, set cycle {C.FURNACE_SET_CYCLE_MIN} min hai. Auto cut-off kar diya.",
             "Edge gateway cut the heater off. Check the job card cycle time.", cooldown=1)

    # 2. overload (sustained current above nameplate)
    for m, spec in C.MACHINES.items():
        if spec["type"] != "motor":
            continue
        over = (df[f"{m}_a"].to_numpy() > spec["rated_a"] * C.OVERLOAD_FACTOR)
        run = 0
        for i, o in enumerate(over):
            run = run + 1 if o else 0
            if run == C.OVERLOAD_MIN_MINUTES:
                amps = df[f"{m}_a"].iat[i]
                wire_hint = ""
                if "rated_wire_mm" in spec:
                    wire_hint = f" Check wire size: machine is rated for {spec['rated_wire_mm']} mm."
                emit(i, m, "overload", "critical",
                     f"{name[m]} overload: {amps:.1f} A vs {spec['rated_a']} A rated for {run} min.{wire_hint}",
                     f"{name[m]} overload pe hai ({amps:.1f} A). " +
                     (f"Wire size check karo, machine sirf {spec['rated_wire_mm']} mm tak ki hai." if wire_hint else "Load kam karo."),
                     "Stop and move the job to a machine rated for this wire size.", cooldown=120)

    # 3a. idle running outside the shift
    for m in C.MACHINES:
        on = df[f"{m}_on"].to_numpy() & ~in_shift
        run = 0
        for i, o in enumerate(on):
            run = run + 1 if o else 0
            if run == C.IDLE_MIN_MINUTES:
                emit(i, m, "idle_running", "warning",
                     f"{name[m]} is running outside shift hours ({run} min). Nobody is working.",
                     f"{name[m]} shift ke baad bhi chal raha hai. Band kar do.",
                     "Switch the machine off.", cooldown=240)
    # 3b. spinning with no load (motor on, power far below its normal working level)
    for m, spec in C.MACHINES.items():
        if spec["type"] != "motor" or m == "compressor" or not normal.get(m):
            continue
        low = df[f"{m}_on"].to_numpy() & (df[f"{m}_kw"].to_numpy() < 0.5 * normal[m]["median_kw"])
        run = 0
        for i, o in enumerate(low):
            run = run + 1 if o else 0
            if run == C.IDLE_MIN_MINUTES:
                emit(i, m, "idle_running", "warning",
                     f"{name[m]} is spinning with no job for {run} min.",
                     f"{name[m]} bina kaam ke ghoom raha hai. Band kar do.",
                     "Switch off when there is no job.", cooldown=240)

    # 4. energy drift above the machine's own week-1 band (hourly check)
    for m, spec in C.MACHINES.items():
        if spec["type"] != "motor" or not normal.get(m):
            continue
        kw = df[f"{m}_kw"].to_numpy(); on = df[f"{m}_on"].to_numpy()
        med, sig = normal[m]["median_kw"], normal[m]["sigma_kw"]
        thresh = max(med + 3 * sig, med * 1.10)
        buf: list[float] = []
        for i in range(C.LEARN_DAYS * 1440, len(df)):
            if on[i]:
                buf.append(kw[i]); buf = buf[-60:]
            if i % 60 == 0 and len(buf) == 60 and in_shift[i]:
                avg = float(np.mean(buf))
                # skip hours already explained by an overload alert (handled above)
                explained = any(a.machine == m and a.kind == "overload" and 0 <= i - a.minute <= 1440
                                for a in alerts)
                if avg > thresh and not explained:
                    pct = (avg / med - 1) * 100
                    emit(i, m, "energy_drift", "warning",
                         f"{name[m]} is drawing {pct:.0f}% more power than its normal ({avg:.2f} vs {med:.2f} kW). Likely friction: bearings or clutch plates.",
                         f"{name[m]} normal se {pct:.0f}% zyada bijli le raha hai. Bearing / clutch plate check karo.",
                         "Inspect bearings and clutch plates; plan replacement.", cooldown=1440)

    # 5. vibration (grinder)
    vib = df["grinder2_vib_mm_s"].to_numpy()
    on = df["grinder2_on"].to_numpy()
    buf = []
    for i in range(len(df)):
        if on[i]:
            buf.append(vib[i]); buf = buf[-30:]
            if len(buf) == 30 and np.mean(buf) > VIB_ALERT_MM_S:
                emit(i, "grinder2", "vibration", "warning",
                     f"Grinder 2 vibration {np.mean(buf):.1f} mm/s (alert above {VIB_ALERT_MM_S}). Bearing wear rising.",
                     f"Grinder 2 mein vibration badh raha hai ({np.mean(buf):.1f} mm/s). Bearing ghis rahi hai.",
                     "Schedule bearing replacement.", cooldown=1440)

    # 6. power factor, checked at the end of each working day
    mpf = df["motor_pf"].to_numpy()
    motors_on = np.zeros(len(df), bool)
    for m, s in C.MACHINES.items():
        if s["type"] == "motor":
            motors_on |= df[f"{m}_on"].to_numpy()
    for d in range(len(df) // 1440):
        sl = slice(d * 1440, (d + 1) * 1440)
        mask = motors_on[sl]
        if mask.sum() < 60:
            continue
        pf = float(np.mean(mpf[sl][mask]))
        if pf < C.PF_ALERT_BELOW:
            i = d * 1440 + C.SHIFT_END_H * 60
            emit(i, "plant", "power_factor", "warning",
                 f"Power factor today {pf:.3f} (target above {C.PF_ALERT_BELOW}). Capacitor bank is losing capacity.",
                 f"Aaj ka power factor {pf:.3f} hai. Capacitor badalne ka time aa gaya.",
                 "Test capacitor bank and replace weak units.", cooldown=1440 * 3)

    alerts.sort(key=lambda a: a.minute)
    return alerts
