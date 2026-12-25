#!/usr/bin/env python3
"""Receiver CPU benchmark — measures marginal cost per simulated receiver.

Run inside Docker only (host stays untouched), e.g.:
    docker build --target server-test -t websdr-server-test .
    docker run --rm -v "$PWD/scripts:/bench:ro" websdr-server-test \
        python3 /bench/benchmark_receivers.py

For each receiver count it spawns that many simulated-source sessions
(pycsdr FFT+audio chains included), lets them run, and reports process
CPU time (all threads) + peak RSS. Simulated IQ is synthetic — absolute
numbers include the generator, so read the *marginal* cost per added
receiver, not the intercept. Real-hardware rates (RTL-SDR DMA-paced)
will differ; this harness exists to catch scaling surprises early
(thread-per-block overhead, hub fan-out cost) on whatever box runs it
(NUC now, Pi later) — run it on the target hardware for target numbers.
"""

from __future__ import annotations

import argparse
import asyncio
import resource
import time

from openwebrx_plus.config import Settings
from openwebrx_plus.sessions import create_session, destroy_session, init_default_sessions


async def _measure(
    n_receivers: int, sample_rate: int, seconds: float, source: str, fixture: str
) -> tuple[float, float, float]:
    ids: list[str] = []
    # Realtime-paced sources: this measures CPU cost at wall-clock rates
    # (unpaced sources would just saturate every core with one receiver
    # and tell us throughput, not per-receiver cost).
    if source == "file":
        kwargs: dict[str, object] = {"file_path": fixture, "realtime": True}
    else:
        kwargs = {"signal_set": "ham_band", "realtime": True, "sample_rate": sample_rate}
    try:
        for i in range(n_receivers):
            rid = f"bench-{i}"
            create_session(
                receiver_id=rid,
                center_freq=14_150_000,
                sample_rate=sample_rate,
                mode="USB",
                source_type=source,
                source_kwargs=kwargs,
            )
            ids.append(rid)
        # Sessions auto-start on subscribe/use; start explicitly and
        # subscribe so the broadcast path is live during measurement.
        from openwebrx_plus.sessions import get_session

        queues = []
        for rid in ids:
            sess = get_session(rid)
            if sess is not None:
                await sess.start()
                queues.append(sess.subscribe())
        # Warm-up: let chains reach steady state.
        await asyncio.sleep(1.0)
        cpu0 = time.process_time()
        wall0 = time.monotonic()
        await asyncio.sleep(seconds)
        cpu = time.process_time() - cpu0
        wall = time.monotonic() - wall0
        rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        return cpu, wall, rss_mb
    finally:
        for rid in ids:
            await destroy_session(rid)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts", default="1,2,4", help="receiver counts (comma-sep)")
    parser.add_argument("--source", choices=["file", "simulated"], default="file")
    parser.add_argument("--fixture", default="/app/server/fixtures/iq/hf_20m_evening.cf32")
    parser.add_argument("--rate", type=int, default=0, help="sample rate Hz (0 = source default)")
    parser.add_argument("--seconds", type=float, default=5.0, help="measure window per count")
    args = parser.parse_args()
    rate = args.rate or (250_000 if args.source == "file" else 2_400_000)

    init_default_sessions(Settings(tier="dev"))
    print(f"benchmark: source={args.source} rate={rate} Hz")
    print(f"{'receivers':>9} {'cpu_s':>8} {'wall_s':>7} {'cores':>6} {'rss_mb':>8} {'cpu/s/rx':>9}")
    prev: tuple[int, float] | None = None
    for n in (int(x) for x in args.counts.split(",") if x.strip()):
        cpu, wall, rss = await _measure(n, rate, args.seconds, args.source, args.fixture)
        marginal = ""
        if prev is not None and n != prev[0]:
            marginal = f"{(cpu - prev[1]) / wall / (n - prev[0]):.3f}"
        print(
            f"{n:>9} {cpu:>8.2f} {wall:>7.2f} {cpu / wall:>6.2f} {rss:>8.0f} "
            f"{cpu / wall / n:>9} {marginal}".rstrip()
        )
        prev = (n, cpu)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
