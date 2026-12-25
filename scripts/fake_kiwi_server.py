#!/usr/bin/env python3
"""Standalone fake KiwiSDR server for local simulation (slice-104).

Speaks the real KiwiSDR SND protocol well enough for our client:
``GET /VER`` (HTTP), ``ws://host:port/ws/kiwi/<ts>/SND`` with
auth -> sample_rate/badp -> mod -> audio_init/audio_rate -> AR OK ->
binary IQ frames (4-byte header + interleaved int16 LE I/Q).

Tracks connection counts (total + max concurrent) and serves them at
``GET /__stats`` on the stats port, so container-to-container tests
can assert single-connection behavior without touching public servers.

Run directly or via docker-compose.sim.yml (service ``kiwi-sim``):

    python3 scripts/fake_kiwi_server.py [--port 8073] [--stats-port 8074]

Environment:
    KIWI_SIM_BADP   badp value to answer auth with (default "0";
                    "5" simulates the per-IP rate limit)
    KIWI_SIM_RATE   announced audio/IQ rate (default 12000)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import websockets

STATS: dict = {
    "connections": 0,
    "concurrent": 0,
    "max_concurrent": 0,
    "paths": [],
    "messages": [],
    "badp": os.environ.get("KIWI_SIM_BADP", "0"),
    "started_at": time.time(),
}
LOCK = threading.Lock()


def _bump(**kw: int) -> None:
    with LOCK:
        for k, v in kw.items():
            STATS[k] = STATS.get(k, 0) + v


class StatsHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:  # silence default logging
        pass

    def do_GET(self) -> None:
        if self.path == "/__stats":
            body = json.dumps(STATS).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/VER":
            ts = int(time.time() * 1000)
            body = json.dumps({"maj": 1, "min": 902, "ts": ts, "sp": 0}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


async def handle(ws: websockets.ServerConnection) -> None:
    path = ws.request.path if ws.request else ""
    with LOCK:
        STATS["connections"] += 1
        STATS["concurrent"] += 1
        STATS["max_concurrent"] = max(STATS["max_concurrent"], STATS["concurrent"])
        STATS["paths"].append(path)
    print(f"KIWI_SIM connect path={path} concurrent={STATS['concurrent']}", flush=True)
    pump: asyncio.Task[None] | None = None
    try:
        async for message in ws:
            if not isinstance(message, str):
                continue
            with LOCK:
                STATS["messages"].append(message)
            if message.startswith("SET auth "):
                await ws.send(b"MSG sample_rate=12000")
                await ws.send(b"MSG client_public_ip=127.0.0.1")
                await ws.send(f"MSG badp={STATS['badp']}".encode())
            elif message.startswith("SET mod="):
                await ws.send(b"MSG audio_init=0 audio_rate=12000")
            elif message.startswith("SET AR OK"):
                if pump is None:
                    pump = asyncio.create_task(_pump(ws))
    except Exception:
        pass
    finally:
        if pump is not None:
            pump.cancel()
        with LOCK:
            STATS["concurrent"] -= 1
        print(
            f"KIWI_SIM disconnect connections={STATS['connections']} "
            f"max_concurrent={STATS['max_concurrent']}",
            flush=True,
        )


async def _pump(ws: websockets.ServerConnection) -> None:
    seq = 0
    # Deterministic I/Q payload: constant (10000, -20000) int16 pairs.
    samples = np.empty(512 * 2, dtype=np.int16)
    samples[0::2] = 10000
    samples[1::2] = -20000
    payload = samples.tobytes()
    try:
        while True:
            header = struct.pack("<HH", seq & 0xFFFF, 0)
            await ws.send(header + payload)
            seq += 1
            await asyncio.sleep(0.005)
    except Exception:
        return


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8073)
    parser.add_argument("--stats-port", type=int, default=8074)
    args = parser.parse_args()

    threading.Thread(
        target=lambda: ThreadingHTTPServer(("0.0.0.0", args.stats_port), StatsHandler).serve_forever(),
        daemon=True,
    ).start()
    async with websockets.serve(handle, "0.0.0.0", args.port):
        print(f"KIWI_SIM listening ws=:{args.port} stats=:{args.stats_port}", flush=True)
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    asyncio.run(main())
