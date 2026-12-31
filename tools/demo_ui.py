#!/usr/bin/env python3
"""Demo UI: fake heart-rate data on http://127.0.0.1:8788 (no watch needed).

    python demo_ui.py
"""
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pc"))
import hr_server as m  # noqa: E402

hub = m.Hub()
hub._write_csv = lambda *a, **k: None          # no CSV in demo mode
hub.set_device("Pixel Watch 3 (demo)", "AA:BB:CC:DD:EE:FF")
m.start_http(hub, 8788)
m.log("demo UI: http://127.0.0.1:8788")

now = time.time()
bpm = 74
for i in range(170):                           # 8 minutes of realistic curve
    t = now - 510 + i * 3
    bpm = max(58, min(150, int(bpm + math.sin(i / 17) * 3.2 + random.uniform(-2.5, 2.6))))
    hub.samples.append({"t": t, "bpm": bpm, "rr": [60000 / bpm + random.uniform(-15, 15)], "contact": True})
hub.last_sample_ts = now
hub.set_status("connecte", "Streaming (demo)")

while True:
    bpm = max(58, min(150, int(bpm + random.uniform(-2, 2))))
    hub.push(bpm, [60000 / bpm + random.uniform(-15, 15)], True)
    time.sleep(1)
