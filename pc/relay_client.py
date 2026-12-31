#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Relay client: the watch publishes to a relay host, this PC listens.

    watch (HeartSoos) --ws--> relay:8790/ws/... --relay--> this PC --> UI + overlay

Nothing to open on the router, no inbound connection to the PC.
The relay URL comes from config.json (same folder) or --relay.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import hr_server as m

BASE = Path(__file__).resolve().parent
CONF = BASE / "config.json"
FALLBACK = "ws://192.168.1.100:8790/listen"


def relay_url(cli_value: str | None) -> str:
    if cli_value:
        return cli_value
    try:
        return json.loads(CONF.read_text(encoding="utf-8"))["relay_url"]
    except Exception:  # noqa: BLE001
        return FALLBACK


async def main() -> None:
    ap = argparse.ArgumentParser(description="Listen to a heart-rate relay")
    ap.add_argument("--port", type=int, default=8787, help="local web UI port")
    ap.add_argument("--host", default="127.0.0.1", help="local web UI bind address")
    ap.add_argument("--relay", default=None, help="relay URL (overrides config.json)")
    args = ap.parse_args()

    url = relay_url(args.relay)
    hub = m.Hub()
    hub.set_status("recherche", "Connecting to relay %s..." % url)
    hub.set_device("Relay", url)
    m.start_http(hub, args.port, host=args.host)
    m.log("web UI: http://127.0.0.1:%d" % args.port)

    from websockets.asyncio.client import connect

    while True:
        try:
            async with connect(url, ping_interval=20, ping_timeout=20) as ws:
                m.log("connected to relay: %s" % url)
                hub.set_status("connecte", "Relay connected - waiting for the watch")
                async for message in ws:
                    try:
                        data = json.loads(message)
                    except ValueError:
                        continue
                    bpm = data.get("heartRate") or data.get("heartrate") or data.get("bpm")
                    if not bpm:
                        m.log("relay: %r" % (message[:120],))
                        continue
                    hub.push(int(bpm), [], True)
        except Exception as exc:  # noqa: BLE001
            m.log("relay unreachable: %s" % exc)
            hub.set_status("erreur", "Relay unreachable - retrying in 5 s")
        await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
