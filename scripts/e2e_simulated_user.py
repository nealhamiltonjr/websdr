#!/usr/bin/env python3
"""Simulated-user end-to-end check against a running stack (slice-81).

Exercises the operator journey end to end over the public API + WS:
health/catalogs → spawn parent → VFO tap → decoder attach → live
FFT/audio (with live FFT resize + Opus switch) → satellite passes +
jobs → audio-stage catalog → AI teacher status → settings
round-trip → cleanup. Run inside Docker against the live
container, e.g.:

    docker cp scripts/e2e_simulated_user.py <container>:/tmp/e2e.py
    docker compose exec -T openwebrx-plus python3 /tmp/e2e.py

Exit code 0 iff every step passes. A token can be supplied via
OWRX_E2E_TOKEN when auth is enabled on the target stack.
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
import time

import httpx
import websockets

BASE = os.environ.get("OWRX_BASE_URL", "http://127.0.0.1:8073")
TOKEN = os.environ.get("OWRX_E2E_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}

ISS_TLE1 = "1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927"
ISS_TLE2 = "2 25544  51.6416 247.4627 0006703  69.9862  25.2906 15.72125391563537"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}".rstrip(), flush=True)


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE, timeout=20, headers=HEADERS) as http:
        r = await http.get("/api/health")
        check("health", r.status_code == 200 and r.json().get("status") == "ok")

        r = await http.get("/api/decoders")
        check("decoders catalog = 18", r.status_code == 200 and len(r.json()) == 18,
              f"({len(r.json()) if r.status_code == 200 else r.status_code})")

        r = await http.get("/api/plugins")
        body = r.json() if r.status_code == 200 else {}
        check("plugins catalog + supervisor",
              r.status_code == 200 and body.get("plugin_api_version") == 1
              and "supervisor" in body and len(body.get("sources", [])) >= 12)

        r = await http.post("/api/receivers", json={
            "receiver_id": "rx-e2e-parent", "source_type": "simulated",
            "source_kwargs": {"signal_set": "ham_band", "realtime": True, "sample_rate": 2400000},
            "center_freq": 14150000, "sample_rate": 2400000, "mode": "USB"})
        check("spawn parent", r.status_code == 201, f"({r.status_code})")

        r = await http.post("/api/receivers", json={
            "receiver_id": "rx-e2e-child", "source_type": "vfo",
            "source_kwargs": {"parent_receiver_id": "rx-e2e-parent"},
            "center_freq": 14074000, "sample_rate": 12000, "mode": "USB"})
        check("spawn VFO tap @14.074MHz/12k", r.status_code == 201, f"({r.status_code})")

        r = await http.get("/api/hubs")
        hubs = {h["receiver_id"]: h for h in r.json().get("hubs", [])} if r.status_code == 200 else {}
        taps = hubs.get("rx-e2e-parent", {}).get("taps", [])
        check("hubs lists tap", any(t["receiver_id"] == "rx-e2e-child" for t in taps))

        r = await http.post("/api/receivers/rx-e2e-child/decoders", json={"name": "ft8"})
        check("attach FT8 decoder", r.status_code == 201, f"({r.status_code})")

        # Live WS: resize FFT + switch Opus, then collect frames.
        fft_lens: set[int] = set()
        opus_packets = 0
        saw_fft_2048 = False
        saw_opus_meta = False
        deadline = time.monotonic() + 6
        try:
            async with websockets.connect(f"{BASE.replace('http', 'ws', 1)}/ws/rx-e2e-child") as ws:
                await ws.send(json.dumps({"type": "control", "command": "setFFTParams",
                                           "value": {"fft_size": 2048}}))
                await ws.send(json.dumps({"type": "control", "command": "setAudioCodec",
                                           "value": "opus"}))
                while time.monotonic() < deadline:
                    try:
                        msg = await asyncio.wait_for(
                            ws.recv(), timeout=max(0.1, deadline - time.monotonic()))
                    except asyncio.TimeoutError:
                        break
                    if isinstance(msg, bytes) and msg[:4] == b"WRFO":
                        fft_lens.add(len(msg))
                        if len(msg) == 56 + 2048 * 2:
                            saw_fft_2048 = True
                    elif isinstance(msg, bytes) and msg[:4] == b"IDUA":
                        if struct.unpack_from("<I", msg, 16)[0] == 1:
                            opus_packets += 1
                    elif isinstance(msg, str):
                        try:
                            env = json.loads(msg)
                        except Exception:
                            continue
                        if env.get("type") == "metadata" and env.get("audioCodec") == "opus":
                            saw_opus_meta = True
        except Exception as exc:  # noqa: BLE001 — recorded as step failures below
            check("ws session", False, f"({type(exc).__name__}: {exc})")
        check("live FFT resize to 2048 bins", saw_fft_2048, f"(lens={sorted(fft_lens)})")
        check("live Opus audio frames", opus_packets > 0 and saw_opus_meta,
              f"({opus_packets} packets, meta_opus={saw_opus_meta})")

        r = await http.post("/api/satellites/passes", json={
            "tle1": ISS_TLE1, "tle2": ISS_TLE2, "lat": 51.5, "lon": -0.12,
            "hours": 48.0, "downlink_hz": 137620000, "name": "ISS (ZARYA)",
            "start_utc": "2008-09-20T00:00:00+00:00"})
        ok = r.status_code == 200 and bool(r.json().get("passes"))
        check("satellite passes", ok,
              f"(max_el={r.json()['passes'][0]['max_elevation_deg'] if ok else r.status_code})")

        # Slice-89/90 surfaces: audio-stage catalog, satellite job CRUD,
        # AI teacher status (shape-honest regardless of provider config).
        r = await http.get("/api/plugins")
        stage_names = [s.get("name") for s in r.json().get("audio_stages", [])] \
            if r.status_code == 200 else []
        check("audio-stage catalog", "spectral-subtraction" in stage_names,
              f"({stage_names})")

        job_id = ""
        r = await http.post("/api/satellites/jobs", json={
            "tle1": ISS_TLE1, "tle2": ISS_TLE2, "receiver_id": "rx-e2e-parent",
            "lat": 51.5, "lon": -0.12, "name": "ISS (ZARYA)", "downlink_hz": 137620000})
        if r.status_code == 201:
            job_id = r.json().get("id", "")
        r2 = await http.get("/api/satellites/jobs")
        listed = r2.status_code == 200 and any(
            j.get("id") == job_id for j in r2.json().get("jobs", []))
        r3 = await http.delete(f"/api/satellites/jobs/{job_id}") if job_id else None
        check("satellite job CRUD", bool(job_id) and listed
              and r3 is not None and r3.status_code == 204,
              f"(create={r.status_code} list={listed} del={r3.status_code if r3 else '-'})")

        r = await http.get("/api/ai/teacher/status")
        tbody = r.json() if r.status_code == 200 else {}
        check("AI teacher status",
              r.status_code == 200 and isinstance(tbody.get("enabled"), bool)
              and isinstance(tbody.get("examples"), int),
              f"(enabled={tbody.get('enabled')}, examples={tbody.get('examples')})")

        r = await http.get("/api/sources/probe", params={"url": f"{BASE}/"})
        check("receiver probe detects openwebrx", r.status_code == 200
              and r.json().get("kind") == "openwebrx",
              f"(kind={r.json().get('kind') if r.status_code == 200 else r.status_code})")

        r = await http.get("/api/connections")
        cbody = r.json() if r.status_code == 200 else {}
        check("connections health endpoint", r.status_code == 200
              and any(x.get("receiver_id") == "rx-e2e-parent"
                      for x in cbody.get("receivers", []))
              and "link" in cbody,
              f"(receivers={len(cbody.get('receivers', []))})")

        r = await http.put("/api/settings", json={"display": {"theme": "light"}})
        r2 = await http.get("/api/settings")
        check("settings round-trip", r.status_code == 200
              and r2.json()["display"]["theme"] == "light")
        await http.post("/api/settings/reset")

        r = await http.delete("/api/receivers/rx-e2e-child/decoders/ft8")
        check("detach FT8", r.status_code == 204, f"({r.status_code})")
        r = await http.delete("/api/receivers/rx-e2e-child")
        check("delete child", r.status_code == 204, f"({r.status_code})")
        r = await http.delete("/api/receivers/rx-e2e-parent")
        check("delete parent", r.status_code == 204, f"({r.status_code})")

    passed = sum(1 for _n, ok, _d in results if ok)
    print(f"\n{passed}/{len(results)} steps passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
