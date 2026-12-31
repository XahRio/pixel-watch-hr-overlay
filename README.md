# Pixel Watch heart rate overlay (no cloud)

Live heart rate from a **Google Pixel Watch 3** (Wear OS) on your PC:

- a tiny **always-on-top, click-through BPM panel** you can leave over a game,
- a **web dashboard** with a gauge, heart-rate zones, a 10-minute chart and CSV logging.

No account, no cloud service, no OBS plugin. Everything stays on your machines.

![BPM overlay](docs/overlay.png)

```
┌──────────────┐   Wi-Fi    ┌───────────────────┐   WebSocket   ┌────────────────────┐
│ Pixel Watch  │ ─────────► │ relay (any host)  │ ◄──────────── │ PC: relay_client.py │
│ HeartSoos    │  ws /ws/…  │ relay/relay.py    │   /listen     │  → web UI + overlay │
└──────────────┘            └───────────────────┘               └────────────────────┘
```

## Why this design

A Pixel Watch 2/3 can broadcast heart rate on the standard Bluetooth LE
Heart Rate service (`0x180D`), and that is the clean way to read it... in
theory. In practice, on Windows 10 with an Intel AX211 adapter, every BLE
connection attempt to the watch ended in a GATT timeout (5 different
attempts, with and without pairing, while the watch was advertising
correctly). If your setup works over BLE, use `pc/hr_server.py` — otherwise
the watch app + WebSocket path below is the one that works.

The watch app **HeartSoos** (free, Wear OS) reads the sensor and publishes
`{"heartRate": 78}` to any WebSocket URL. That gives two options:

| Mode | When | How |
|---|---|---|
| **Relay** (recommended) | watch and PC are on different subnets, or anything blocks inbound connections to the PC | watch → relay host → PC (PC only makes an outbound connection) |
| **Direct** | watch and PC are on the same LAN and can reach each other | watch → PC directly |
| **BLE** | standard BLE heart-rate strap (Polar, Wahoo, ...) | PC connects to the sensor over Bluetooth LE |

## Repository layout

```
pc/
  relay_client.py   relay mode: listens to the relay, serves the UI + overlay data
  direct_server.py  direct mode: the watch connects straight to the PC
  hr_server.py      BLE mode + shared Hub, HTTP/SSE server and CSV logging
  overlay.py        always-on-top click-through BPM panel (tkinter, Windows)
  ui.html           web dashboard
  config.json       relay URL for relay_client.py
relay/
  relay.py          dependency-free WebSocket relay (stdlib only)
  hr-relay.service  systemd unit
tools/
  fake_watch.py     publishes fake BPM to test the chain without the watch
  demo_ui.py        fake data for the dashboard, no watch needed
start.cmd           Windows launcher: relay client + overlay
overlay.cmd         Windows launcher: overlay only
```

## Requirements

- Python 3.10+ (tested with 3.12) on the PC, Windows 10/11 for the overlay.
- The relay needs only Python 3 (any OS) — no packages.
- Packages: `websockets` (relay/direct mode), `bleak` (BLE mode only).

```
py -3.12 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## Watch setup

Install **HeartSoos** from the Play Store *on the watch* (watch-only apps do
not show up in the phone's Play Store). In the app, set the WebSocket URL:

```
ws://<RELAY-HOST>:8790/ws/default      (relay mode)
ws://<PC-IP>:8790/ws/default           (direct mode)
```

and press connect / start. The app sends `{"heartRate": <int>}` roughly once
per second while it runs.

## Mode A — relay (recommended)

Use this when the watch (e.g. `192.168.1.x`) and the PC (e.g. `192.168.0.x`)
are on different subnets, or when the PC is behind a VPN that filters
inbound LAN traffic. The PC never accepts a connection: it dials out.

1. On a host both the watch and the PC can reach (a home server, a NAS, a
   small VPS), copy `relay/relay.py` to `/opt/hr-relay/relay.py`, install
   `relay/hr-relay.service` and enable it:

   ```
   scp relay/relay.py root@HOST:/opt/hr-relay/relay.py
   scp relay/hr-relay.service root@HOST:/etc/systemd/system/
   ssh root@HOST "systemctl daemon-reload && systemctl enable --now hr-relay"
   ```

   TCP port 8790 must be reachable from the watch and from the PC. The relay
   logs publishers/listeners to the journal: `journalctl -u hr-relay -f`.

2. On the watch, point HeartSoos to `ws://<RELAY-HOST>:8790/ws/default`.

3. On the PC, edit `pc/config.json`:

   ```json
   { "relay_url": "ws://<RELAY-HOST>:8790/listen" }
   ```

   then:

   ```
   .venv\Scripts\python pc\relay_client.py     # web UI on http://127.0.0.1:8787
   .venv\Scripts\pythonw pc\overlay.py         # optional BPM panel
   ```

   or just double-click `start.cmd` (runs both).

## Mode B — direct (same LAN)

If the watch and the PC are on the same subnet:

```
.venv\Scripts\python pc\direct_server.py       # listens on 0.0.0.0:8790
```

and set HeartSoos to `ws://<PC-IP>:8790/ws/default`. The script prints the
exact URL to type. The PC firewall must allow inbound TCP 8790.

## Mode C — BLE (standard heart-rate straps)

```
.venv\Scripts\python pc\hr_server.py           # BLE scan + connect
.venv\Scripts\python pc\hr_server.py --scan    # list visible BLE devices
```

Works with any device advertising the standard Heart Rate service
(`0x180D` / `0x2A37`). On the Pixel Watch 3 + Windows this path did not
work in our tests (see above); it is kept because it is the simplest path
for chest straps and because the HTTP server and the Hub live there.

## Overlay

- Drag it anywhere with the left mouse button; the position is saved.
- Right-click: **Lock** (also `Ctrl+Alt+B`) or **Quit**.
- Locked = click-through and no focus stealing: the panel floats over a
  fullscreen game and never intercepts clicks.
- Colours follow heart-rate zones: Rest ≤ 59, Easy ≤ 99, Active ≤ 139,
  Hard ≤ 169, Max above.

## Web dashboard

Open <http://127.0.0.1:8787/>: live gauge, session min/avg/max, 10-minute
chart, zone colours. Each run writes a CSV in `pc/sessions/`.

![Dashboard](docs/dashboard.png)

Endpoints: `/api/snapshot` (JSON state), `/api/session.csv`, `/events`
(Server-Sent Events stream), `POST /api/reconnect`.

## Limitations

- **HeartSoos only sends the BPM** — no RR intervals, so the RR field stays
  empty in relay/direct mode. BLE mode does get RR if the strap sends them.
- Latency is typically 1–3 s; the watch battery drains faster while streaming.
- HeartSoos is a third-party app, not affiliated with this project; it may
  change, disappear from the Play Store, or drop the URL setting some day.
- Tested configuration: Pixel Watch 3, Windows 10, Python 3.12. Not a
  medical device.

## Troubleshooting

- **Nothing arrives at the relay** — check `journalctl -u hr-relay -f` on the
  relay host. No "publisher connected" line means the watch cannot reach the
  relay (wrong IP, wrong port, subnet, or the app is not started).
- **"connected but no data"** — HeartSoos must be actively streaming; check
  the relay log for `frame #1`.
- **Test the chain without the watch** —
  `.venv\Scripts\python tools\fake_watch.py ws://<RELAY-HOST>:8790/ws/default`
  should make the overlay and dashboard move.
- **No watch needed for the UI** — `.venv\Scripts\python tools\demo_ui.py`
  serves fake data on <http://127.0.0.1:8788/>.

## License

MIT — see [LICENSE](LICENSE).
