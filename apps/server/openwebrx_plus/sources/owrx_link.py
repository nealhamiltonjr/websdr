"""OWRX-Link client source — peer OpenWebRX+ core as a Source (slice-106/108).

Speaks the link protocol in ``openwebrx_plus.link.protocol`` to a
remote instance of this same app running its link server (the
antenna-side Pi/NUC pattern). The capture stays IQ: local pycsdr
chains demodulate exactly as for a local SDR.

Multi-slice (slice-108): instances pointing at the same peer share
ONE TCP connection through a module-level manager; each instance
subscribes its own slice (``slice_id``, -1 = auto-assign lowest free)
and the peer DDCs/decimates server-side. Refcounted: the connection
closes when the last slice goes away.
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field

import numpy as np
import structlog

from ..link import protocol as P
from .base import SourceInfo

log = structlog.get_logger(__name__)


class _SharedLink:
    """One physical link connection, multiplexing slice subscribers."""

    def __init__(
        self, host: str, port: int, user: str, token: str, connect_timeout: float
    ) -> None:
        self.host = host
        self.port = port
        self.user = user
        self.token = token
        self.connect_timeout = connect_timeout
        self.writer: asyncio.StreamWriter | None = None
        self.info: dict[str, str] = {}
        self.rates: list[int] = []
        self.refcount = 0
        self._lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self._ping_task: asyncio.Task[None] | None = None
        self._queues: dict[int, asyncio.Queue[P.IqBlock | BaseException]] = {}
        self._state_waiters: dict[int, asyncio.Future[dict[str, str]]] = {}
        self._last_index: dict[int, int] = {}
        self._states: dict[int, dict[str, str]] = {}
        self._closed = False
        self._ready = asyncio.Event()
        self._start_error: BaseException | None = None

    async def start(self) -> None:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port),
            timeout=self.connect_timeout,
        )
        self.writer = writer
        hello: dict[str, object] = {
            "name": self.user,
            "proto_min": 1,
            "proto_max": 1,
            "caps": 0,
        }
        if self.token:
            hello["auth"] = self.token
        writer.write(P.encode_frame(P.MSG_HELLO, P.encode_text(hello)))
        await writer.drain()
        log.info("owrx-link connected", endpoint=f"{self.host}:{self.port}", name=self.user)
        # Negotiation: Info (rates) then the default slice-0 State.
        self.info = await self._await_text(reader, P.MSG_INFO, "Info")
        self.rates = [
            int(x) for x in str(self.info.get("rates", "")).split(",") if x.strip().isdigit()
        ]
        state0 = await self._await_text(reader, P.MSG_STATE, "State")
        self._states[0] = state0
        self._reader_task = asyncio.create_task(self._reader_loop(reader))
        self._ping_task = asyncio.create_task(self._ping_loop())

    async def _await_text(
        self, reader: asyncio.StreamReader, msg_type: int, what: str
    ) -> dict[str, str]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.connect_timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise RuntimeError(
                    f"OWRX-Link peer {self.host}:{self.port} did not send {what} "
                    f"within {self.connect_timeout:.0f}s"
                )
            try:
                got, _flags, payload = await asyncio.wait_for(
                    P.read_frame(reader), timeout=remaining
                )
            except (TimeoutError, asyncio.IncompleteReadError) as exc:
                raise RuntimeError(
                    f"OWRX-Link peer {self.host}:{self.port} closed the connection "
                    f"while waiting for {what}"
                ) from exc
            if got == msg_type:
                return P.decode_text(payload)
            if got == P.MSG_NOTICE:
                fields = P.decode_text(payload)
                if fields.get("level") == "error":
                    raise RuntimeError(f"OWRX-Link peer refused: {fields.get('text', '')}")
            # Other frames during negotiation are tolerated.

    async def subscribe(
        self,
        slice_id: int,
        centre_hz: int,
        rate: int,
        quality: str = "",
        coding: str = "",
        resume_from: int = -1,
    ) -> tuple[int, asyncio.Queue[P.IqBlock | BaseException]]:
        """Register a slice; returns (slice_id, block queue).

        slice_id=-1 auto-assigns the lowest free id. The queue carries
        decoded IqBlocks (and raises stored exceptions on fatal notice
        / disconnect). ``resume_from`` (>=0) asks the server to replay
        its cache tail from that sample index; when -1, an automatic
        resume from the last index seen on this slice is used if any.
        """
        async with self._lock:
            if slice_id < 0:
                slice_id = 0
                while slice_id in self._queues:
                    slice_id += 1
            queue: asyncio.Queue[P.IqBlock | BaseException] = asyncio.Queue(maxsize=64)
            self._queues[slice_id] = queue
            self.refcount += 1
            writer = self.writer
            assert writer is not None
            if slice_id == 0 and 0 in self._states:
                # Whole-capture slice already has its State from connect.
                streaming_set: dict[str, object] = {
                    "streaming": 1,
                    "centre_hz": centre_hz,
                    "name": self.user,
                }
                if quality:
                    streaming_set["quality"] = quality
                if coding:
                    streaming_set["coding"] = coding
                writer.write(P.encode_frame(P.MSG_SET, P.encode_text(streaming_set)))
                await writer.drain()
                return slice_id, queue
            waiter: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()
            self._state_waiters[slice_id] = waiter
            first_set: dict[str, object] = {"streaming": 1, "name": self.user}
            if quality:
                first_set["quality"] = quality
            if coding:
                first_set["coding"] = coding
            writer.write(P.encode_frame(P.MSG_SET, P.encode_text(first_set)))
            resume = resume_from if resume_from >= 0 else self._last_index.get(slice_id, -1)
            spec = f"{slice_id}:{centre_hz}:{rate}"
            if resume >= 0:
                spec += f":{resume}"
            writer.write(P.encode_frame(P.MSG_SET, P.encode_text({"subscribe": spec})))
            await writer.drain()
        try:
            await asyncio.wait_for(waiter, timeout=self.connect_timeout)
        except TimeoutError:
            await self.unsubscribe(slice_id)
            raise RuntimeError(
                f"OWRX-Link peer {self.host}:{self.port} did not confirm slice {slice_id} "
                f"({centre_hz} Hz @ {rate} Hz) — rate must divide the capture rate "
                f"and the slice must fit the capture span (rates: {self.rates})"
            ) from None
        return slice_id, queue

    async def unsubscribe(self, slice_id: int) -> None:
        async with self._lock:
            self._queues.pop(slice_id, None)
            self._states.pop(slice_id, None)
            self.refcount -= 1
            remaining = self.refcount
            writer = self.writer
            if writer is not None and remaining > 0:
                writer.write(
                    P.encode_frame(
                        P.MSG_SET, P.encode_text({"unsubscribe": slice_id})
                    )
                )
                await writer.drain()
        if remaining <= 0:
            await self.close()

    async def close(self) -> None:
        self._closed = True
        for task in (self._reader_task, self._ping_task):
            if task is not None:
                task.cancel()
        if self.writer is not None:
            self.writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await self.writer.wait_closed()
            self.writer = None
        _CONNECTIONS.pop(self._key(), None)

    def _key(self) -> tuple[str, int, str, str]:
        return (self.host, self.port, self.user, self.token)

    async def _ping_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(4.0)
                if self.writer is None:
                    return
                self.writer.write(P.encode_frame(P.MSG_PING, b""))
                await self.writer.drain()
        except (asyncio.CancelledError, ConnectionError, OSError):
            return

    async def _reader_loop(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                msg_type, _flags, payload = await P.read_frame(reader)
                if msg_type == P.MSG_IQ:
                    try:
                        block = P.decode_iq_block(payload)
                    except ValueError as exc:
                        log.warning("owrx-link bad IQ block", error=str(exc))
                        continue
                    self._last_index[block.slice_id] = int(
                        block.index + block.samples.size
                    )
                    q = self._queues.get(block.slice_id)
                    if q is None:
                        continue
                    while q.full():
                        q.get_nowait()
                        log.debug("owrx-link slice queue drop", slice=block.slice_id)
                    q.put_nowait(block)
                elif msg_type == P.MSG_STATE:
                    fields = P.decode_text(payload)
                    sid = int(fields.get("slice", "0") or "0")
                    self._states[sid] = fields
                    waiter = self._state_waiters.pop(sid, None)
                    if waiter is not None and not waiter.done():
                        waiter.set_result(fields)
                elif msg_type == P.MSG_DROPPED:
                    first, count, epoch, slice_id, cause = struct.unpack(
                        P.DROPPED_FMT, payload[: P.DROPPED_SIZE]
                    )
                    log.warning(
                        "owrx-link samples dropped by peer queue",
                        endpoint=f"{self.host}:{self.port}",
                        slice=slice_id,
                        first_index=first,
                        count=count,
                        epoch=epoch,
                        cause=cause,
                    )
                elif msg_type == P.MSG_NOTICE:
                    fields = P.decode_text(payload)
                    if fields.get("level") == "error":
                        self._fail_all(RuntimeError(f"OWRX-Link peer refused: {fields.get('text', '')}"))
                    else:
                        log.warning("owrx-link notice", level=fields.get("level"), text=fields.get("text"))
                # Status/Pong/Info: informational in v1.
        except (asyncio.IncompleteReadError, ValueError, ConnectionError, OSError):
            pass
        finally:
            if not self._closed:
                self._fail_all(
                    RuntimeError(f"OWRX-Link peer {self.host}:{self.port} closed the connection")
                )

    def _fail_all(self, exc: Exception) -> None:
        self._closed = True
        _CONNECTIONS.pop(self._key(), None)
        for q in list(self._queues.values()):
            while not q.empty():
                q.get_nowait()
            q.put_nowait(exc)
        for waiter in list(self._state_waiters.values()):
            if not waiter.done():
                waiter.set_exception(exc)


# Process-wide shared connections, keyed by endpoint+identity (slice-108).
_CONNECTIONS: dict[tuple[str, int, str, str], _SharedLink] = {}


async def _acquire_shared(
    host: str, port: int, user: str, token: str, connect_timeout: float
) -> _SharedLink:
    # Check-then-set is synchronous (no await between), so concurrent
    # acquirers in the single-threaded loop cannot double-dial; late
    # callers wait on the ready event instead of starting a second conn.
    key = (host, port, user, token)
    shared = _CONNECTIONS.get(key)
    if shared is not None and not shared._closed:
        await shared._ready.wait()
        if shared._start_error is not None:
            raise RuntimeError(str(shared._start_error)) from shared._start_error
        return shared
    shared = _SharedLink(host, port, user, token, connect_timeout)
    _CONNECTIONS[key] = shared
    try:
        await shared.start()
    except BaseException as exc:
        shared._start_error = exc
        shared._ready.set()
        _CONNECTIONS.pop(key, None)
        raise
    shared._ready.set()
    return shared


@dataclass
class OwrXLinkSource:
    """A peer OpenWebRX+ core as a Source (link v1 + multi-slice).

    Args:
        host: peer hostname/IP (no scheme).
        port: link server port (default 5556).
        sample_rate: slice rate to request — must divide the peer's
            capture rate (advertised in Info); the slice center is the
            spawn ``center_freq``. -1/auto slice assignment via
            ``slice_id=-1`` (default) picks the lowest free slice id
            on the shared connection.
        slice_id: explicit slice id on the shared connection, or -1
            for auto-assign (default).
        user: client name sent in Hello (peer log identity).
        token: pairing token (sent as ``auth=`` in Hello when set).
        chunk_size: complex samples per yielded chunk.
        connect_timeout: seconds to wait for TCP connect + Info.
    """

    host: str
    port: int = 5556
    sample_rate: int = 250_000
    slice_id: int = -1
    quality: str = ""  # e.g. "floor:12" or "bits:12" (server-side shaping)
    coding: str = ""  # "", "raw", "samples", "transform", "auto"
    resume_from: int = -1  # sample index to resume from (-1 = live only)
    user: str = "openwebrx_plus"
    token: str = ""
    chunk_size: int = 4096
    connect_timeout: float = 10.0
    info: SourceInfo = field(default_factory=lambda: SourceInfo(
        type="owrx_link",
        label="OWRX-Link (remote core)",
        sample_rate=250_000,
    ))
    _freq_q: asyncio.Queue[int] = field(
        default_factory=lambda: asyncio.Queue(maxsize=1), init=False, repr=False
    )

    def __post_init__(self) -> None:
        if not self.host:
            raise ValueError("host is required (the peer OWRX-Link address)")
        if not (1 <= self.port <= 65535):
            raise ValueError(f"port must be 1-65535, got {self.port}")
        if self.sample_rate < 1000:
            raise ValueError(f"sample_rate must be >= 1000, got {self.sample_rate}")
        if self.chunk_size < 1:
            raise ValueError("chunk_size must be >= 1")
        if self.connect_timeout <= 0:
            raise ValueError("connect_timeout must be > 0")
        self.fixed_sample_rate: int = self.sample_rate
        self._shared: _SharedLink | None = None
        self._assigned_slice: int | None = None

    async def spawn(
        self,
        center_freq: int,
        sample_rate: int,
        gain: float | None = None,
    ) -> AsyncGenerator[np.ndarray, None]:
        """Stream complex64 IQ from the peer core's capture slice."""
        if sample_rate != self.sample_rate:
            log.warning(
                "owrx-link sample_rate mismatch — session did not adopt "
                "fixed_sample_rate?",
                requested=sample_rate,
                source_rate=self.sample_rate,
            )
        object.__setattr__(
            self,
            "info",
            SourceInfo(
                type="owrx_link",
                label=f"OWRX-Link {self.host}:{self.port}",
                endpoint=f"{self.host}:{self.port}",
                sample_rate=self.sample_rate,
            ),
        )
        shared = await _acquire_shared(
            self.host, self.port, self.user, self.token, self.connect_timeout
        )
        if self.sample_rate not in shared.rates:
            raise RuntimeError(
                f"OWRX-Link peer {self.host}:{self.port} offers rates {shared.rates}, "
                f"not {self.sample_rate} Hz — set source_kwargs.sample_rate to one of them"
            )
        slice_id, queue = await shared.subscribe(
            self.slice_id,
            int(center_freq),
            self.sample_rate,
            quality=self.quality,
            coding=self.coding,
            resume_from=self.resume_from,
        )
        self._shared = shared
        self._assigned_slice = slice_id
        log.info(
            "owrx-link streaming",
            endpoint=f"{self.host}:{self.port}",
            slice=slice_id,
            center_freq=center_freq,
            sample_rate=self.sample_rate,
        )
        pending: list[np.ndarray] = []
        pending_n = 0
        try:
            while True:
                # Runtime retune: resubscribe this slice at the new center.
                while True:
                    try:
                        hz = self._freq_q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    await shared.unsubscribe(slice_id)
                    slice_id, queue = await shared.subscribe(
                        slice_id,
                        int(hz),
                        self.sample_rate,
                        quality=self.quality,
                        coding=self.coding,
                    )
                    self._assigned_slice = slice_id
                    pending = []
                    pending_n = 0
                    log.info(
                        "owrx-link runtime tune forwarded",
                        endpoint=f"{self.host}:{self.port}",
                        slice=slice_id,
                        center_freq=hz,
                    )
                item = await queue.get()
                if isinstance(item, BaseException):
                    raise RuntimeError(str(item)) from item
                block: P.IqBlock = item
                if block.samples.size:
                    pending.append(block.samples)
                    pending_n += int(block.samples.size)
                while pending_n >= self.chunk_size:
                    joined = pending[0] if len(pending) == 1 else np.concatenate(pending)
                    chunk = joined[: self.chunk_size]
                    rest = joined[self.chunk_size :]
                    pending = [rest] if rest.size else []
                    pending_n = int(rest.size)
                    yield np.ascontiguousarray(chunk, dtype=np.complex64)
        finally:
            if self._assigned_slice is not None:
                await shared.unsubscribe(self._assigned_slice)
                self._assigned_slice = None
            self._shared = None

    def set_runtime_frequency(self, hz: int) -> bool:
        """Queue a slice resubscribe at the new center (M3)."""
        if hz <= 0:
            return False
        with contextlib.suppress(asyncio.QueueEmpty):
            self._freq_q.get_nowait()
        self._freq_q.put_nowait(int(hz))
        return True

    async def close(self) -> None:
        return None
