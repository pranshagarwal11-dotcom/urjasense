"""
WhatsApp alerts for the operator / owner.

Uses the Twilio WhatsApp API over plain HTTPS (no SDK needed). By default it runs in
DRY-RUN mode and only prints the message, so the prototype works without an account.

To send real messages (Twilio sandbox is free for testing):
    export TWILIO_ACCOUNT_SID=ACxxxxxxxx
    export TWILIO_AUTH_TOKEN=xxxxxxxx
    export TWILIO_WHATSAPP_FROM=whatsapp:+14155238886      # Twilio sandbox number
    export URJASENSE_WHATSAPP_TO=whatsapp:+91XXXXXXXXXX     # your number (joined to sandbox)
    python -m urjasense.alerts --test
"""
from __future__ import annotations

import base64
import os
import sys
import urllib.parse
import urllib.request


def format_alert(alert: dict) -> str:
    t = alert["time"][11:16] if len(alert.get("time", "")) >= 16 else ""
    return (f"⚡ UrjaSense · {t}\n"
            f"{alert['message_hi']}\n"
            f"({alert['message']})\n"
            f"👉 {alert['action']}")


def send_whatsapp(text: str, to: str | None = None) -> dict:
    sid = os.getenv("TWILIO_ACCOUNT_SID")
    token = os.getenv("TWILIO_AUTH_TOKEN")
    sender = os.getenv("TWILIO_WHATSAPP_FROM")
    to = to or os.getenv("URJASENSE_WHATSAPP_TO")
    if not all([sid, token, sender, to]):
        print("[DRY-RUN] WhatsApp message:\n" + text + "\n")
        return {"status": "dry-run"}
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    data = urllib.parse.urlencode({"From": sender, "To": to, "Body": text}).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode())
    with urllib.request.urlopen(req, timeout=15) as r:
        return {"status": r.status}


if __name__ == "__main__":
    if "--test" in sys.argv:
        demo = {"time": "2026-09-03 12:20:00",
                "message": "Furnace 1 has run 11 min. Set cycle is 10 min. Auto cut-off applied.",
                "message_hi": "Furnace 1 11 min se chal rahi hai, set cycle 10 min hai. Auto cut-off kar diya.",
                "action": "Edge gateway cut the heater off. Check the job card cycle time."}
        print(send_whatsapp(format_alert(demo)))
