#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Direct mode: the watch connects straight to this PC over the local network.

Use this when the watch and the PC are on the same subnet.
The watch (HeartSoos app) opens a WebSocket to this PC and sends
{"heartRate": 72}. This script feeds the shared Hub and serves the web UI
and the overlay data on http://127.0.0.1:8787.

    python direct_server.py                 # listens on 0.0.0.0:8790
    python direct_server.py --ws-port 8790 --port 8787
"""
from __future__ import annotations

import argparse
import asyncio
import json
import socket

import hr_server as m


def lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "<this-pc-ip>"


async def main() -> None:
    ap = argparse.ArgumentParser(description="Direct WebSocket receiver for the watch")
    ap.add_argument("--port", type=int, default=8787, help="web UI port")
    ap.add_argument("--ws-port", type=int, default=8790, help="WebSocket listen port")
    args = ap.parse_args()

    hub = m.Hub()
    m.start_http(hub, args.port, host="0.0.0.0")
    m.log("web UI     : http://127.0.0.1:%d (LAN: http://%s:%d)" % (args.port, lan_ip(), args.port))

    from websockets.asyncio.server import serve

    async def handler(ws):
        peer = ws.remote_address[0] if ws.remote_address else "?"
        m.log("watch connected from %s" % peer)
        hub.set_device("Pixel Watch 3 (Wi-Fi)", peer)
        hub.set_status("connecte", "Wi-Fi link active")
        n = 0
        try:
            async for message in ws:
                try:
                    data = json.loads(message)
                except ValueError:
                    m.log("raw message: %r" % message)
                    continue
                bpm = data.get("heartRate") or data.get("heartrate") or data.get("bpm")
                if not bpm:
                    m.log("unknown message: %r" % message)
                    continue
                n += 1
                hub.push(int(bpm), [], True)
        except Exception as exc:  # noqa: BLE001
            m.log("websocket: %s" % exc)
        finally:
            m.log("watch disconnected (%d readings)" % n)
            hub.set_status("absent", "Watch disconnected - start the stream again on the watch")

    async with serve(handler, "0.0.0.0", args.ws_port):
        m.log("websocket  : ws://0.0.0.0:%d  (URL to type on the watch: ws://%s:%d/ws/default)"
              % (args.ws_port, lan_ip(), args.ws_port))
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
