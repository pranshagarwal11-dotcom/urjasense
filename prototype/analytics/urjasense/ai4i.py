"""
Benchmark the failure-prediction approach on the public UCI AI4I 2020
Predictive Maintenance dataset (10,000 machine records, 5 failure modes).

The dataset is not bundled. Download it once (free, CC BY 4.0):
    https://archive.ics.uci.edu/dataset/601/ai4i+2020+predictive+maintenance+dataset
and save the CSV as  prototype/analytics/data/ai4i2020.csv

Then run:
    python -m urjasense.ai4i
Results are written to results/ai4i_metrics.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import classification_report, roc_auc_score
from sklearn.model_selection import train_test_split

HERE = Path(__file__).resolve().parent.parent
CSV = HERE / "data" / "ai4i2020.csv"
OUT = HERE / "results" / "ai4i_metrics.json"


def load(path: Path = CSV) -> tuple[pd.DataFrame, pd.Series]:
    df = pd.read_csv(path)
    X = pd.DataFrame({
        "type": df["Type"].map({"L": 0, "M": 1, "H": 2}),
        "air_k": df["Air temperature [K]"],
        "process_k": df["Process temperature [K]"],
        "rpm": df["Rotational speed [rpm]"],
        "torque_nm": df["Torque [Nm]"],
        "tool_wear_min": df["Tool wear [min]"],
    })
    # physics features (the same idea UrjaSense uses: power and thermal margin)
    X["power_w"] = X["torque_nm"] * X["rpm"] * 2 * np.pi / 60
    X["temp_diff_k"] = X["process_k"] - X["air_k"]
    X["wear_x_torque"] = X["tool_wear_min"] * X["torque_nm"]
    y = df["Machine failure"].astype(int)
    return X, y


def main(path: Path = CSV) -> dict:
    if not path.exists():
        print(f"AI4I file not found at {path}.\nDownload it from the UCI link in this file's docstring.")
        sys.exit(1)
    X, y = load(path)
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, stratify=y, random_state=42)
    model = GradientBoostingClassifier(n_estimators=200, max_depth=3, random_state=42)
    model.fit(Xtr, ytr)
    p = model.predict_proba(Xte)[:, 1]
    rep = classification_report(yte, (p >= 0.5).astype(int), output_dict=True)
    metrics = {
        "dataset": "UCI AI4I 2020 Predictive Maintenance",
        "rows": int(len(X)), "failure_rate": round(float(y.mean()), 4),
        "test_rows": int(len(Xte)),
        "roc_auc": round(float(roc_auc_score(yte, p)), 3),
        "failure_precision": round(rep["1"]["precision"], 3),
        "failure_recall": round(rep["1"]["recall"], 3),
        "accuracy": round(rep["accuracy"], 3),
        "feature_importance": {k: round(float(v), 3) for k, v in
                               sorted(zip(X.columns, model.feature_importances_), key=lambda t: -t[1])},
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(metrics, indent=2))
    print(json.dumps(metrics, indent=2))
    return metrics


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else CSV)
