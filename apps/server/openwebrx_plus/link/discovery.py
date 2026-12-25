"""OWRX-Link LAN discovery (slice-111, M6-lite).

Stdout-only stdlib UDP beacon: a peer running its link server answers
``OWDX1 <nonce>`` probes on the discovery port (link port + 1) with a
JSON summary (capture rate/centre, link + SpyServer ports, client
counts). Lets the house instance confirm a peer address before
spawning slices, without typing ports blind. Unauthenticated by
design (LAN metadata only — no token, no IQ); the link itself still
requires the pairing token when one is configured.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
from collections.abc import Callable

import structlog

log = structlog.get_logger(__name__)

MAGIC = "OWDX1"


class _ResponderProtocol(asyncio.DatagramProtocol):
    def __init__(self, responder: DiscoveryResponder) -> None:
        self._responder = responder
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self._transport is None:
            return
        try:
            text = data.decode("ascii", "ignore").strip()
        except Exception:
            return
        if not text.startswith(MAGIC):
            return
        parts = text.split()
        nonce = parts[1] if len(parts) > 1 else ""
        info = self._responder.info_getter()
        payload = json.dumps({"magic": MAGIC, "nonce": nonce, **info}).encode()
        self._transport.sendto(payload, addr)


class DiscoveryResponder:
    """UDP endpoint answering discovery probes with a JSON summary."""

    def __init__(
        self,
        info_getter: Callable[[], dict[str, object]],
        host: str = "0.0.0.0",
        port: int = 5557,
    ) -> None:
        self.info_getter = info_getter
        self.host = host
        self.port = port
        self._transport: asyncio.DatagramTransport | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> int:
        loop = asyncio.get_running_loop()
        self._transport, _proto = await loop.create_datagram_endpoint(
            lambda: _ResponderProtocol(self),
            local_addr=(self.host, self.port),
        )
        sockname = self._transport.get_extra_info("sockname")
        if isinstance(sockname, tuple) and len(sockname) >= 2:
            self.port = int(sockname[1])
        log.info("owrx-link discovery listening", host=self.host, port=self.port)
        return self.port

    async def run(self) -> None:
        await self.start()
        await self._stop_event.wait()

    async def stop(self) -> None:
        self._stop_event.set()
        if self._transport is not None:
            self._transport.close()
            self._transport = None


class _ProbeProtocol(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self._transport: asyncio.DatagramTransport | None = None
        self.future: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def send(self, data: bytes, addr: tuple[str, int]) -> None:
        assert self._transport is not None
        self._transport.sendto(data, addr)

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self.future.done():
            self.future.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.future.done():
            self.future.set_exception(exc)

    def connection_lost(self, exc: Exception | None) -> None:
        if not self.future.done():
            if exc is not None:
                self.future.set_exception(exc)
            else:
                self.future.cancel()


async def probe_peer(host: str, port: int, timeout_s: float = 2.0) -> dict[str, object] | None:
    """Probe one host's discovery port; returns the peer summary or None.

    Hostnames are resolved first (datagram sendto does not resolve);
    any failure — DNS, unreachable, silence, garbage — returns None.
    """
    loop = asyncio.get_running_loop()
    transport: asyncio.DatagramTransport | None = None
    try:
        infos = await loop.getaddrinfo(host, port, family=0, type=0, proto=0)
        if not infos:
            return None
        # Prefer IPv4: our socket is AF_INET; localhost may list ::1 first.
        v4 = [i for i in infos if i[0] == socket.AF_INET]
        sockaddr = (v4[0] if v4 else infos[0])[4]
        target = (str(sockaddr[0]), int(sockaddr[1]))
        transport, proto = await loop.create_datagram_endpoint(
            _ProbeProtocol, local_addr=("0.0.0.0", 0)
        )
        assert isinstance(proto, _ProbeProtocol)
        nonce = secrets.token_hex(6)
        proto.send(f"{MAGIC} {nonce}".encode(), target)
        try:
            async with asyncio.timeout(timeout_s):
                data = await proto.future
        except (TimeoutError, asyncio.CancelledError, OSError):
            return None
        try:
            parsed = json.loads(data.decode("utf-8", "replace"))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(parsed, dict):
            return None
        if parsed.get("magic") != MAGIC or parsed.get("nonce") != nonce:
            return None
        return parsed
    except (OSError, ValueError):
        return None
    finally:
        if transport is not None:
            transport.close()
