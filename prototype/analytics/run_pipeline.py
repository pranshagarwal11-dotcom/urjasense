"""
UrjaSense prototype pipeline. One command runs the whole test:

    python run_pipeline.py

1. Simulates the BASELINE month (plant before the fixes) and runs the detectors on it.
2. Simulates the AFTER month with no faults  -> false-alarm test.
3. Simulates the AFTER month with 13 injected faults -> detection test (raw, nobody acts).
4. Applies the response policy (act on each alert) and re-simulates -> the month WITH UrjaSense.
5. Trains and tests the failure-prediction model.
6. Writes results/: metrics.json, CSVs, charts, Excel monthly report, PDF energy & carbon report,
   and ../dashboard/data.js for the web dashboard.

All plant data here is SIMULATED (see urjasense/simulate.py).
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from urjasense import config as C
from urjasense import predict
from urjasense.alerts import format_alert
from urjasense.detect import learn_normal, run_detectors
from urjasense.simulate import faults_after_month, simulate

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
DASH = HERE.parent / "dashboard"
RES.mkdir(exist_ok=True)

KIND_FOR_FAULT = {"furnace_overrun": ["furnace_overrun"], "wrong_wire": ["overload"],
                  "idle_running": ["idle_running"], "pf_drift": ["power_factor"],
                  "bearing_wear": ["energy_drift", "vibration", "ml_risk"]}
RESPONSE_MIN = {"wrong_wire": 15, "idle_running": 15, "bearing_wear": 2 * 1440, "pf_drift": 3 * 1440}

NAVY, CARD, GREEN, RED, AMBER, BLUE, GREY = "#0b1a2c", "#13283f", "#3ccf5a", "#f25c5c", "#f5b02e", "#4cb3ff", "#9fb3c8"


def month_kpis(df: pd.DataFrame, out: pd.DataFrame) -> dict:
    kwh = df["plant_kw"].sum() / 60
    by_m = {m: round(df[f"{m}_kw"].sum() / 60, 1) for m in C.MACHINES}
    kva = (df["plant_kw"] / df["plant_pf"]).sum() / 60
    t = out["tonnes"].sum()
    return {"kwh": round(kwh, 1), "by_machine_kwh": by_m, "tonnes": round(t, 2),
            "sec_kwh_per_t": round(kwh / t, 1), "avg_pf": round(kwh / kva, 3),
            "co2_t": round(kwh / 1000 * C.GRID_CO2_T_PER_MWH, 3),
            "cost_rs": round(kwh * C.TARIFF_RS_PER_KWH)}


def ml_alerts(model, df, normal) -> tuple[list[dict], pd.DataFrame]:
    risk = predict.daily_risk(model, df, "grinder2", normal["grinder2"]["median_kw"])
    out = []
    for d, r in risk.iterrows():
        if r["risk"] >= predict.RISK_ALERT:
            ts = pd.Timestamp(d) + pd.Timedelta(hours=C.SHIFT_END_H, minutes=5)
            out.append({"time": str(ts), "minute": int((ts - df.index[0]).total_seconds() // 60),
                        "machine": "grinder2", "kind": "ml_risk", "severity": "critical",
                        "message": f"Grinder 2 failure risk {r['risk']*100:.0f}% within {predict.HORIZON_DAYS} days (bearing).",
                        "message_hi": f"Grinder 2 ki bearing {predict.HORIZON_DAYS} din mein fail ho sakti hai ({r['risk']*100:.0f}% risk). Abhi badalwa lo.",
                        "action": "Replace bearing at the next planned stop."})
            break
    return out, risk


def match(faults, alerts: list[dict]) -> list[dict]:
    rows = []
    for f in faults:
        kinds = KIND_FOR_FAULT[f.kind]
        hits = [a for a in alerts if a["kind"] in kinds and
                (a["machine"] == f.machine or f.machine == "plant") and f.start <= a["minute"] <= f.end + 60]
        first = min(hits, key=lambda a: a["minute"]) if hits else None
        rows.append({"fault": f.fid, "kind": f.kind, "machine": f.machine, "description": f.description,
                     "start": str(pd.Timestamp("2026-09-01") + pd.Timedelta(minutes=f.start)),
                     "detected": first is not None,
                     "detected_by": first["kind"] if first else None,
                     "detect_time": first["time"] if first else None,
                     "minutes_to_detect": (first["minute"] - f.start) if first else None,
                     "lead_before_failure_days": round((f.end - first["minute"]) / 1440, 1)
                     if first and f.kind == "bearing_wear" else None,
                     "_first_minute": first["minute"] if first else None})
    return rows


def main():
    print("1/6 baseline month ...")
    df_b, out_b = simulate("baseline")
    al_b = [a.to_dict() for a in run_detectors(df_b)]

    print("2/6 clean after month (false-alarm test) ...")
    df_c, out_c = simulate("after")
    al_c = [a.to_dict() for a in run_detectors(df_c)]

    print("3/6 after month with injected faults (nobody acts) ...")
    faults = faults_after_month()
    df_raw, out_raw = simulate("after", faults)
    normal = learn_normal(df_raw)
    al_raw = [a.to_dict() for a in run_detectors(df_raw, normal)]

    print("4/6 failure model ...")
    model, ml_metrics = predict.train()
    ml_raw, risk_raw = ml_alerts(model, df_raw, normal)
    clean_risk = predict.daily_risk(model, df_c, "grinder2", normal["grinder2"]["median_kw"])
    ml_false_days = int((clean_risk["risk"] >= predict.RISK_ALERT).sum())

    detection = match(faults, al_raw + ml_raw)
    matched = {(a["minute"], a["kind"], a["machine"]) for a in al_raw + ml_raw
               for f in faults if a["kind"] in KIND_FOR_FAULT[f.kind]
               and (a["machine"] == f.machine or f.machine == "plant") and f.start <= a["minute"] <= f.end + 60}
    unmatched = [a for a in al_raw if (a["minute"], a["kind"], a["machine"]) not in matched]

    print("5/6 month with UrjaSense (act on alerts) ...")
    response_end = {}
    for f, d in zip(faults, detection):
        if not d["detected"]:
            continue
        if f.kind == "furnace_overrun":
            response_end[f.fid] = f.start + C.FURNACE_SET_CYCLE_MIN + C.FURNACE_CUTOFF_GRACE_MIN
        else:
            response_end[f.fid] = d["_first_minute"] + RESPONSE_MIN[f.kind]
    faults2 = faults_after_month()
    df_u, out_u = simulate("after", faults2, response_end)
    al_u = [a.to_dict() for a in run_detectors(df_u, normal)]
    ml_u, risk_u = ml_alerts(model, df_u, normal)

    k_b, k_c, k_raw, k_u = (month_kpis(*x) for x in [(df_b, out_b), (df_c, out_c), (df_raw, out_raw), (df_u, out_u)])
    saved_kwh = k_b["kwh"] - k_u["kwh"]
    saved_rs = saved_kwh * C.TARIFF_RS_PER_KWH
    payback = C.SETUP_COST_RS / (saved_rs - C.PLAN_RS_PER_MONTH)

    detected = sum(d["detected"] for d in detection)
    metrics = {
        "note": "All figures come from SIMULATED plant data (author's plant parameters). Not a field trial.",
        "kpis": {"baseline": k_b, "after_clean": k_c, "after_faults_no_action": k_raw, "with_urjasense": k_u},
        "savings_vs_baseline": {
            "kwh_per_month": round(saved_kwh, 1), "pct": round(saved_kwh / k_b["kwh"] * 100, 1),
            "sec_change_pct": round((k_u["sec_kwh_per_t"] / k_b["sec_kwh_per_t"] - 1) * 100, 1),
            "rs_per_month": round(saved_rs), "co2_t_per_year": round(saved_kwh * 12 / 1000 * C.GRID_CO2_T_PER_MWH, 2),
            "payback_months": round(payback, 1)},
        "detection_test": {
            "faults_injected": len(faults), "faults_detected": detected,
            "detection_rate_pct": round(detected / len(faults) * 100, 1),
            "false_alerts_clean_month": len(al_c), "ml_false_risk_days_clean_month": ml_false_days,
            "unmatched_alerts_fault_month": len(unmatched),
            "energy_fault_month_no_action_kwh": k_raw["kwh"], "energy_fault_month_with_action_kwh": k_u["kwh"],
            "energy_avoided_by_alerts_kwh": round(k_raw["kwh"] - k_u["kwh"], 1)},
        "bearing_wear": {
            "fault_start": "2026-09-14 09:00", "would_seize": "2026-09-28 15:00",
            "first_rule_alert": next(d["detect_time"] for d in detection if d["kind"] == "bearing_wear"),
            "first_ml_alert": ml_raw[0]["time"] if ml_raw else None,
            "ml_lead_days": round((faults[6].end - ml_raw[0]["minute"]) / 1440, 1) if ml_raw else None},
        "baseline_month_flags": pd.Series([a["kind"] for a in al_b]).value_counts().to_dict(),
        "baseline_first_flag_by_kind": {k: min(a["time"] for a in al_b if a["kind"] == k)
                                        for k in {a["kind"] for a in al_b}},
        "ml_model": ml_metrics,
        "normal_bands_week1": normal,
    }
    (RES / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str))
    pd.DataFrame(detection).drop(columns="_first_minute").to_csv(RES / "detection_test.csv", index=False)
    pd.DataFrame(al_u + ml_u).sort_values("minute").to_csv(RES / "alerts_with_urjasense.csv", index=False)
    pd.DataFrame(al_b).to_csv(RES / "alerts_baseline_month.csv", index=False)

    # daily table
    def daily(df, out):
        d = df[[f"{m}_kw" for m in C.MACHINES] + ["plant_kw"]].resample("D").sum() / 60
        d.columns = [c.replace("_kw", "_kwh") for c in d.columns]
        d["tonnes"] = out["tonnes"].to_numpy()
        d["sec_kwh_per_t"] = np.where(d["tonnes"] > 0, d["plant_kwh"] / d["tonnes"], np.nan)
        pf = df["plant_pf"].groupby(df.index.date).mean()
        d["avg_pf"] = pf.to_numpy()
        return d.round(3)
    d_b, d_u = daily(df_b, out_b), daily(df_u, out_u)
    d_b.to_csv(RES / "daily_baseline.csv"); d_u.to_csv(RES / "daily_with_urjasense.csv")
    df_u.iloc[: 2 * 1440].to_csv(RES / "sample_minute_data_2days.csv")

    print("6/6 charts, reports, dashboard data ...")
    charts(k_b, k_u, d_b, d_u, risk_raw, detection, faults)
    excel_report(metrics, d_b, d_u, al_u + ml_u, detection)
    pdf_report(metrics, d_u)
    dashboard_data(metrics, d_b, d_u, al_u + ml_u, risk_raw, risk_u, detection, normal)

    for a in (al_u + ml_u)[:3]:
        print(format_alert(a), "\n")
    print(json.dumps({k: metrics[k] for k in ["savings_vs_baseline", "detection_test", "ml_model"]}, indent=2))


# ------------------------------------------------------------------ charts
def _style(ax, title):
    ax.set_facecolor(CARD); ax.set_title(title, color="white", loc="left", fontsize=13, fontweight="bold", pad=12)
    ax.tick_params(colors=GREY); [s.set_color("#2a4562") for s in ax.spines.values()]
    ax.spines["top"].set_visible(False); ax.spines["right"].set_visible(False)
    ax.grid(axis="y", color="#21405e", lw=0.6); ax.set_axisbelow(True)


def charts(k_b, k_u, d_b, d_u, risk, detection, faults):
    names = [C.MACHINES[m]["name"] for m in C.MACHINES]
    cols = ["#f25c5c", "#7a8cff", "#f5b02e", "#4cb3ff", "#c084fc", "#3ccf5a"]
    fig, ax = plt.subplots(figsize=(9, 5.2), facecolor=NAVY)
    bottom = np.zeros(2)
    for m, name, c in zip(C.MACHINES, names, cols):
        v = np.array([k_b["by_machine_kwh"][m], k_u["by_machine_kwh"][m]])
        ax.bar(["Baseline month", "Month with UrjaSense"], v, bottom=bottom, color=c, width=0.55, label=name)
        bottom += v
    for x, tot in enumerate(bottom):
        ax.text(x, tot + 25, f"{tot:,.0f} kWh", ha="center", color="white", fontsize=12, fontweight="bold")
    _style(ax, "Monthly energy by machine (simulated)")
    ax.set_ylabel("kWh per month", color=GREY); ax.set_ylim(0, max(bottom) * 1.15)
    ax.legend(facecolor=CARD, edgecolor="#2a4562", labelcolor="white", fontsize=9, loc="upper right")
    fig.tight_layout(); fig.savefig(RES / "chart_baseline_vs_after.png", dpi=160); plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 4.6), facecolor=NAVY)
    wb, wu = d_b[d_b.tonnes > 0], d_u[d_u.tonnes > 0]
    ax.plot(wb.index.day, wb.sec_kwh_per_t, "-o", color=RED, ms=4, label=f"Baseline (avg {wb.plant_kwh.sum()/wb.tonnes.sum():.0f} kWh/t)")
    ax.plot(wu.index.day, wu.sec_kwh_per_t, "-o", color=GREEN, ms=4, label=f"With UrjaSense (avg {wu.plant_kwh.sum()/wu.tonnes.sum():.0f} kWh/t)")
    _style(ax, "Specific energy consumption: kWh per tonne of springs, by day")
    ax.set_xlabel("Day of month", color=GREY); ax.set_ylabel("kWh / tonne", color=GREY); ax.set_ylim(0, None)
    ax.legend(facecolor=CARD, edgecolor="#2a4562", labelcolor="white")
    fig.tight_layout(); fig.savefig(RES / "chart_sec_daily.png", dpi=160); plt.close(fig)

    fig, ax = plt.subplots(figsize=(9, 4.6), facecolor=NAVY)
    risk = risk[risk.index.day <= 28]          # the bearing would seize on day 28
    ax.plot(risk.index.day, risk.risk * 100, "-o", color=AMBER, ms=4, label="Predicted failure risk (%)")
    ax2 = ax.twinx(); ax2.plot(risk.index.day, risk.vib, "--", color=BLUE, label="Vibration (mm/s)")
    ax2.tick_params(colors=GREY); ax2.set_ylabel("mm/s", color=GREY)
    bw = [d for d in detection if d["kind"] == "bearing_wear"][0]
    ax.axvline(28, color=RED, lw=1.5); ax.text(27.6, 45, "would seize\n(day 28)", color=RED, ha="right", fontsize=9, va="top")
    first = pd.Timestamp(bw["detect_time"]).day
    ax.axvline(first, color=GREEN, lw=1.5); ax.text(first - 0.3, 45, f"first alert\n(day {first})", color=GREEN, fontsize=9, va="top", ha="right")
    _style(ax, "Grinder 2: bearing wear caught before failure (test fault, nobody acts)")
    ax.set_xlim(0, 29); ax.set_ylim(0, 105); ax.set_xlabel("Day of month", color=GREY); ax.set_ylabel("risk %", color=GREY)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, facecolor=CARD, edgecolor="#2a4562", labelcolor="white", loc="center left")
    fig.tight_layout(); fig.savefig(RES / "chart_grinder_risk.png", dpi=160); plt.close(fig)


# ------------------------------------------------------------------ reports
def excel_report(metrics, d_b, d_u, alerts, detection):
    k = metrics["kpis"]; s = metrics["savings_vs_baseline"]
    summary = pd.DataFrame([
        ["Energy (kWh / month)", k["baseline"]["kwh"], k["with_urjasense"]["kwh"]],
        ["Output (tonnes)", k["baseline"]["tonnes"], k["with_urjasense"]["tonnes"]],
        ["kWh per tonne", k["baseline"]["sec_kwh_per_t"], k["with_urjasense"]["sec_kwh_per_t"]],
        ["Average power factor", k["baseline"]["avg_pf"], k["with_urjasense"]["avg_pf"]],
        ["CO2 (t / month, Scope 2)", k["baseline"]["co2_t"], k["with_urjasense"]["co2_t"]],
        ["Electricity cost (Rs / month)", k["baseline"]["cost_rs"], k["with_urjasense"]["cost_rs"]],
    ], columns=["Metric", "Baseline month", "Month with UrjaSense"])
    with pd.ExcelWriter(RES / "UrjaSense_Monthly_Energy_Report.xlsx", engine="openpyxl") as xw:
        summary.to_excel(xw, sheet_name="Summary", index=False)
        pd.DataFrame([{"Saving (kWh/month)": s["kwh_per_month"], "Saving %": s["pct"],
                       "Saving (Rs/month)": s["rs_per_month"], "CO2 avoided (t/yr)": s["co2_t_per_year"],
                       "Payback (months)": s["payback_months"]}]).to_excel(xw, sheet_name="Summary", index=False, startrow=9)
        d_u.to_excel(xw, sheet_name="Daily (with UrjaSense)"); d_b.to_excel(xw, sheet_name="Daily (baseline)")
        pd.DataFrame(alerts)[["time", "machine", "kind", "severity", "message", "message_hi", "action"]].to_excel(xw, sheet_name="Alerts", index=False)
        pd.DataFrame(detection).drop(columns="_first_minute").to_excel(xw, sheet_name="Detection test", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(60, max(12, max(len(str(c.value or "")) for c in col) + 2))


def pdf_report(metrics, d_u):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    k = metrics["kpis"]; s = metrics["savings_vs_baseline"]; b, u = k["baseline"], k["with_urjasense"]
    st = getSampleStyleSheet()
    h = ParagraphStyle("h", parent=st["Title"], fontSize=18, textColor=colors.HexColor("#0b1a2c"), alignment=0)
    p = ParagraphStyle("p", parent=st["BodyText"], fontSize=9.5, leading=13)
    small = ParagraphStyle("s", parent=p, fontSize=8, textColor=colors.HexColor("#555555"))
    doc = SimpleDocTemplate(str(RES / "UrjaSense_Energy_Carbon_Report.pdf"), pagesize=A4,
                            leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    rows = [["Metric", "Baseline month", "Month with UrjaSense", "Change"],
            ["Electricity (kWh)", f"{b['kwh']:,.0f}", f"{u['kwh']:,.0f}", f"{(u['kwh']/b['kwh']-1)*100:+.0f}%"],
            ["Output (tonnes of springs)", f"{b['tonnes']:.1f}", f"{u['tonnes']:.1f}", "same"],
            ["Specific energy (kWh / tonne)", f"{b['sec_kwh_per_t']:.0f}", f"{u['sec_kwh_per_t']:.0f}", f"{s['sec_change_pct']:+.0f}%"],
            ["Average power factor", f"{b['avg_pf']:.2f}", f"{u['avg_pf']:.2f}", ""],
            ["Scope 2 CO2 (tonnes)", f"{b['co2_t']:.2f}", f"{u['co2_t']:.2f}", f"{(u['co2_t']/b['co2_t']-1)*100:+.0f}%"],
            ["Electricity cost (Rs)", f"{b['cost_rs']:,}", f"{u['cost_rs']:,}", f"-Rs {b['cost_rs']-u['cost_rs']:,}"]]
    t = Table(rows, colWidths=[62 * mm, 36 * mm, 42 * mm, 30 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0b1a2c")),
                           ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 9),
                           ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
                           ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f6f9")]),
                           ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    mk = [["Machine", "Baseline kWh", "With UrjaSense kWh"]] + [
        [C.MACHINES[m]["name"], f"{b['by_machine_kwh'][m]:.0f}", f"{u['by_machine_kwh'][m]:.0f}"] for m in C.MACHINES]
    t2 = Table(mk, colWidths=[62 * mm, 36 * mm, 42 * mm])
    t2.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#13283f")),
                            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 9),
                            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc"))]))
    story = [Paragraph("UrjaSense · Monthly Energy &amp; Carbon Report", h),
             Paragraph("Plant: small spring manufacturer (prototype run on <b>simulated</b> data) · Period: September 2026", p),
             Spacer(1, 6), t, Spacer(1, 10),
             Paragraph(f"<b>Summary for buyers (OEM supplier carbon request):</b> electricity per tonne of springs fell "
                       f"from {b['sec_kwh_per_t']:.0f} to {u['sec_kwh_per_t']:.0f} kWh at the same output. Annualised, this avoids about "
                       f"<b>{s['co2_t_per_year']:.1f} t CO2</b> and saves about <b>Rs {s['rs_per_month']*12:,}</b> a year.", p),
             Spacer(1, 8), t2, Spacer(1, 8),
             Image(str(RES / "chart_sec_daily.png"), width=170 * mm, height=87 * mm),
             Paragraph("Method: Scope 2 emissions = grid electricity (kWh) x CEA grid emission factor "
                       f"{C.GRID_CO2_T_PER_MWH} tCO2/MWh (GHG Protocol, location-based). Specific energy consumption = "
                       "kWh / tonne of finished springs. Tariff Rs 8/kWh (estimate). Data: 1-minute machine readings; "
                       "in this prototype the readings are simulated from the author's plant parameters.", small)]
    doc.build(story)


def dashboard_data(metrics, d_b, d_u, alerts, risk_raw, risk_u, detection, normal):
    DASH.mkdir(exist_ok=True)
    payload = {
        "generated": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M"),
        "config": {"machines": C.MACHINES, "scenarios": C.SCENARIOS, "tariff": C.TARIFF_RS_PER_KWH,
                   "co2": C.GRID_CO2_T_PER_MWH, "plan": C.PLAN_RS_PER_MONTH, "setup": C.SETUP_COST_RS,
                   "furnace_set": C.FURNACE_SET_CYCLE_MIN, "furnace_grace": C.FURNACE_CUTOFF_GRACE_MIN,
                   "batches": C.FURNACE_BATCHES_PER_DAY, "pf_alert": C.PF_ALERT_BELOW,
                   "overload_factor": C.OVERLOAD_FACTOR, "shift": [C.SHIFT_START_H, C.SHIFT_END_H],
                   "lunch": list(C.LUNCH), "monthly_t": C.MONTHLY_OUTPUT_T},
        "normal": normal,
        "metrics": {k: metrics[k] for k in ["kpis", "savings_vs_baseline", "detection_test", "ml_model", "bearing_wear",
                                            "baseline_month_flags", "baseline_first_flag_by_kind"]},
        "daily": {"days": [d.strftime("%d %b") for d in d_u.index],
                  "baseline_kwh": d_b["plant_kwh"].round(1).tolist(), "after_kwh": d_u["plant_kwh"].round(1).tolist(),
                  "tonnes": d_u["tonnes"].tolist(),
                  "after_by_machine": {m: d_u[f"{m}_kwh"].round(2).tolist() for m in C.MACHINES},
                  "after_pf": [None if np.isnan(x) else round(float(x), 3) for x in d_u["avg_pf"]]},
        "alerts": sorted(alerts, key=lambda a: a["minute"]),
        "risk_test": {"days": [d.strftime("%d %b") for d in risk_raw.index], "risk": risk_raw["risk"].tolist(),
                      "vib": risk_raw["vib"].round(2).tolist(), "kw_ratio": risk_raw["kw_ratio"].round(3).tolist()},
        "detection": [{k: v for k, v in d.items() if k != "_first_minute"} for d in detection],
    }
    (DASH / "data.js").write_text("window.URJA = " + json.dumps(payload, default=str) + ";\n")


if __name__ == "__main__":
    main()
