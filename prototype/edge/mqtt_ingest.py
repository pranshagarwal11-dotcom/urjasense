"""
Cloud-side ingest for the pilot (not used by the simulated prototype run).

Subscribes to  urjasense/<plant>/<machine>/reading  messages from the ESP32 edge nodes
and appends them to data/live_readings.csv in the same column style the analytics
engine uses (<machine>_kw, <machine>_a, ...), so run_detectors() can read real data.

    pip install paho-mqtt pandas
    python mqtt_ingest.py --host broker.example.com
"""
import argparse
import csv
import json
import time
from pathlib import Path

import paho.mqtt.client as mqtt

OUT = Path(__file__).resolve().parent.parent / "analytics" / "data" / "live_readings.csv"


def on_message(client, userdata, msg):
    _, plant, machine, kind = msg.topic.split("/")
    data = json.loads(msg.payload)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    new = not OUT.exists()
    with OUT.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["received", "plant", "machine", "kind", "kw", "a", "pf", "temp_c", "cycle_min", "cutoff", "raw"])
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), plant, machine, kind, data.get("kw"), data.get("a"),
                    data.get("pf"), data.get("temp_c"), data.get("cycle_min"), data.get("cutoff"), json.dumps(data)])
    print(plant, machine, kind, data)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=1883)
    a = ap.parse_args()
    try:                                   # paho-mqtt 2.x
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    except AttributeError:                 # paho-mqtt 1.x
        c = mqtt.Client()
    c.on_message = on_message
    c.connect(a.host, a.port)
    c.subscribe("urjasense/+/+/+")
    c.loop_forever()
