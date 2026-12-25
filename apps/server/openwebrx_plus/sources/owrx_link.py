"""OWRX-Link client source — connect to a peer OpenWebRX+ core (slice-106).

Speaks the link protocol in ``openwebrx_plus.link.protocol`` to a
remote instance of this same app running its link server (the
antenna-side Pi/NUC in the design doc). The capture stays IQ: local
pycsdr chains demote/demodulate exactly as for a local SDR, so all
local DSP (notch/NB/AI/audio stages) applies unchanged. One
connection per receiver in v1 (multi-slice is phase M3).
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


@dataclass
class OwrXLinkSource:
    """A peer OpenWebRX+ core as a Source (link v1, single slice).

    Args:
        host: peer hostname/IP (no scheme).
        port: link server port (default 5556).
        sample_rate: capture rate to request — must equal the peer's
            advertised rate in link v1 (rates are fixed by the capture;
            the error message lists what the peer offers).
        user: client name sent in Hello (identifies us in the peer log).
        token: pairing token (sent as ``auth=`` in Hello when set).
        chunk_size: complex samples per yielded chunk.
        connect_timeout: seconds to wait for TCP connect + Info.
    """

    host: str
    port: int = 5556
    sample_rate: int = 250_000
    user: str = "openwebrx_plus"
    token: str = ""
    chunk_size: int = 4096
    connect_timeout: float = 10.0
    info: SourceInfo = field(default_factory=lambda: SourceInfo(
        type="owrx_link",
        label="OWRX-Link (remote core)",
        sample_rate=250_000,
    ))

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
        self._writer: asyncio.StreamWriter | None = None

    async def spawn(
        self,
        center_freq: int,
        sample_rate: int,
        gain: float | None = None,
    ) -> AsyncGenerator[np.ndarray, None]:
        """Stream complex64 IQ from the peer core's capture."""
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
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=self.connect_timeout,
            )
        except (TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"cannot reach OWRX-Link peer {self.host}:{self.port}: {exc}"
            ) from exc
        self._writer = writer
        ping_task: asyncio.Task[None] | None = None
        try:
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

            # Negotiation: Info (rates), then State, then ask to stream.
            info = await self._await_text(reader, P.MSG_INFO, "Info")
            rates = [int(x) for x in str(info.get("rates", "")).split(",") if x.strip().isdigit()]
            if rates and self.sample_rate not in rates:
                raise RuntimeError(
                    f"OWRX-Link peer {self.host}:{self.port} offers rates {rates}, "
                    f"not {self.sample_rate} Hz — set source_kwargs.sample_rate to one of them"
                )
            await self._await_text(reader, P.MSG_STATE, "State")
            writer.write(
                P.encode_frame(
                    P.MSG_SET,
                    P.encode_text(
                        {
                            "streaming": 1,
                            "centre_hz": center_freq,
                            "name": self.user,
                        }
                    ),
                )
            )
            await writer.drain()
            ping_task = asyncio.create_task(self._ping_loop(writer))
            log.info(
                "owrx-link streaming",
                endpoint=f"{self.host}:{self.port}",
                center_freq=center_freq,
                sample_rate=self.sample_rate,
            )

            pending: list[np.ndarray] = []
            pending_n = 0
            while True:
                try:
                    msg_type, _flags, payload = await P.read_frame(reader)
                except asyncio.IncompleteReadError:
                    log.info("owrx-link peer closed the connection", endpoint=f"{self.host}:{self.port}")
                    return
                if msg_type == P.MSG_IQ:
                    block = P.decode_iq_block(payload)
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
                elif msg_type == P.MSG_DROPPED:
                    first, count, epoch, slice_id, cause = struct.unpack(
                        P.DROPPED_FMT, payload[: P.DROPPED_SIZE]
                    )
                    log.warning(
                        "owrx-link samples dropped by peer queue",
                        endpoint=f"{self.host}:{self.port}",
                        first_index=first,
                        count=count,
                        epoch=epoch,
                        slice=slice_id,
                        cause=cause,
                    )
                elif msg_type == P.MSG_NOTICE:
                    fields = P.decode_text(payload)
                    level = fields.get("level", "info")
                    text = fields.get("text", "")
                    if level == "error":
                        raise RuntimeError(f"OWRX-Link peer refused: {text}")
                    log.warning("owrx-link notice", level=level, text=text)
                # State/Status/Pong: informational in v1.
        finally:
            if ping_task is not None:
                ping_task.cancel()
            self._writer = None
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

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

    async def _ping_loop(self, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                await asyncio.sleep(4.0)
                writer.write(P.encode_frame(P.MSG_PING, b""))
                await writer.drain()
        except (asyncio.CancelledError, ConnectionError, OSError):
            return

    def set_runtime_frequency(self, hz: int) -> bool:
        """Link v1 captures are fixed by the peer session — retuning is
        done by the local offset-demod (Shift) instead. Returning False
        keeps that honest fallback (slice-106)."""
        return False

    async def close(self) -> None:
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
            self._writer = None

