"""
UrjaSense plant configuration.

All machine parameters below describe a small spring-manufacturing plant modelled on
the author's operations experience at Vinay Enterprises (Jun 2024 - Mar 2026).
The monthly energy split is the author's estimate shown on slide 9 of the deck:
baseline ~1,500 kWh/month -> ~800 kWh/month after the fixes.

Everything in this prototype runs on SIMULATED minute-level data generated from
these parameters. No live sensor data is used yet (that is the pilot phase).
"""

GRID_CO2_T_PER_MWH = 0.71      # CEA CO2 baseline database, grid emission factor
TARIFF_RS_PER_KWH = 8.0        # author estimate, LT industrial
PLAN_RS_PER_MONTH = 500        # UrjaSense subscription
SETUP_COST_RS = 29_500         # one-time kit + fixes (slide 10)
LINE_VOLTAGE = 415.0           # 3-phase LT supply
SHIFT_START_H = 9              # 09:00
SHIFT_END_H = 19               # 19:00
LUNCH = (13 * 60, 13 * 60 + 30)  # 13:00-13:30, machines stopped
WEEKLY_OFF = 6                 # Sunday (Mon=0)
MONTHLY_OUTPUT_T = 10.0        # tonnes of springs per month (simulated, same in both scenarios)

# Furnace cycle the spring actually needs (heat-treatment), and the auto cut-off margin
FURNACE_SET_CYCLE_MIN = 10
FURNACE_CUTOFF_GRACE_MIN = 1
FURNACE_BATCHES_PER_DAY = 18

# Thresholds used by the detectors
PF_ALERT_BELOW = 0.92
OVERLOAD_FACTOR = 1.10          # current above 110% of rated -> overload
OVERLOAD_MIN_MINUTES = 5
IDLE_MIN_MINUTES = 10
LEARN_DAYS = 7                  # first week of data sets each machine's normal band

MACHINES = {
    "furnace1": {
        "name": "Furnace 1", "type": "furnace", "rated_kw": 4.5, "rated_a": 6.3,
        "desc": "Heat-treatment furnace (hardening / tempering of springs)",
    },
    "coiler1": {
        "name": "Coiler 1 (25 mm)", "type": "motor", "rated_kw": 3.7, "rated_a": 6.5,
        "rated_wire_mm": 25, "desc": "Heavy coiler rated for wire up to 25 mm",
    },
    "coiler3": {
        "name": "Coiler 3 (15 mm)", "type": "motor", "rated_kw": 2.2, "rated_a": 3.8,
        "rated_wire_mm": 15, "desc": "Coiler rated for wire up to 15 mm",
    },
    "autocoiler": {
        "name": "Auto Coiler (CNC)", "type": "motor", "rated_kw": 2.2, "rated_a": 3.8,
        "rated_wire_mm": 6, "desc": "CNC coiler for small springs",
    },
    "grinder2": {
        "name": "Grinder 2", "type": "motor", "rated_kw": 3.0, "rated_a": 5.2,
        "desc": "Rotary end-grinding machine",
    },
    "compressor": {
        "name": "Air Compressor", "type": "motor", "rated_kw": 2.2, "rated_a": 3.8,
        "desc": "Shop air compressor",
    },
}

# Scenario parameters (running kW, hours per working day, power factor, etc.)
# Tuned so the monthly totals reproduce the deck: ~1,500 kWh baseline, ~800 kWh after.
SCENARIOS = {
    "baseline": {
        "label": "Before fixes (baseline)",
        "motor_pf": 0.72,
        "furnace_cycle_min": 20,          # operator habit: ~20 min for a ~10 min need
        "furnace_guard": False,
        "coiler3_24mm_hours": 3.08,       # oversize 24 mm wire run on the 15 mm coiler
        "coiler3_24mm_kw": 3.00,          # overloaded, slow coiling
        "coiler3_15mm_hours": 1.25, "coiler3_15mm_kw": 1.85,
        "coiler1_hours": 0.0, "coiler1_kw": 2.16,
        "auto_hours": 6.0, "auto_kw": 0.96,
        "grinder_hours": 5.0, "grinder_kw": 1.54, "grinder_vib": 7.0,   # worn bearings
        "comp_load_kw": 2.2, "comp_duty": 0.262,
    },
    "after": {
        "label": "After fixes + UrjaSense",
        "motor_pf": 0.955,
        "furnace_cycle_min": 10,
        "furnace_guard": True,
        "coiler3_24mm_hours": 0.0, "coiler3_24mm_kw": 3.00,
        "coiler3_15mm_hours": 1.25, "coiler3_15mm_kw": 1.85,
        "coiler1_hours": 1.60, "coiler1_kw": 2.16,   # 24 mm jobs moved to the rated machine
        "auto_hours": 6.0, "auto_kw": 0.705,
        "grinder_hours": 5.0, "grinder_kw": 0.77, "grinder_vib": 2.5,
        "comp_load_kw": 2.2, "comp_duty": 0.157,
    },
}
