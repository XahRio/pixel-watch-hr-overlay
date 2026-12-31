#!/usr/bin/env python3
"""Fake watch: publish test heart-rate values to a relay (or direct_server).

    python fake_watch.py ws://192.168.1.100:8790/ws/default
    python fake_watch.py ws://127.0.0.1:8790/ws/default
"""
import asyncio
import json
import random
import sys

from websockets.asyncio.client import connect


async def main(url: str) -> None:
    async with connect(url) as ws:
        bpm = 72
        while True:
            bpm = max(55, min(160, bpm + random.randint(-3, 4)))
            await ws.send(json.dumps({"heartRate": bpm}))
            print("sent", bpm, flush=True)
            await asyncio.sleep(1)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "ws://127.0.0.1:8790/ws/default"
    try:
        asyncio.run(main(target))
    except KeyboardInterrupt:
        pass
