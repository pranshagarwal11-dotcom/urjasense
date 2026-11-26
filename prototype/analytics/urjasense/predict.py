"""
UrjaSense PREDICT module: bearing / clutch failure risk for a motor.

Model: gradient-boosted trees on four daily features of a motor
  kw_ratio    - today's mean running kW / the motor's week-1 normal
  kw_slope    - slope of kw_ratio over the last 5 working days
  vib         - mean running vibration (mm/s)
  vib_slope   - slope of vibration over the last 5 working days
Label: "fails within the next 7 days".

Training data: 2,000 simulated motor histories (healthy and wearing, random onset,
speed and noise). The model is tested on (a) held-out simulated histories and
(b) the Grinder 2 fault in the simulated test month, which it never saw.
This is a prototype model: in the pilot it is retrained on real current and
vibration data from the plant (and benchmarked on UCI AI4I 2020, see ai4i.py).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import precision_score, recall_score, roc_auc_score

from . import config as C

FEATURES = ["kw_ratio", "kw_slope", "vib", "vib_slope"]
HORIZON_DAYS = 7
RISK_ALERT = 0.5


def _slope(y: np.ndarray, k: int = 5) -> np.ndarray:
    out = np.zeros(len(y))
    x = np.arange(k) - (k - 1) / 2
    for i in range(len(y)):
        w = y[max(0, i - k + 1): i + 1]
        if len(w) == k:
            out[i] = float(np.dot(x, w - w.mean()) / np.dot(x, x))
    return out


def _features_from_daily(kw_ratio: np.ndarray, vib: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame({"kw_ratio": kw_ratio, "kw_slope": _slope(kw_ratio),
                         "vib": vib, "vib_slope": _slope(vib)})


def synthetic_histories(n: int = 2000, days: int = 40, seed: int = 11) -> pd.DataFrame:
    """Daily motor histories. ~55% develop wear that ends in failure."""
    rng = np.random.default_rng(seed)
    rows = []
    for h in range(n):
        wears = rng.random() < 0.55
        base_vib = rng.uniform(1.8, 3.2)
        noise_kw, noise_vib = rng.uniform(0.01, 0.04), rng.uniform(0.15, 0.45)
        g = np.zeros(days)
        fail_day = None
        if wears:
            onset = rng.integers(3, days - 8)
            length = rng.integers(7, 25)
            fail_day = onset + length
            t = np.arange(days)
            g = np.clip((t - onset) / length, 0, 1)
            g[t > fail_day] = 0       # history ends with failure; days after are dropped
        kw_ratio = 1 + rng.uniform(0.4, 0.8) * g ** 1.5 + rng.normal(0, noise_kw, days)
        vib = base_vib + rng.uniform(6, 11) * g ** 2 + rng.normal(0, noise_vib, days)
        f = _features_from_daily(kw_ratio, vib)
        f["history"] = h
        f["day"] = np.arange(days)
        if fail_day is not None:
            f["label"] = ((fail_day - f["day"] >= 0) & (fail_day - f["day"] <= HORIZON_DAYS)).astype(int)
            f = f[f["day"] <= fail_day]
        else:
            f["label"] = 0
        rows.append(f[f["day"] >= 4])      # need 5 days for slopes
    return pd.concat(rows, ignore_index=True)


def train(seed: int = 11) -> tuple[GradientBoostingClassifier, dict]:
    data = synthetic_histories(seed=seed)
    hist = data["history"].unique()
    rng = np.random.default_rng(seed)
    test_h = set(rng.choice(hist, size=len(hist) // 5, replace=False))
    tr, te = data[~data.history.isin(test_h)], data[data.history.isin(test_h)]
    model = GradientBoostingClassifier(n_estimators=150, max_depth=3, random_state=seed)
    model.fit(tr[FEATURES], tr["label"])
    p = model.predict_proba(te[FEATURES])[:, 1]
    yhat = (p >= RISK_ALERT).astype(int)
    metrics = {
        "train_rows": int(len(tr)), "test_rows": int(len(te)),
        "test_histories": int(len(test_h)),
        "roc_auc": round(float(roc_auc_score(te["label"], p)), 3),
        "precision": round(float(precision_score(te["label"], yhat)), 3),
        "recall": round(float(recall_score(te["label"], yhat)), 3),
    }
    return model, metrics


def daily_motor_features(df: pd.DataFrame, machine: str, normal_kw: float) -> pd.DataFrame:
    """Daily features for one motor from the minute stream (working days only)."""
    # loaded running only: ignore minutes where the motor spins with no job (handled by idle detector)
    on = df[f"{machine}_on"] & (df[f"{machine}_kw"] > 0.5 * normal_kw)
    g = df[on].groupby(df[on].index.date)
    daily = pd.DataFrame({"kw": g[f"{machine}_kw"].mean()})
    vib_col = f"{machine}_vib_mm_s"
    daily["vib"] = g[vib_col].mean() if vib_col in df else 2.5
    daily.index = pd.to_datetime(daily.index)
    f = _features_from_daily((daily["kw"] / normal_kw).to_numpy(), daily["vib"].to_numpy())
    f.index = daily.index
    return f


def daily_risk(model, df: pd.DataFrame, machine: str, normal_kw: float) -> pd.DataFrame:
    f = daily_motor_features(df, machine, normal_kw)
    f["risk"] = model.predict_proba(f[FEATURES])[:, 1].round(3)
    f.loc[f.index[:4], "risk"] = 0.0        # not enough history for slopes yet
    return f
