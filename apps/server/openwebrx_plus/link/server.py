"""OWRX-Link capture server (slice-106 v1; multi-slice slice-108).

Exposes one IqHub capture over TCP using the wire format in
``link/protocol.py`` (docs/owrx-link-design.md). Slice subscriptions
(``subscribe=<id>:<centre_hz>:<rate>``) get server-side DDC chains,
so one connection multiplexes many slices; slice 0 defaults to the
whole capture for back-compat. Raw-int16 codec, first client controls
the capture, per-client bounded outbound queue with Dropped signaling.

All lifecycle events are structlog lines, so they land in the debug
flight recorder (connections are debuggable like everything else).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import structlog

from ..sources.wideband import HubChunk, IqHub, VfoChain
from . import protocol as P

log = structlog.get_logger(__name__)

# Negotiated-version constants for Hello compatibility checks.
LINK_PROTO_MIN = 1
LINK_PROTO_MAX = 1


@dataclass
class _SliceState:
    """One subscribed slice on a link client (slice-108, M3)."""

    slice_id: int
    centre_hz: int
    rate: int
    epoch: int = 0
    chain: VfoChain | None = None  # None = whole-capture passthrough
    block_samples: int = 8192
    pending: list[np.ndarray] = field(default_factory=list)
    pending_n: int = 0
    block_index: int = 0  # passthrough: hub sample index of next block
    block_time_ns: int = 0
    emitted: int = 0  # chain slices: per-slice emitted sample counter
    pending_drop: tuple[int, int] | None = None  # (first_index, count)
    resume_index: int = -1  # passthrough resume point (-1 = live only)
    seeded: bool = False


@dataclass
class _ClientState:
    writer: asyncio.StreamWriter
    name: str = "unknown"
    control: bool = False
    streaming: bool = False
    queue: asyncio.Queue[tuple[bytes, int, int, int]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=64)
    )  # (frame_bytes, first_index, n_samples, slice_id)
    slices: dict[int, _SliceState] = field(default_factory=dict)
    pump_task: asyncio.Task[None] | None = None
    sender_task: asyncio.Task[None] | None = None
    status_task: asyncio.Task[None] | None = None
    dropped_samples: int = 0
    dropped_events: int = 0
    sent_bytes: int = 0
    quality: str = "bits:16"
    coding: str = "raw"
    connected_at: float = field(default_factory=time.monotonic)


class LinkServer:
    """Serves one hub capture to link clients (see module docstring)."""

    def __init__(
        self,
        hub_getter: Callable[[], IqHub | None],
        session_starter: Callable[[], Awaitable[None]] | None = None,
        host: str = "0.0.0.0",
        port: int = 5556,
        token: str | None = None,
        buffer_seconds: float = 5.0,
        max_clients: int = 0,
        max_slices_per_client: int = 8,
    ) -> None:
        self._hub_getter = hub_getter
        self._session_starter = session_starter
        self.host = host
        self.port = port
        self._token = token
        self._buffer_seconds = buffer_seconds
        self._max_clients = max_clients
        self._max_slices = max_slices_per_client
        self._server: asyncio.AbstractServer | None = None
        self._clients: list[_ClientState] = []
        self._serve_task: asyncio.Task[None] | None = None

    # -- lifecycle -------------------------------------------------------

    async def start(self) -> int:
        """Bind and serve in the background; returns the bound port."""
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        log.info("owrx-link listening", host=self.host, port=self.port, auth=bool(self._token))
        return self.port

    async def run(self) -> None:
        """Blocking serve loop (app startup task)."""
        await self.start()
        assert self._server is not None
        await self._server.serve_forever()

    async def stop(self) -> None:
        for client in list(self._clients):
            with contextlib.suppress(Exception):
                client.writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def clients_snapshot(self) -> list[dict[str, Any]]:
        """Telemetry for GET /api/connections (slice-107)."""
        now = time.monotonic()
        return [
            {
                "name": c.name,
                "control": c.control,
                "streaming": c.streaming,
                "connected_s": round(now - c.connected_at, 1),
                "dropped_samples": c.dropped_samples,
                "dropped_events": c.dropped_events,
                "sent_bytes": c.sent_bytes,
                "queued_frames": c.queue.qsize(),
                "slices": sorted(c.slices),
            }
            for c in self._clients
        ]

    # -- connection handling ----------------------------------------------

    async def _ensure_hub(self) -> IqHub | None:
        hub = self._hub_getter()
        if hub is None and self._session_starter is not None:
            await self._session_starter()
            hub = self._hub_getter()
        return hub

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        client = _ClientState(writer=writer)
        try:
            msg_type, _flags, payload = await P.read_frame(reader)
        except (asyncio.IncompleteReadError, ValueError, TimeoutError):
            writer.close()
            return
        if msg_type != P.MSG_HELLO:
            await self._notice(writer, "error", "expected Hello as first message")
            writer.close()
            return
        hello = P.decode_text(payload)
        proto_min = int(hello.get("proto_min", "1") or "1")
        proto_max = int(hello.get("proto_max", "1") or "1")
        if proto_min > LINK_PROTO_MAX or proto_max < LINK_PROTO_MIN:
            await self._notice(writer, "error", "incompatible OWRX-Link version")
            writer.close()
            return
        if self._token and hello.get("auth") != self._token:
            log.warning("owrx-link auth refused", name=hello.get("name", "?"))
            await self._notice(writer, "error", "unauthorized")
            writer.close()
            return
        client.name = (hello.get("name") or "unknown")[:64]
        if self._max_clients > 0 and len(self._clients) >= self._max_clients:
            log.warning("owrx-link refused: max clients reached", name=client.name)
            await self._notice(
                writer, "error", f"this server already has its {self._max_clients} clients"
            )
            writer.close()
            return
        client.control = not any(c.control for c in self._clients)
        self._clients.append(client)
        log.info(
            "owrx-link client connected",
            name=client.name,
            control=client.control,
            clients=len(self._clients),
        )
        try:
            hub = await self._ensure_hub()
            if hub is None:
                await self._notice(writer, "error", "capture not available")
                return
            rate = int(hub.sample_rate)
            block_samples = self._block_samples(rate)
            max_queue = max(8, int(self._buffer_seconds * rate / block_samples))
            client.queue = asyncio.Queue(maxsize=max_queue)
            achievable = []
            r = rate
            while r >= 8000:
                achievable.append(str(r))
                r >>= 1
            await self._send_frame(
                client,
                P.MSG_INFO,
                P.encode_text(
                    {
                        "protocol": LINK_PROTO_MAX,
                        "server": "OpenWebRX+ link/1",
                        "device": getattr(hub.source.info, "label", "capture"),
                        "kind": "owrx-link",
                        "rates": ",".join(achievable),
                        "min_hz": hub.center_freq - rate // 2,
                        "max_hz": hub.center_freq + rate // 2,
                        "buffer_seconds": self._buffer_seconds,
                    }
                ),
            )
            # Default whole-capture slice 0 (v1 back-compat); additional
            # slices arrive via Set subscribe=<id>:<centre>:<rate> (M3).
            client.slices[0] = _SliceState(
                slice_id=0,
                centre_hz=int(hub.center_freq),
                rate=rate,
                block_samples=block_samples,
            )
            await self._send_state(client, hub, client.slices[0])
            client.sender_task = asyncio.create_task(self._sender_loop(client))
            client.status_task = asyncio.create_task(self._status_loop(client, hub))
            await self._reader_loop(client, reader, hub)
        finally:
            self._cleanup_client(client)

    def _block_samples(self, rate: int) -> int:
        # Smallest power of two covering >= 10 ms (OpenShannon rule).
        n = 256
        while n * 1000 < rate * 10 and n < 262144:
            n *= 2
        return n

    async def _send_state(
        self, client: _ClientState, hub: IqHub, sl: _SliceState
    ) -> None:
        await self._send_frame(
            client,
            P.MSG_STATE,
            P.encode_text(
                {
                    "epoch": sl.epoch,
                    "slice": sl.slice_id,
                    "centre_hz": sl.centre_hz,
                    "rate": sl.rate,
                    "control": 1 if client.control else 0,
                    "quality": client.quality,
                    "coding": client.coding,
                    "block_samples": sl.block_samples,
                }
            ),
        )

    async def _subscribe_slice(
        self,
        client: _ClientState,
        hub: IqHub,
        slice_id: int,
        centre_hz: int,
        rate: int,
        resume_index: int = -1,
    ) -> None:
        """Create/replace one slice subscription (M3/M4)."""
        if slice_id not in client.slices and len(client.slices) >= self._max_slices:
            await self._send_frame(
                client,
                P.MSG_NOTICE,
                P.encode_text(
                    {
                        "level": "warning",
                        "text": f"slice {slice_id} rejected: max {self._max_slices} slices per client",
                    }
                ),
            )
            return
        old = client.slices.pop(slice_id, None)
        epoch = (old.epoch + 1) if old is not None else 0
        if old is not None and old.chain is not None:
            old.chain.stop()
        chain: VfoChain | None = None
        if centre_hz != int(hub.center_freq) or rate != int(hub.sample_rate):
            try:
                chain = VfoChain(
                    input_rate=int(hub.sample_rate),
                    output_rate=rate,
                    offset_hz=float(centre_hz - int(hub.center_freq)),
                    frame_samples=self._block_samples(rate),
                )
            except ValueError as exc:
                await self._send_frame(
                    client,
                    P.MSG_NOTICE,
                    P.encode_text(
                        {
                            "level": "warning",
                            "text": f"slice {slice_id} rejected: {exc}",
                        }
                    ),
                )
                if old is not None:
                    client.slices[slice_id] = old
                return
            if resume_index >= 0:
                await self._send_frame(
                    client,
                    P.MSG_NOTICE,
                    P.encode_text(
                        {
                            "level": "warning",
                            "text": f"slice {slice_id}: resume unsupported for DDC slices in link v1; starting live",
                        }
                    ),
                )
                resume_index = -1
        sl = _SliceState(
            slice_id=slice_id,
            centre_hz=centre_hz,
            rate=rate,
            epoch=epoch,
            chain=chain,
            block_samples=self._block_samples(rate),
            resume_index=resume_index,
        )
        client.slices[slice_id] = sl
        log.info(
            "owrx-link slice subscribed",
            name=client.name,
            slice=slice_id,
            centre_hz=centre_hz,
            rate=rate,
            epoch=epoch,
        )
        await self._send_state(client, hub, sl)

    def _unsubscribe_slice(self, client: _ClientState, slice_id: int) -> None:
        sl = client.slices.pop(slice_id, None)
        if sl is not None and sl.chain is not None:
            sl.chain.stop()
        log.info("owrx-link slice unsubscribed", name=client.name, slice=slice_id)

    async def _send_frame(
        self, client: _ClientState, msg_type: int, payload: bytes
    ) -> None:
        client.writer.write(P.encode_frame(msg_type, payload, 0))
        await client.writer.drain()

    async def _notice(
        self, writer: asyncio.StreamWriter, level: str, text: str
    ) -> None:
        with contextlib.suppress(Exception):
            writer.write(
                P.encode_frame(P.MSG_NOTICE, P.encode_text({"level": level, "text": text}), 0)
            )
            await writer.drain()

    async def _reader_loop(
        self,
        client: _ClientState,
        reader: asyncio.StreamReader,
        hub: IqHub,
    ) -> None:
        while True:
            try:
                msg_type, _flags, payload = await P.read_frame(reader)
            except (asyncio.IncompleteReadError, ValueError):
                return
            if msg_type == P.MSG_PING:
                await self._send_frame(client, P.MSG_PONG, payload)
            elif msg_type == P.MSG_SET:
                sets = P.decode_text(payload)
                if "name" in sets:
                    client.name = sets["name"][:64]
                # Slice subscriptions (M3): subscribe=<id>:<centre_hz>:<rate>
                # lines may repeat within one Set payload, so scan raw lines
                # rather than the collapsed dict.
                for line in payload.decode("utf-8", "replace").splitlines():
                    if line.startswith("subscribe="):
                        parts = line[len("subscribe=") :].split(":")
                        try:
                            sid_i, centre_i, rate_i = (int(p) for p in parts[:3])
                            resume_i = int(parts[3]) if len(parts) > 3 else -1
                        except ValueError:
                            await self._send_frame(
                                client,
                                P.MSG_NOTICE,
                                P.encode_text(
                                    {"level": "warning", "text": f"bad subscribe spec: {line}"}
                                ),
                            )
                            continue
                        await self._subscribe_slice(
                            client, hub, sid_i, centre_i, rate_i, resume_i
                        )
                    elif line.startswith("unsubscribe="):
                        try:
                            self._unsubscribe_slice(client, int(line[len("unsubscribe=") :]))
                        except ValueError:
                            continue
                # Quality/coding (M4): per-client stream shaping, applied
                # to slices created from now on (and live for existing ones).
                if "quality" in sets:
                    q = sets["quality"].strip().lower()
                    ok = False
                    try:
                        if q.startswith("floor:"):
                            ok = -6.0 <= float(q[6:]) <= 40.0
                        elif q.startswith("bits:"):
                            ok = 4 <= int(q[5:]) <= 24
                    except ValueError:
                        ok = False
                    if ok:
                        client.quality = q
                        log.info("owrx-link quality set", name=client.name, quality=q)
                    else:
                        await self._send_frame(
                            client,
                            P.MSG_NOTICE,
                            P.encode_text(
                                {"level": "warning", "text": f"bad quality value: {q}"}
                            ),
                        )
                if "coding" in sets:
                    c = sets["coding"].strip().lower()
                    if c in ("raw", "auto", "samples", "transform"):
                        client.coding = c
                        log.info("owrx-link coding set", name=client.name, coding=c)
                    else:
                        await self._send_frame(
                            client,
                            P.MSG_NOTICE,
                            P.encode_text(
                                {"level": "warning", "text": f"bad coding value: {c}"}
                            ),
                        )
                ignored = [k for k in ("centre_hz", "rate") if k in sets]
                if ignored:
                    await self._send_frame(
                        client,
                        P.MSG_NOTICE,
                        P.encode_text(
                            {
                                "level": "warning",
                                "text": (
                                    "capture settings are fixed by the server in link v1; "
                                    f"ignoring: {', '.join(ignored)}"
                                ),
                            }
                        ),
                    )
                if sets.get("streaming") == "1" and not client.streaming:
                    client.streaming = True
                    client.pump_task = asyncio.create_task(self._pump(client, hub))
                    log.info("owrx-link streaming started", name=client.name)
                elif sets.get("streaming") == "0" and client.streaming:
                    client.streaming = False
                    if client.pump_task is not None:
                        client.pump_task.cancel()
                        client.pump_task = None
                    log.info("owrx-link streaming stopped", name=client.name)

    async def _pump(self, client: _ClientState, hub: IqHub) -> None:
        """Fan hub envelopes out to the client's subscribed slices (M3).

        Passthrough slices (chain=None) reblock whole-capture samples;
        DDC slices feed their VfoChain per envelope and emit drained
        frames. Drop accounting is per-slice (Dropped frames carry the
        slice id); the outbound queue is shared per client.
        """

        def emit(sl: _SliceState, block: np.ndarray, index: int, time_ns: int) -> None:
            flags = 0
            # Make room first; evictions accumulate into the evicted
            # slice's pending_drop and are reported before its next block.
            while client.queue.full():
                _old, old_index, old_n, old_slice = client.queue.get_nowait()
                if old_n:
                    client.dropped_samples += old_n
                    client.dropped_events += 1
                    victim = client.slices.get(old_slice)
                    if victim is not None:
                        if victim.pending_drop is None:
                            victim.pending_drop = (old_index, old_n)
                        elif victim.pending_drop[0] + victim.pending_drop[1] == old_index:
                            victim.pending_drop = (
                                victim.pending_drop[0],
                                victim.pending_drop[1] + old_n,
                            )
                    log.debug(
                        "owrx-link queue drop",
                        name=client.name,
                        slice=old_slice,
                        dropped_samples=old_n,
                    )
            if sl.pending_drop is not None:
                client.queue.put_nowait(
                    (
                        P.encode_dropped(
                            first_index=sl.pending_drop[0],
                            count=sl.pending_drop[1],
                            epoch=sl.epoch,
                            slice_id=sl.slice_id,
                        ),
                        sl.pending_drop[0],
                        0,
                        sl.slice_id,
                    )
                )
                sl.pending_drop = None
                flags |= P.FLAG_GAP_BEFORE
            step, codec = _quantize(client, block)
            if codec is None:  # auto: encode both, ship the smaller
                f1 = P.encode_iq_block(
                    index=index, time_ns=time_ns, epoch=sl.epoch,
                    slice_id=sl.slice_id, samples=block, flags=flags,
                    codec=P.CODEC_SAMPLES_RICE, step=step,
                )
                try:
                    f2 = P.encode_iq_block(
                        index=index, time_ns=time_ns, epoch=sl.epoch,
                        slice_id=sl.slice_id, samples=block, flags=flags,
                        codec=P.CODEC_TRANSFORM, step=step,
                    )
                    frame = f2 if len(f2) < len(f1) else f1
                except ValueError:
                    frame = f1
            else:
                frame = P.encode_iq_block(
                    index=index,
                    time_ns=time_ns,
                    epoch=sl.epoch,
                    slice_id=sl.slice_id,
                    samples=block,
                    flags=flags,
                    codec=codec,
                    step=step,
                )
            client.queue.put_nowait((frame, index, int(block.size), sl.slice_id))

        def _quantize(client: _ClientState, block: np.ndarray) -> tuple[float, int | None]:
            """(step, codec) for one block; codec None = auto-select."""
            q = client.quality
            if q.startswith("floor:"):
                n_db = float(q[6:])
                power = float(np.mean(np.abs(block.astype(np.complex128)) ** 2)) if block.size else 0.0
                sigma = (power / 2.0) ** 0.5  # per-component std
                step = sigma * (10.0 ** (-n_db / 20.0)) if sigma > 0 else 1.0 / 32768.0
            else:  # bits:N
                step = 2.0 ** (1 - int(q[5:]))
            coding = client.coding
            if coding == "raw":
                return step, P.CODEC_RAW_INT16
            if coding == "samples":
                return step, P.CODEC_SAMPLES_RICE
            if coding == "transform":
                return step, P.CODEC_TRANSFORM
            return step, None  # auto

        def process_env(env: HubChunk, only_slice: int | None = None) -> None:
            for sl in list(client.slices.values()):
                if only_slice is not None and sl.slice_id != only_slice:
                    continue
                if sl.chain is None:
                    if sl.pending_n == 0:
                        sl.block_index = env.index
                        sl.block_time_ns = env.time_ns
                    sl.pending.append(env.samples)
                    sl.pending_n += int(env.samples.size)
                    while sl.pending_n >= sl.block_samples:
                        joined = (
                            sl.pending[0]
                            if len(sl.pending) == 1
                            else np.concatenate(sl.pending)
                        )
                        emit(
                            sl,
                            joined[: sl.block_samples],
                            sl.block_index,
                            sl.block_time_ns,
                        )
                        rest = joined[sl.block_samples :]
                        sl.pending = [rest] if rest.size else []
                        sl.pending_n = int(rest.size)
                        sl.block_index += sl.block_samples
                        if sl.pending_n:
                            sl.block_time_ns = env.time_ns
                            sl.block_index = env.index + (
                                int(env.samples.size) - sl.pending_n
                            )
                else:
                    sl.chain.feed(
                        np.ascontiguousarray(env.samples, dtype=np.complex64).tobytes()
                    )
                    for frame in sl.chain.drain():
                        emit(sl, frame, sl.emitted, env.time_ns)
                        sl.emitted += int(frame.size)

        def seed_slice(sl: _SliceState, bound_index: int) -> None:
            """Replay hub-cache tail (< bound_index) into one passthrough slice."""
            if sl.chain is not None or sl.resume_index < 0 or sl.seeded:
                return
            sl.seeded = True
            cached = [c for c in hub.cached_since(sl.resume_index) if c.index < bound_index]
            first_index = cached[0].index if cached else bound_index
            if first_index > sl.resume_index:
                gap = int(first_index - sl.resume_index)
                sl.pending_drop = (sl.resume_index, gap)
                client.dropped_samples += gap
                client.dropped_events += 1
            log.info(
                "owrx-link resume seeding",
                name=client.name,
                slice=sl.slice_id,
                from_index=sl.resume_index,
                replayed=len(cached),
            )
            for cenv in cached:
                process_env(cenv, only_slice=sl.slice_id)

        try:
            stream = hub.stream()
            # Subscribe first (first anext), then seed passthrough slices
            # with resume requests from cache strictly below the live edge.
            first_env = await stream.__anext__()
            for sl in list(client.slices.values()):
                seed_slice(sl, first_env.index)
            process_env(first_env)
            async for env in stream:
                for sl in list(client.slices.values()):
                    seed_slice(sl, env.index)
                process_env(env)
        except StopAsyncIteration:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("owrx-link pump error", name=client.name)
        finally:
            for sl in client.slices.values():
                if sl.chain is not None:
                    sl.chain.stop()

    async def _sender_loop(self, client: _ClientState) -> None:
        try:
            while True:
                frame, _index, _n, _slice = await client.queue.get()
                client.writer.write(frame)
                await client.writer.drain()
                client.sent_bytes += len(frame)
        except (asyncio.CancelledError, ConnectionError, OSError):
            return

    async def _status_loop(self, client: _ClientState, hub: IqHub) -> None:
        try:
            while True:
                await asyncio.sleep(1.0)
                rate = int(hub.sample_rate) or 1
                block_ms = 1000.0 * self._block_samples(rate) / rate
                await self._send_frame(
                    client,
                    P.MSG_STATUS,
                    P.encode_text(
                        {
                            "time_ns": time.time_ns(),
                            "clients": len(self._clients),
                            "queue_ms": round(client.queue.qsize() * block_ms, 1),
                            "queue_dropped": client.dropped_samples,
                            "queue_drop_events": client.dropped_events,
                            "radio_lost": hub.dropped_chunks,
                            "bits_per_sample": 16,
                            "sent_bps": client.sent_bytes * 8,
                            "clock_synced": 1,
                            "slices": len(client.slices),
                        }
                    ),
                )
        except (asyncio.CancelledError, ConnectionError, OSError):
            return

    def _cleanup_client(self, client: _ClientState) -> None:
        for task in (client.pump_task, client.sender_task, client.status_task):
            if task is not None:
                task.cancel()
        for sl in client.slices.values():
            if sl.chain is not None:
                sl.chain.stop()
        if client in self._clients:
            self._clients.remove(client)
        log.info(
            "owrx-link client disconnected",
            name=client.name,
            dropped_samples=client.dropped_samples,
            sent_bytes=client.sent_bytes,
            clients=len(self._clients),
        )
        # Floor pass: longest-connected remaining client takes control.
        if self._clients and not any(c.control for c in self._clients):
            nxt = min(self._clients, key=lambda c: c.connected_at)
            nxt.control = True
            log.info("owrx-link control passed", name=nxt.name)
        with contextlib.suppress(Exception):
            client.writer.close()

