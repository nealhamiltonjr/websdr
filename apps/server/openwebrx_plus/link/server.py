"""OWRX-Link capture server (slice-106, link v1).

Exposes one IqHub capture over TCP using the wire format in
``link/protocol.py`` (docs/owrx-link-design.md). v1 scope: single
slice (the whole capture at hub rate), raw-int16 codec, first client
controls (nothing to retune in v1 — capture is fixed by the owning
session), per-client bounded outbound queue with Dropped signaling.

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

from ..sources.wideband import IqHub
from . import protocol as P

log = structlog.get_logger(__name__)

# Negotiated-version constants for Hello compatibility checks.
LINK_PROTO_MIN = 1
LINK_PROTO_MAX = 1


@dataclass
class _ClientState:
    writer: asyncio.StreamWriter
    name: str = "unknown"
    control: bool = False
    streaming: bool = False
    queue: asyncio.Queue[tuple[bytes, int, int]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=64)
    )  # (frame_bytes, first_index, n_samples)
    pump_task: asyncio.Task[None] | None = None
    sender_task: asyncio.Task[None] | None = None
    status_task: asyncio.Task[None] | None = None
    dropped_samples: int = 0
    dropped_events: int = 0
    sent_bytes: int = 0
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
    ) -> None:
        self._hub_getter = hub_getter
        self._session_starter = session_starter
        self.host = host
        self.port = port
        self._token = token
        self._buffer_seconds = buffer_seconds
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
            await self._send_frame(
                client,
                P.MSG_INFO,
                P.encode_text(
                    {
                        "protocol": LINK_PROTO_MAX,
                        "server": "OpenWebRX+ link/1",
                        "device": getattr(hub.source.info, "label", "capture"),
                        "kind": "owrx-link",
                        "rates": rate,
                        "min_hz": hub.center_freq - rate // 2,
                        "max_hz": hub.center_freq + rate // 2,
                        "buffer_seconds": self._buffer_seconds,
                    }
                ),
            )
            await self._send_state(client, hub, epoch=0, block_samples=block_samples)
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
        self, client: _ClientState, hub: IqHub, epoch: int, block_samples: int
    ) -> None:
        await self._send_frame(
            client,
            P.MSG_STATE,
            P.encode_text(
                {
                    "epoch": epoch,
                    "slice": 0,
                    "centre_hz": hub.center_freq,
                    "rate": hub.sample_rate,
                    "control": 1 if client.control else 0,
                    "quality": "bits:16",
                    "coding": "raw",
                    "block_samples": block_samples,
                }
            ),
        )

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
        rate = int(hub.sample_rate)
        block_samples = self._block_samples(rate)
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
                ignored = [k for k in ("centre_hz", "rate", "quality", "coding") if k in sets]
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
                    client.pump_task = asyncio.create_task(
                        self._pump(client, hub, block_samples)
                    )
                    log.info("owrx-link streaming started", name=client.name)
                elif sets.get("streaming") == "0" and client.streaming:
                    client.streaming = False
                    if client.pump_task is not None:
                        client.pump_task.cancel()
                        client.pump_task = None
                    log.info("owrx-link streaming stopped", name=client.name)

    async def _pump(self, client: _ClientState, hub: IqHub, block_samples: int) -> None:
        pending: list[np.ndarray] = []
        pending_n = 0
        block_index = 0
        block_time_ns = 0
        block_epoch = 0
        pending_drop: tuple[int, int] | None = None  # (first_index, count)

        def emit(block: np.ndarray, index: int, time_ns: int) -> None:
            nonlocal pending_drop
            flags = 0
            # Make room first; evictions accumulate into pending_drop and
            # are reported (Dropped frame + gap flag) before this block.
            while client.queue.full():
                _old, old_index, old_n = client.queue.get_nowait()
                if old_n:
                    client.dropped_samples += old_n
                    client.dropped_events += 1
                    if pending_drop is None:
                        pending_drop = (old_index, old_n)
                    elif pending_drop[0] + pending_drop[1] == old_index:
                        pending_drop = (pending_drop[0], pending_drop[1] + old_n)
                    log.debug(
                        "owrx-link queue drop",
                        name=client.name,
                        dropped_samples=old_n,
                    )
            if pending_drop is not None:
                client.queue.put_nowait(
                    (
                        P.encode_dropped(
                            first_index=pending_drop[0],
                            count=pending_drop[1],
                            epoch=block_epoch,
                            slice_id=0,
                        ),
                        pending_drop[0],
                        0,
                    )
                )
                pending_drop = None
                flags |= P.FLAG_GAP_BEFORE
            frame = P.encode_iq_block(
                index=index,
                time_ns=time_ns,
                epoch=block_epoch,
                slice_id=0,
                samples=block,
                flags=flags,
            )
            client.queue.put_nowait((frame, index, int(block.size)))

        try:
            async for env in hub.stream():
                if pending_n == 0:
                    block_index = env.index
                    block_time_ns = env.time_ns
                pending.append(env.samples)
                pending_n += int(env.samples.size)
                while pending_n >= block_samples:
                    joined = pending[0] if len(pending) == 1 else np.concatenate(pending)
                    emit(joined[:block_samples], block_index, block_time_ns)
                    rest = joined[block_samples:]
                    pending = [rest] if rest.size else []
                    pending_n = int(rest.size)
                    block_index += block_samples
                    if pending_n:
                        # Next block starts mid-envelope: keep its origin.
                        block_time_ns = env.time_ns
                        block_index = env.index + (int(env.samples.size) - pending_n)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("owrx-link pump error", name=client.name)

    async def _sender_loop(self, client: _ClientState) -> None:
        try:
            while True:
                frame, _index, _n = await client.queue.get()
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
                        }
                    ),
                )
        except (asyncio.CancelledError, ConnectionError, OSError):
            return

    def _cleanup_client(self, client: _ClientState) -> None:
        for task in (client.pump_task, client.sender_task, client.status_task):
            if task is not None:
                task.cancel()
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

