#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BLE heart-rate server + shared Hub + HTTP/SSE web UI.

BLE mode: the watch (or any standard BLE heart-rate strap) advertises the
"Heart Rate" service (0x180D). On the watch:
    Settings > Connectivity > Share heart rate
    (or the "Connected fitness" tile in quick settings)
This script connects over Bluetooth LE and serves the live BPM at
http://127.0.0.1:8787

Note: on Windows this BLE path did NOT work with a Pixel Watch 3
(GATT connection timeouts - see README). Use relay_client.py or
direct_server.py instead; both import the Hub and the HTTP server
from this file.

    python hr_server.py            # BLE mode (auto reconnect)
    python hr_server.py --scan     # diagnostic: list visible BLE devices
    python hr_server.py --debug    # print raw notification frames
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import queue
import sys
import threading
import time
import traceback
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from bleak import BleakClient, BleakScanner
except ImportError:  # BLE mode needs bleak; relay mode does not
    BleakClient = BleakScanner = None

BASE = Path(__file__).resolve().parent
HR_SVC = "0000180d-0000-1000-8000-00805f9b34fb"
HR_CHR = "00002a37-0000-1000-8000-00805f9b34fb"
STATE_FILE = BASE / "state.json"
LOG_FILE = BASE / "bpm.log"


def log(msg: str) -> None:
    line = "%s  %s" % (datetime.now().strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write("%s  %s\n" % (datetime.now().isoformat(timespec="seconds"), msg))
    except OSError:
        pass


# --------------------------------------------------------------------------
# Shared state between the Bluetooth loop and the HTTP server
# --------------------------------------------------------------------------
class Hub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: set[queue.Queue] = set()
        self.samples: deque[dict] = deque(maxlen=86400)
        self.status = "demarrage"
        self.detail = "Initialisation..."
        self.device = ""
        self.address = ""
        self.started = time.time()
        self.reconnect_requested = False
        self._csv = None
        self._csv_path: Path | None = None
        self._csv_buffer: list[str] = []
        self.last_sample_ts = 0.0

    # ---- abonnement SSE -------------------------------------------------
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.discard(q)

    def _broadcast(self, payload: str) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                pass

    # ---- status -----------------------------------------------------------
    def set_status(self, status: str, detail: str = "") -> None:
        with self._lock:
            if status == self.status and detail == self.detail:
                return
            self.status = status
            self.detail = detail
        log("[%s] %s" % (status, detail))
        self._broadcast(json.dumps({"type": "status", "status": status, "detail": detail}))

    def set_device(self, name: str, address: str) -> None:
        with self._lock:
            self.device = name
            self.address = address
        self._broadcast(json.dumps({"type": "device", "name": name, "address": address}))

    # ---- samples --------------------------------------------------------
    def push(self, bpm: int, rr: list[float], contact: bool) -> None:
        now = time.time()
        sample = {"t": now, "bpm": bpm, "rr": rr, "contact": contact}
        with self._lock:
            self.samples.append(sample)
            self.last_sample_ts = now
        self._write_csv(now, bpm, rr, contact)
        self._broadcast(json.dumps({"type": "sample", **sample}))

    def _write_csv(self, now: float, bpm: int, rr: list[float], contact: bool) -> None:
        try:
            if self._csv is None:
                stamp = datetime.fromtimestamp(now).strftime("%Y%m%d-%H%M%S")
                (BASE / "sessions").mkdir(exist_ok=True)
                self._csv_path = BASE / "sessions" / ("bpm-%s.csv" % stamp)
                self._csv = self._csv_path.open("w", newline="", encoding="utf-8")
                self._csv.write("horodatage,bpm,rr_ms,contact\n")
            self._csv.write("%s,%d,%s,%d\n" % (
                datetime.fromtimestamp(now).isoformat(timespec="milliseconds"),
                bpm,
                " ".join("%.0f" % x for x in rr),
                1 if contact else 0,
            ))
            self._csv.flush()
        except OSError as exc:
            log("CSV: %s" % exc)

    def csv_text(self) -> str:
        if self._csv_path and self._csv_path.exists():
            try:
                return self._csv_path.read_text(encoding="utf-8")
            except OSError:
                pass
        rows = ["horodatage,bpm,rr_ms,contact"]
        with self._lock:
            data = list(self.samples)
        for s in data:
            rows.append("%s,%d,%s,%d" % (
                datetime.fromtimestamp(s["t"]).isoformat(timespec="milliseconds"),
                s["bpm"], " ".join("%.0f" % x for x in s["rr"]), 1 if s["contact"] else 0))
        return "\n".join(rows) + "\n"

    def hello(self) -> str:
        with self._lock:
            samples = list(self.samples)
            status, detail = self.status, self.detail
            device, address, started = self.device, self.address, self.started
        return json.dumps({
            "type": "hello",
            "samples": samples,
            "status": status,
            "detail": detail,
            "device": device,
            "address": address,
            "started": started,
            "now": time.time(),
        })

    def snapshot(self) -> dict:
        with self._lock:
            samples = list(self.samples)
            return {
                "status": self.status,
                "detail": self.detail,
                "device": self.device,
                "address": self.address,
                "started": self.started,
                "now": time.time(),
                "last": samples[-1] if samples else None,
                "count": len(samples),
            }


# --------------------------------------------------------------------------
# Heart Rate profile parsing (0x2A37)
# --------------------------------------------------------------------------
def parse_hr(data: bytes, debug: bool = False) -> tuple[int | None, list[float], bool]:
    if debug:
        log("trame 2A37: %s" % data.hex(" "))
    if len(data) < 2:
        return None, [], False
    flags = data[0]
    idx = 1
    if flags & 0x01:                       # 16-bit value
        if len(data) < 3:
            return None, [], False
        bpm = int.from_bytes(data[1:3], "little")
        idx = 3
    else:
        bpm = data[1]
        idx = 2
    contact = bool(flags & 0x04)           # bit "sensor contact detected"
    rr: list[float] = []
    if flags & 0x08:                       # energy expended (kJ) present
        idx += 2
    if flags & 0x10:                       # RR intervals in 1/1024 s
        while idx + 1 < len(data):
            raw = int.from_bytes(data[idx:idx + 2], "little")
            rr.append(raw * 1000.0 / 1024.0)
            idx += 2
    if bpm == 0:
        return None, rr, contact
    return bpm, rr, contact


# --------------------------------------------------------------------------
# Bluetooth
# --------------------------------------------------------------------------
def _uuid_is_hr(uuid: str) -> bool:
    u = str(uuid).lower().replace("0x", "")
    return u.startswith("0000180d") or u == "180d"


def _adv_has_hr(adv) -> bool:
    try:
        return any(_uuid_is_hr(u) for u in (adv.service_uuids or []))
    except AttributeError:
        return False


async def scan_devices(timeout: float = 6.0) -> list[tuple]:
    raw = await BleakScanner.discover(timeout=timeout, return_adv=True)
    items: list[tuple] = []
    if isinstance(raw, dict):
        for _addr, val in raw.items():
            if isinstance(val, (tuple, list)) and len(val) == 2:
                items.append((val[0], val[1]))
            else:
                items.append((val, None))
    else:
        for entry in raw:
            if isinstance(entry, (tuple, list)) and len(entry) == 2:
                items.append((entry[0], entry[1]))
            else:
                items.append((entry, None))
    return items


async def cmd_scan(timeout: float) -> None:
    log("scan Bluetooth LE (%.0f s)... " % timeout)
    items = await scan_devices(timeout)
    items.sort(key=lambda it: (not _adv_has_hr(it[1]) if it[1] else True,
                               -((getattr(it[1], "rssi", 0) or 0))))
    print()
    print("%-38s %-24s %5s  %-4s %s" % ("ADRESSE", "NOM", "RSSI", "FC", "SERVICES"))
    print("-" * 110)
    for dev, adv in items:
        name = (getattr(adv, "local_name", None) or dev.name or "")
        rssi = getattr(adv, "rssi", None)
        uuids = getattr(adv, "service_uuids", None) or []
        print("%-38s %-24s %5s  %-4s %s" % (
            dev.address, name[:24], rssi if rssi is not None else "",
            "OUI" if _adv_has_hr(adv) else "-",
            ",".join(str(u)[4:8] for u in uuids)[:60]))
    print()
    hr = [it for it in items if it[1] is not None and _adv_has_hr(it[1])]
    if hr:
        dev, adv = hr[0]
        print(">> Montre candidate : %s (%s)" % (dev.address, getattr(adv, "local_name", "") or dev.name))
        print(">> Lance :  .venv\\Scripts\\python.exe bpm_montre.py --address %s" % dev.address)
    else:
        print(">> Aucun appareil n'annonce le service 0x180D (Heart Rate).")
        print("   Sur la montre : glisse vers le bas > Fitness connecte > Connecter")
        print("   (ou Reglages > Connectivite > Partager la frequence cardiaque).")


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**kw) -> None:
    data = load_state()
    data.update(kw)
    try:
        STATE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


async def pick_device(hub: Hub, name_hint: str, last_address: str, timeout: float = 6.0):
    items = await scan_devices(timeout)
    if items:
        top = sorted(items, key=lambda it: -((getattr(it[1], "rssi", None) or -99)))[:7]
        desc = ", ".join(
            "%s%s(%s)" % (
                (getattr(a, "local_name", None) or d.name or "?"),
                "*" if (a is not None and _adv_has_hr(a)) else "",
                getattr(a, "rssi", "-"),
            )
            for d, a in top
        )
        log("scan %d appareils : %s" % (len(items), desc))
    best = None
    best_score = 0
    for dev, adv in items:
        name = ((getattr(adv, "local_name", None) or dev.name or "") or "")
        score = 0
        if last_address and dev.address.upper() == last_address.upper():
            score += 100
        if adv is not None and _adv_has_hr(adv):
            score += 50
        if name_hint and name_hint.lower() in name.lower():
            score += 40
        if score > best_score:
            best_score, best = score, dev
    if best is not None and best_score >= 40:
        return best
    if best is not None and items:
        # nothing convincing: report what was seen (diagnostic)
        names = ", ".join(sorted({(getattr(a, "local_name", None) or d.name or "?") for d, a in items}))[:220]
        hub.detail = "Vu : " + names
    return None


async def run_session(hub: Hub, device) -> None:
    disconnected = asyncio.Event()

    def on_disconnect(_client) -> None:
        disconnected.set()

    client = BleakClient(device, timeout=25.0, disconnected_callback=on_disconnect)
    try:
        await client.connect()
    except Exception as exc:  # noqa: BLE001
        hub.set_status("erreur", "Connection failed: %s" % exc)
        return

    try:
        chars = []
        try:
            for svc in client.services:
                for ch in svc.characteristics:
                    chars.append(ch)
        except Exception as exc:  # noqa: BLE001
            hub.set_status("erreur", "Cannot read GATT services: %s" % exc)
            return
        target = None
        try:
            target = client.services.get_characteristic(HR_CHR)
        except Exception:  # noqa: BLE001
            target = None
        if target is None:
            target = next((c for c in chars if str(c.uuid).lower().startswith("00002a37")), None)
        if target is None:
            hub.set_status("erreur", "No Heart Rate service on this device")
            return

        name = device.name or (device.address or "montre")
        hub.set_device(name, device.address)
        save_state(last_address=device.address, last_name=name)

        def on_hr(_char, data: bytearray) -> None:
            bpm, rr, contact = parse_hr(bytes(data), DEBUG)
            if bpm:
                hub.push(bpm, rr, contact)
                return
            # frame received but unusable: log it (useful when "connected but silent")
            on_hr.last_log = getattr(on_hr, "last_log", 0.0)
            if time.time() - on_hr.last_log > 5:
                on_hr.last_log = time.time()
                log("trame sans BPM : %s (capteur en contact: %s)" % (bytes(data).hex(" "), contact))

        hub.reconnect_requested = False
        try:
            await client.start_notify(target.uuid, on_hr)
        except Exception as exc:  # noqa: BLE001
            log("notification refusee (%s) - tentative d'appairage" % exc)
            try:
                await client.pair()
                await client.start_notify(target.uuid, on_hr)
            except Exception as exc2:  # noqa: BLE001
                hub.set_status("erreur",
                               "Notification refusee : %s. Appaire la montre dans Windows > Bluetooth." % exc2)
                return
        hub.set_status("connecte", "Streaming")
        log("connecte a %s (%s)" % (name, device.address))

        # Escalation: if nothing arrives, try Windows pairing (the watch often
        # requires encryption, otherwise notifications are ignored).
        t_start = time.time()
        rearmed = False
        silent_reported = False
        while not disconnected.is_set() and not hub.reconnect_requested:
            await asyncio.sleep(0.5)
            since = time.time() - max(t_start, hub.last_sample_ts)
            if not rearmed and since > 8:
                rearmed = True
                log("aucune mesure apres 8 s - appairage puis re-abonnement")
                hub.set_status("silence", "No readings: pairing the watch...")
                try:
                    ok = await asyncio.wait_for(client.pair(), 20)
                    log("appairage: %s" % ok)
                except Exception as exc:  # noqa: BLE001
                    log("appairage impossible : %s" % exc)
                try:
                    await client.stop_notify(target.uuid)
                except Exception:  # noqa: BLE001
                    pass
                try:
                    await client.start_notify(target.uuid, on_hr)
                    t_start = time.time()
                except Exception as exc:  # noqa: BLE001
                    log("re-abonnement impossible : %s" % exc)
            silence = since > 25
            if silence and not silent_reported:
                silent_reported = True
                hub.set_status(
                    "silence",
                    "Connecte mais aucune mesure - accepte la demande sur la montre, "
                    "ou lance un exercice pour activer le capteur",
                )
            elif not silence and silent_reported:
                silent_reported = False
                hub.set_status("connecte", "Streaming")

        try:
            await client.stop_notify(target.uuid)
        except Exception:  # noqa: BLE001
            pass
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        hub.reconnect_requested = False


async def ble_worker(hub: Hub, name_hint: str, forced_address: str | None) -> None:
    if BleakScanner is None:
        raise SystemExit("BLE mode requires bleak: pip install bleak")
    state = load_state()
    last_address = forced_address or state.get("last_address", "")
    hub.set_status("recherche", "Searching for the watch...")
    while True:
        try:
            device = await pick_device(hub, name_hint, last_address)
        except Exception as exc:  # noqa: BLE001
            hub.set_status("erreur", "Scan failed: %s (is Bluetooth on?)" % exc)
            await asyncio.sleep(5)
            continue
        if device is None:
            hub.set_status(
                "absent",
                "Watch not found. On the watch: quick settings > Connected fitness > Connect",
            )
            await asyncio.sleep(2)
            continue
        last_address = device.address
        await run_session(hub, device)
        await asyncio.sleep(2)
        hub.set_status("recherche", "Searching for the watch...")


# --------------------------------------------------------------------------
# HTTP server (page + SSE stream)
# --------------------------------------------------------------------------
def make_handler(hub: Hub):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        server_version = "BPMWatch/1.0"

        def log_message(self, fmt, *args):  # silence
            return

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                try:
                    html = (BASE / "ui.html").read_bytes()
                except OSError:
                    self._send(500, b"ui.html missing", "text/plain; charset=utf-8")
                    return
                self._send(200, html, "text/html; charset=utf-8")
            elif path == "/api/snapshot":
                self._send(200, json.dumps(hub.snapshot()).encode(), "application/json")
            elif path == "/api/session.csv":
                self._send(200, hub.csv_text().encode("utf-8"),
                           "text/csv; charset=utf-8")
            elif path == "/events":
                self._stream()
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self):  # noqa: N802
            if self.path.split("?")[0] == "/api/reconnect":
                hub.reconnect_requested = True
                hub.set_status("reconnexion", "Reconnect requested")
                self._send(200, b'{"ok":true}', "application/json")
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8")

        def _stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            q = hub.subscribe()
            try:
                self.wfile.write(("data: %s\n\n" % hub.hello()).encode("utf-8"))
                self.wfile.flush()
                last_ping = time.time()
                while True:
                    try:
                        payload = q.get(timeout=2.0)
                        self.wfile.write(("data: %s\n\n" % payload).encode("utf-8"))
                    except queue.Empty:
                        if time.time() - last_ping > 12:
                            self.wfile.write(b": ping\n\n")
                            last_ping = time.time()
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.unsubscribe(q)

    return Handler


def start_http(hub: Hub, port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    class Server(ThreadingHTTPServer):
        # on Windows, SO_REUSEADDR would let two servers bind the same port
        allow_reuse_address = False
        daemon_threads = True

    httpd = Server((host, port), make_handler(hub))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


# --------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description="Heart rate from a BLE sensor (or Pixel Watch) to a web UI")
    ap.add_argument("--scan", action="store_true", help="list BLE devices and exit")
    ap.add_argument("--debug", action="store_true", help="print raw notification frames")
    ap.add_argument("--name", default="pixel", help="name fragment of the watch (default: pixel)")
    ap.add_argument("--address", default=None, help="Bluetooth address of the watch")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--timeout", type=float, default=6.0, help="BLE scan duration")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    global DEBUG
    DEBUG = args.debug

    if BleakScanner is None:
        raise SystemExit("BLE mode requires bleak: pip install bleak (relay mode only needs websockets)")

    if args.scan:
        asyncio.run(cmd_scan(args.timeout))
        return

    hub = Hub()
    try:
        start_http(hub, args.port)
    except OSError as exc:
        log("port %d deja utilise (un serveur tourne deja) : %s" % (args.port, exc))
        return
    log("interface : http://127.0.0.1:%d" % args.port)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:%d/" % args.port)).start()

    try:
        asyncio.run(ble_worker(hub, args.name, args.address))
    except KeyboardInterrupt:
        log("arret")
    except Exception:  # noqa: BLE001
        log(traceback.format_exc())
        sys.exit(1)


DEBUG = False

if __name__ == "__main__":
    main()
