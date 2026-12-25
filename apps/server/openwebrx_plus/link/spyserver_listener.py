"""SpyServer-compatible listener (slice-110, M5).

Lets stock SpyServer-protocol clients (SDR#, SDRconnect's SpyServer
mode, our own SpyServerSource) connect to our capture server. Wire
format per the clean-room capture in OpenSpyServer's
docs/SPYSERVER_WIRE.md (also used to rewrite our client in slice-104):

  * client commands: 8-byte header (cmd u32, body_size u32);
    Hello=0, GetSetting=1, SetSetting=2, Ping=3.
  * server messages: 20-byte header (protocol_id, packed_type,
    stream_type, sequence, body_size); msg ids 0=DeviceInfo,
    1=ClientSync, 2=Pong on stream 0; IQ on stream 1 (100=Uint8,
    101=Int16, 102=Int24, 103=Float32).

v1 scope: IQ streaming (FFT frames are not sent — mode 5 clients get
IQ only), decimation/subband via a per-client VfoChain, digital gain
applied at encode time, first client controls. Capture retune
requests are acknowledged but not applied (the hub capture stays
fixed; the owning session retunes its source).
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import Awaitable, Callable

import numpy as np
import structlog

from ..sources.wideband import IqHub, VfoChain
from . import protocol as P

log = structlog.get_logger(__name__)

PROTOCOL_ID = (2 << 24) | 1922
CMD_HELLO = 0
CMD_GET_SETTING = 1
CMD_SET_SETTING = 2
CMD_PING = 3
MSG_DEVICE_INFO = 0
MSG_CLIENT_SYNC = 1
MSG_PONG = 2
STREAM_CONTROL = 0
STREAM_IQ = 1
SETTING_STREAMING_MODE = 0
SETTING_STREAMING_ENABLED = 1
SETTING_GAIN = 2
SETTING_IQ_FORMAT = 100
SETTING_IQ_FREQUENCY = 101
SETTING_IQ_DECIMATION = 102
SETTING_IQ_DIGITAL_GAIN = 103
SETTING_DEVICE_CENTER = 207
FMT_UINT8 = 1
FMT_INT16 = 2
FMT_INT24 = 3
FMT_FLOAT32 = 4
_MSG_BY_FMT = {FMT_UINT8: 100, FMT_INT16: 101, FMT_INT24: 102, FMT_FLOAT32: 103}


class _SpyClient:
    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.name = "unknown"
        self.control = False
        self.streaming = False
        self.mode = 1
        self.iq_format = FMT_INT16
        self.iq_frequency = 0
        self.decimation = 0
        self.digital_gain_db = 0
        self.chain: VfoChain | None = None
        self.pump_task: asyncio.Task[None] | None = None
        self.seq = 0
        self.sent_frames = 0
        self.connected_at = asyncio.get_running_loop().time()


class SpyServerListener:
    """Serves one hub capture over the SpyServer wire protocol."""

    def __init__(
        self,
        hub_getter: Callable[[], IqHub | None],
        session_starter: Callable[[], Awaitable[None]] | None = None,
        host: str = "0.0.0.0",
        port: int = 5555,
        max_clients: int = 4,
    ) -> None:
        self._hub_getter = hub_getter
        self._session_starter = session_starter
        self.host = host
        self.port = port
        self._max_clients = max_clients
        self._server: asyncio.AbstractServer | None = None
        self._clients: list[_SpyClient] = []

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        sock = self._server.sockets[0]
        self.port = int(sock.getsockname()[1])
        log.info("spyserver listener listening", host=self.host, port=self.port)
        return self.port

    async def run(self) -> None:
        await self.start()
        assert self._server is not None
        await self._server.serve_forever()

    async def stop(self) -> None:
        for c in list(self._clients):
            with contextlib.suppress(Exception):
                c.writer.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def clients_snapshot(self) -> list[dict[str, object]]:
        return [
            {
                "name": c.name,
                "control": c.control,
                "streaming": c.streaming,
                "iq_format": c.iq_format,
                "decimation": c.decimation,
                "sent_frames": c.sent_frames,
            }
            for c in self._clients
        ]

    # -- wire helpers ------------------------------------------------------

    def _send(self, client: _SpyClient, msg_id: int, stream_type: int, body: bytes) -> None:
        client.writer.write(
            struct.pack(
                "<IIIII", PROTOCOL_ID, msg_id, stream_type, client.seq, len(body)
            )
            + body
        )
        client.seq += 1

    def _device_info_body(self, hub: IqHub) -> bytes:
        rate = int(hub.sample_rate)
        centre = int(hub.center_freq)
        return struct.pack(
            "<12I",
            2,  # Airspy HF+ profile (DeviceInfo layout is fixed-shape)
            0,  # serial
            rate,
            rate,
            9,  # decimation stages
            9,  # gain stages
            8,  # max gain index
            max(0, centre - rate // 2),
            centre + rate // 2,
            24,  # resolution
            0,  # min iq decimation
            0,  # forced iq format (any)
        )

    def _client_sync_body(self, client: _SpyClient, hub: IqHub) -> bytes:
        centre = int(hub.center_freq)
        return struct.pack(
            "<10I",
            1 if client.control else 0,
            0,  # gain index
            centre,  # device centre
            client.iq_frequency or centre,  # iq centre
            centre,  # fft centre
            max(0, centre - int(hub.sample_rate) // 2),
            centre + int(hub.sample_rate) // 2,
            max(0, centre - int(hub.sample_rate) // 2),
            centre + int(hub.sample_rate) // 2,
            1,  # flags
        )

    async def _send_sync(self, client: _SpyClient, hub: IqHub) -> None:
        self._send(
            client, MSG_CLIENT_SYNC, STREAM_CONTROL, self._client_sync_body(client, hub)
        )
        await client.writer.drain()

    # -- connection handling ----------------------------------------------

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        client = _SpyClient(writer)
        try:
            msg_type, _flags, payload = await self._read_command(reader)
        except (asyncio.IncompleteReadError, ValueError):
            writer.close()
            return
        if msg_type != CMD_HELLO or len(payload) < 4:
            writer.close()
            return
        version = struct.unpack_from("<I", payload, 0)[0]
        if (version >> 24) != 2:
            log.warning("spyserver listener: bad hello version", version=hex(version))
            writer.close()
            return
        name_raw = payload[4:].rstrip(b"\x00").decode("utf-8", "replace")
        client.name = (name_raw or "spyserver-client")[:64]
        if len(self._clients) >= self._max_clients:
            log.warning("spyserver listener: max clients reached, refusing", name=client.name)
            writer.close()
            return
        client.control = not any(c.control for c in self._clients)
        self._clients.append(client)
        log.info(
            "spyserver client connected",
            name=client.name,
            control=client.control,
            clients=len(self._clients),
        )
        try:
            hub = self._hub_getter()
            if hub is None and self._session_starter is not None:
                await self._session_starter()
                hub = self._hub_getter()
            if hub is None:
                return
            client.iq_frequency = int(hub.center_freq)
            self._send(client, MSG_DEVICE_INFO, STREAM_CONTROL, self._device_info_body(hub))
            await self._send_sync(client, hub)
            await self._command_loop(client, reader, hub)
        finally:
            if client.pump_task is not None:
                client.pump_task.cancel()
            if client.chain is not None:
                client.chain.stop()
            if client in self._clients:
                self._clients.remove(client)
            log.info("spyserver client disconnected", name=client.name, frames=client.sent_frames)
            with contextlib.suppress(Exception):
                writer.close()

    @staticmethod
    async def _read_command(
        reader: asyncio.StreamReader,
    ) -> tuple[int, int, bytes]:
        header = await reader.readexactly(8)
        cmd, body_size = struct.unpack("<II", header)
        if body_size > P.MAX_PAYLOAD:
            raise ValueError(f"spyserver command too large: {body_size}")
        body = await reader.readexactly(body_size) if body_size else b""
        return cmd, 0, body

    async def _command_loop(
        self, client: _SpyClient, reader: asyncio.StreamReader, hub: IqHub
    ) -> None:
        while True:
            try:
                cmd, _flags, body = await self._read_command(reader)
            except (asyncio.IncompleteReadError, ValueError):
                return
            if cmd == CMD_PING:
                self._send(client, MSG_PONG, STREAM_CONTROL, body)
                await client.writer.drain()
            elif cmd == CMD_GET_SETTING:
                await self._send_sync(client, hub)
            elif cmd == CMD_SET_SETTING and len(body) >= 8:
                setting, value = struct.unpack_from("<II", body)
                await self._apply_setting(client, hub, setting, value)
                await self._send_sync(client, hub)

    async def _apply_setting(
        self, client: _SpyClient, hub: IqHub, setting: int, value: int
    ) -> None:
        if setting == SETTING_STREAMING_MODE:
            client.mode = value
        elif setting == SETTING_STREAMING_ENABLED:
            want = value != 0
            if want and not client.streaming:
                client.streaming = True
                self._rebuild_chain(client, hub)
                client.pump_task = asyncio.create_task(self._pump(client, hub))
                log.info("spyserver streaming started", name=client.name, iq_format=client.iq_format)
            elif not want and client.streaming:
                client.streaming = False
                if client.pump_task is not None:
                    client.pump_task.cancel()
                    client.pump_task = None
        elif setting == SETTING_GAIN:
            log.info("spyserver gain set (logged; capture gain is session-owned)", name=client.name, index=value)
        elif setting == SETTING_IQ_FORMAT:
            if FMT_UINT8 <= value <= FMT_FLOAT32:
                client.iq_format = value
        elif setting == SETTING_IQ_FREQUENCY:
            client.iq_frequency = value
            if client.streaming:
                self._rebuild_chain(client, hub)
        elif setting == SETTING_IQ_DECIMATION:
            client.decimation = min(value, 9)
            if client.streaming:
                self._rebuild_chain(client, hub)
        elif setting == SETTING_IQ_DIGITAL_GAIN:
            client.digital_gain_db = struct.unpack("<i", struct.pack("<I", value))[0]
        elif setting == SETTING_DEVICE_CENTER:
            log.info(
                "spyserver device-center request ignored (capture fixed by owning session)",
                name=client.name,
                requested=value,
            )

    def _rebuild_chain(self, client: _SpyClient, hub: IqHub) -> None:
        if client.chain is not None:
            client.chain.stop()
            client.chain = None
        rate = int(hub.sample_rate)
        out_rate = rate >> client.decimation
        offset = float(client.iq_frequency - int(hub.center_freq))
        if out_rate == rate and offset == 0:
            return  # passthrough whole capture
        try:
            block = 256
            while block * 1000 < out_rate * 10 and block < 262144:
                block *= 2
            client.chain = VfoChain(
                input_rate=rate,
                output_rate=out_rate,
                offset_hz=offset,
                frame_samples=block,
            )
        except ValueError as exc:
            log.warning("spyserver chain rebuild rejected", name=client.name, error=str(exc))
            client.chain = None

    async def _pump(self, client: _SpyClient, hub: IqHub) -> None:
        pending: list[np.ndarray] = []
        pending_n = 0
        block_samples = 8192
        try:
            async for env in hub.stream():
                if client.chain is not None:
                    client.chain.feed(
                        np.ascontiguousarray(env.samples, dtype=np.complex64).tobytes()
                    )
                    chunks = client.chain.drain()
                else:
                    chunks = [env.samples]
                for chunk in chunks:
                    pending.append(chunk)
                    pending_n += int(chunk.size)
                while pending_n >= block_samples:
                    joined = pending[0] if len(pending) == 1 else np.concatenate(pending)
                    block = joined[:block_samples]
                    rest = joined[block_samples:]
                    pending = [rest] if rest.size else []
                    pending_n = int(rest.size)
                    self._send_iq(client, block)
                    await client.writer.drain()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("spyserver pump error", name=client.name)

    def _send_iq(self, client: _SpyClient, block: np.ndarray) -> None:
        arr = np.ascontiguousarray(block, dtype=np.complex64).reshape(-1)
        if client.digital_gain_db:
            arr = (arr * (10.0 ** (client.digital_gain_db / 20.0))).astype(np.complex64)
        fmt = client.iq_format
        if fmt == FMT_FLOAT32:
            payload = arr.tobytes()
        elif fmt == FMT_INT16:
            inter = np.empty(arr.size * 2, dtype=np.int16)
            inter[0::2] = np.clip(np.rint(arr.real * 32767), -32768, 32767).astype(np.int16)
            inter[1::2] = np.clip(np.rint(arr.imag * 32767), -32768, 32767).astype(np.int16)
            payload = inter.tobytes()
        elif fmt == FMT_INT24:
            ints = np.empty(arr.size * 2, dtype=np.int32)
            ints[0::2] = np.clip(np.rint(arr.real * 8388607), -8388608, 8388607).astype(np.int32)
            ints[1::2] = np.clip(np.rint(arr.imag * 8388607), -8388608, 8388607).astype(np.int32)
            payload = _pack_int24(ints)
        else:  # Uint8
            inter = np.empty(arr.size * 2, dtype=np.uint8)
            inter[0::2] = np.clip(np.rint(arr.real * 127.5 + 127.5), 0, 255).astype(np.uint8)
            inter[1::2] = np.clip(np.rint(arr.imag * 127.5 + 127.5), 0, 255).astype(np.uint8)
            payload = inter.tobytes()
        self._send(client, _MSG_BY_FMT[fmt], STREAM_IQ, payload)
        client.sent_frames += 1


def _pack_int24(values: np.ndarray) -> bytes:
    raw = values.astype(np.int32) & 0xFFFFFF
    out = np.empty(raw.size * 3, dtype=np.uint8)
    out[0::3] = (raw & 0xFF).astype(np.uint8)
    out[1::3] = ((raw >> 8) & 0xFF).astype(np.uint8)
    out[2::3] = ((raw >> 16) & 0xFF).astype(np.uint8)
    return out.tobytes()
