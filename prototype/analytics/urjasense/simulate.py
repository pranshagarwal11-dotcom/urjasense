"""
Minute-level plant simulator for UrjaSense.

Generates one month (30 days, 1-minute resolution) of readings for every monitored
machine: power (kW), current (A), on/off state, furnace temperature and cycle time,
grinder vibration and the wire size loaded on Coiler 3.

Two scenarios come from config.SCENARIOS:
  * baseline - the plant before the fixes (furnace over-run, oversize wire on the
               15 mm coiler, worn grinder bearings, low power factor)
  * after    - the plant after the fixes, with UrjaSense watching it

Faults can be injected into any scenario (see FAULTS_AFTER_MONTH). Each fault has a
ground-truth window, so the detectors can be scored. A fault can be cut short by a
response time (the operator acting on an alert), which is how the "with UrjaSense"
month is produced.

The data is SIMULATED. It is shaped by the author's floor experience, not measured.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import config as C

MIN_PER_DAY = 24 * 60
SQRT3 = math.sqrt(3)


@dataclass
class Fault:
    fid: str
    kind: str            # furnace_overrun | bearing_wear | wrong_wire | pf_drift | idle_running
    machine: str
    start: int           # absolute minute from month start
    end: int             # absolute minute (ground-truth end if nobody acts)
    params: dict = field(default_factory=dict)
    description: str = ""


def _m(day: int, hh: int, mm: int = 0) -> int:
    """Absolute minute for (day index from 0, hh:mm)."""
    return day * MIN_PER_DAY + hh * 60 + mm


def faults_after_month() -> list[Fault]:
    """The test faults injected into the 'after' month (day numbers are 1-based in text)."""
    f: list[Fault] = []
    # F1 - operator overrides the furnace cycle (sets 18 min instead of 10)
    for i, d in enumerate([3, 8, 15, 22, 24, 29]):
        f.append(Fault(f"F1.{i+1}", "furnace_overrun", "furnace1", 0, 0,
                       {"day": d - 1, "batch": 6 + i % 5, "cycle_min": 18},
                       f"Day {d}: operator sets an 18 min furnace cycle (need is 10 min)"))
    # F2 - Grinder 2 bearing wear, would seize on day 28 if ignored
    f.append(Fault("F2", "bearing_wear", "grinder2", _m(13, 9), _m(27, 15),
                   {}, "Day 14-28: Grinder 2 bearing wears out; seizes on day 28 if ignored"))
    # F3 - 24 mm wire loaded on the 15 mm coiler again
    f.append(Fault("F3.1", "wrong_wire", "coiler3", _m(9, 11), _m(9, 13), {"wire_mm": 24},
                   "Day 10, 11:00-13:00: 24 mm wire loaded on Coiler 3 (rated 15 mm)"))
    f.append(Fault("F3.2", "wrong_wire", "coiler3", _m(22, 15), _m(22, 17), {"wire_mm": 24},
                   "Day 23, 15:00-17:00: 24 mm wire loaded on Coiler 3 again"))
    # F4 - capacitor bank ageing, power factor drifts down from day 18
    f.append(Fault("F4", "pf_drift", "plant", _m(17, 0), _m(30, 0), {"pf_drop": 0.10},
                   "Day 18-30: capacitor bank ages, motor power factor drifts 0.955 -> 0.855"))
    # F5 - machines left running with no work
    f.append(Fault("F5.1", "idle_running", "compressor", _m(8, 19), _m(8, 23, 30), {"kw": 1.6},
                   "Day 9, 19:00-23:30: compressor left running after the shift"))
    f.append(Fault("F5.2", "idle_running", "grinder2", _m(24, 17), _m(24, 18, 30), {"kw": 0.35},
                   "Day 25, 17:00-18:30: Grinder 2 left spinning with no job"))
    return f


def _work_minutes() -> np.ndarray:
    mins = np.arange(C.SHIFT_START_H * 60, C.SHIFT_END_H * 60)
    return mins[(mins < C.LUNCH[0]) | (mins >= C.LUNCH[1])]


def _place_blocks(rng, durations_min: list[int]) -> list[np.ndarray]:
    """Place job blocks (in minutes) inside the shift, in random order with random gaps."""
    wm = _work_minutes()
    durations_min = [int(round(d)) for d in durations_min if d > 0]
    free = len(wm) - sum(durations_min)
    if free < 0:
        raise ValueError("jobs do not fit in the shift")
    gaps = rng.dirichlet(np.ones(len(durations_min) + 1)) * free
    out, pos = [], 0.0
    for g, d in zip(gaps, durations_min):
        pos += g
        s = int(pos)
        out.append(wm[s:s + d])
        pos += d
    return out


def simulate(scenario: str, faults: list[Fault] | None = None,
             response_end: dict[str, int] | None = None, days: int = 30,
             start_date: str = "2026-09-01", seed: int = 7) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (minute_df, daily_output_df).

    response_end maps fault id -> absolute minute at which the fault is stopped
    (because someone acted on an alert). Without it, faults run to their natural end.
    """
    P = C.SCENARIOS[scenario]
    faults = faults or []
    response_end = response_end or {}
    rng = np.random.default_rng(seed)
    n = days * MIN_PER_DAY
    idx = pd.date_range(start_date, periods=n, freq="min")

    kw = {m: np.zeros(n) for m in C.MACHINES}
    wire = np.zeros(n)                       # wire size on coiler 3 (0 when idle)
    f_cycle = np.zeros(n)                    # minutes into current furnace cycle (0 = off)
    vib = np.zeros(n)
    motor_pf = np.full(n, P["motor_pf"])

    def fault_end(f: Fault) -> int:
        return min(f.end, response_end.get(f.fid, f.end))

    overrides = {(f.params["day"], f.params["batch"]): f for f in faults if f.kind == "furnace_overrun"}
    wm = _work_minutes()

    for d in range(days):
        weekday = idx[d * MIN_PER_DAY].weekday()
        if weekday == C.WEEKLY_OFF:
            continue
        base = d * MIN_PER_DAY
        noise = lambda k: 1 + rng.normal(0, 0.03, k)

        # ---- Furnace: batches spread over the shift
        spacing = len(wm) / C.FURNACE_BATCHES_PER_DAY
        for b in range(C.FURNACE_BATCHES_PER_DAY):
            s = wm[int(b * spacing)]
            cyc = P["furnace_cycle_min"]
            if (d, b) in overrides:
                f = overrides[(d, b)]
                f.start, f.end = base + s, base + s + f.params["cycle_min"]
                cyc = f.params["cycle_min"]
                if f.fid in response_end:            # the edge guard cut it off
                    cyc = response_end[f.fid] - f.start
            seg = slice(base + s, base + s + cyc)
            k = seg.stop - seg.start
            kw["furnace1"][seg] = C.MACHINES["furnace1"]["rated_kw"] * noise(k)
            f_cycle[seg] = np.arange(1, k + 1)

        # ---- Coiler 3 (15 mm rated): 15 mm work, plus 24 mm work in the baseline
        blocks = _place_blocks(rng, [P["coiler3_15mm_hours"] * 60, P["coiler3_24mm_hours"] * 60])
        for blk, (kwv, w) in zip(blocks, [(P["coiler3_15mm_kw"], 15), (P["coiler3_24mm_kw"], 24)]):
            kw["coiler3"][base + blk] = kwv * noise(len(blk)); wire[base + blk] = w
        # ---- Coiler 1 (25 mm rated): receives the 24 mm jobs after the fix
        if P["coiler1_hours"] > 0:
            for blk in _place_blocks(rng, [P["coiler1_hours"] * 30] * 2):
                kw["coiler1"][base + blk] = P["coiler1_kw"] * noise(len(blk))
        # ---- Auto coiler
        for blk in _place_blocks(rng, [P["auto_hours"] * 20] * 3):
            kw["autocoiler"][base + blk] = P["auto_kw"] * noise(len(blk))
        # ---- Grinder 2
        for blk in _place_blocks(rng, [P["grinder_hours"] * 15] * 4):
            kw["grinder2"][base + blk] = P["grinder_kw"] * noise(len(blk))
            vib[base + blk] = P["grinder_vib"] + rng.normal(0, 0.3, len(blk))
        # ---- Compressor: load / unload cycles
        on, off = 3, max(1, int(round(3 * (1 - P["comp_duty"]) / P["comp_duty"])))
        phase = rng.integers(0, on + off)
        for i, mnt in enumerate(wm):
            if (i + phase) % (on + off) < on:
                kw["compressor"][base + mnt] = P["comp_load_kw"] * (1 + rng.normal(0, 0.03))

    # ---- Apply continuous faults
    t = np.arange(n)
    for f in faults:
        end = fault_end(f)
        if f.kind == "bearing_wear":
            g = np.clip((t - f.start) / (f.end - f.start), 0, 1)
            g[t >= end] = 0                                   # bearing replaced
            g[t < f.start] = 0
            run = kw["grinder2"] > 0
            kw["grinder2"] = np.where(run, kw["grinder2"] * (1 + 0.6 * g ** 1.5), 0)
            vib[:] = np.where(run, vib + 9.0 * g ** 2, 0)
        elif f.kind == "wrong_wire":
            seg = slice(f.start, end)
            k = end - f.start
            kw["coiler3"][seg] = C.SCENARIOS["baseline"]["coiler3_24mm_kw"] * (1 + rng.normal(0, 0.03, k))
            wire[seg] = f.params["wire_mm"]
        elif f.kind == "pf_drift":
            frac = np.clip((t - f.start) / (f.end - f.start), 0, 1)
            drift = f.params["pf_drop"] * frac
            drift[t >= end] = 0                               # capacitors replaced
            motor_pf = motor_pf - drift
        elif f.kind == "idle_running":
            seg = slice(f.start, end)
            k = end - f.start
            kw[f.machine][seg] = f.params["kw"] * (1 + rng.normal(0, 0.03, k))
            if f.machine == "grinder2":
                vib[seg] = 1.2 + rng.normal(0, 0.1, k)

    # ---- Build the frame
    df = pd.DataFrame(index=idx)
    kva_total = np.zeros(n)
    for m, spec in C.MACHINES.items():
        pf = np.ones(n) if spec["type"] == "furnace" else motor_pf
        df[f"{m}_kw"] = kw[m].round(3)
        df[f"{m}_a"] = (kw[m] * 1000 / (SQRT3 * C.LINE_VOLTAGE * pf)).round(2)
        df[f"{m}_on"] = kw[m] > 0.05
        kva_total += kw[m] / pf
    df["plant_kw"] = df[[f"{m}_kw" for m in C.MACHINES]].sum(axis=1).round(3)
    with np.errstate(invalid="ignore", divide="ignore"):
        df["plant_pf"] = np.where(kva_total > 0, df["plant_kw"] / kva_total, np.nan).round(3)
    df["motor_pf"] = motor_pf.round(3)
    df["furnace1_cycle_min"] = f_cycle
    # simple first-order furnace temperature model
    temp = np.empty(n); T = 30.0
    for i in range(n):
        tgt, tau = (900.0, 6.0) if f_cycle[i] > 0 else (30.0, 45.0)
        T += (tgt - T) / tau
        temp[i] = T
    df["furnace1_temp_c"] = temp.round(1)
    df["grinder2_vib_mm_s"] = np.clip(vib, 0, None).round(2)
    df["coiler3_wire_mm"] = wire

    # ---- Daily production (tonnes), same output in both scenarios
    days_idx = pd.date_range(start_date, periods=days, freq="D")
    working = np.array([dd.weekday() != C.WEEKLY_OFF for dd in days_idx])
    rng_out = np.random.default_rng(seed + 100)            # identical across scenarios
    tonnes = np.where(working, rng_out.normal(1, 0.06, days), 0)
    tonnes = tonnes / tonnes.sum() * C.MONTHLY_OUTPUT_T
    out = pd.DataFrame({"date": days_idx, "working": working, "tonnes": tonnes.round(3)})
    return df, out
