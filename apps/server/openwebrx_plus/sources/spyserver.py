"""SpyServer remote source — Airspy's network SDR protocol client (ADR-006).

SpyServer is Airspy's free remote-SDR server: one machine runs
``spyserver`` attached to an Airspy HF+ / Discovery / R2 or an RTL-SDR,
and clients listen over TCP. It is THE dominant protocol for public HF
receivers outside the KiwiSDR world.

How it maps onto the Source contract:

  * We request the IQ stream (float32 unless the device forces a format)
    at a decimation the user picks via ``sample_rate`` — all OUR pycsdr
    chains (waterfall + demodulators) then run locally, exactly like a
    local SDR.
  * SpyServer rates are always ``device_max_rate / 2**decimation``. The
    client picks the decimation that hits the requested rate EXACTLY and
    refuses (with an actionable message listing the achievable rates)
    when it can't. Default 768 kHz matches an HF+ / Discovery server at
    full rate; use 2 400 000 for RTL-SDR servers.
  * ``fixed_sample_rate`` advertises the requested rate so the
    ReceiverSession builds its chains for it before spawn.
  * Runtime gain (slice-4.7 ``RuntimeGainSource``): queued and applied
    between chunks as SetSetting(gain index) — latest-wins, same pattern
    as rtl_tcp. Runtime frequency (slice-15) similarly forwards
    SetSetting(device-center + IQ-frequency).

Wire protocol (v2, verified against a real OpenSpyServer 0.2.11
simulated device in slice-104; format per the clean-room capture in
OpenSpyServer's docs/SPYSERVER_WIRE.md):

  * Client commands: 8-byte header ``<II`` (cmd u32, body_size u32).
    CmdHello=0 (u32 client version with major=2 in the top byte + UTF-8
    client name), CmdGetSetting=1 (u32 setting), CmdSetSetting=2
    (u32 setting, u32 value), CmdPing=3 (8-byte payload).
  * Setting IDs: 0=streaming mode (1=IQ only, 5=FFT+IQ), 1=streaming
    enabled, 2=gain index, 100=IQ format (1=Uint8, 2=Int16, 3=Int24,
    4=Float32), 101=IQ subband frequency, 102=IQ decimation,
    103=IQ digital gain dB, 201=FFT frequency, 207=device center freq.
  * Server messages: 20-byte header ``<IIIII`` (protocol_id, packed_type
    (msg_id low 16 bits, gain/flags high 16), stream_type, sequence,
    body_size). Stream 0 control: msg 0=DeviceInfo (48 B, 12×u32),
    msg 1=ClientSync (40 B, 10×u32), msg 2=Pong. Stream 1 IQ:
    msg 100/101/102/103 by format. Stream 4: msg 301 FFT (ignored —
    we compute FFT locally from IQ).
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field

import numpy as np
import structlog

from .base import SourceInfo

log = structlog.get_logger(__name__)

# --- Protocol literals (verified slice-104 vs OpenSpyServer 0.2.11 sim) ----
_PROTOCOL_ID = (2 << 24) | 1922  # stamped in server message headers
_CLIENT_VERSION = (2 << 24) | 1922  # Hello body version (major must be 2)
_DEFAULT_CLIENT_NAME = "openwebrx_plus (federation client)"
_CMD_HEADER_FMT = "<II"  # client commands: cmd, body_size
_CMD_HEADER_SIZE = struct.calcsize(_CMD_HEADER_FMT)
_MSG_HEADER_FMT = "<IIIII"  # server messages: proto_id, packed_type, stream, seq, size
_MSG_HEADER_SIZE = struct.calcsize(_MSG_HEADER_FMT)

_CMD_HELLO = 0
_CMD_GET_SETTING = 1
_CMD_SET_SETTING = 2
_CMD_PING = 3

_SETTING_STREAMING_MODE = 0
_SETTING_STREAMING_ENABLED = 1
_SETTING_GAIN = 2
_SETTING_IQ_FORMAT = 100
_SETTING_IQ_FREQUENCY = 101
_SETTING_IQ_DECIMATION = 102
_SETTING_DEVICE_CENTER = 207

_MODE_IQ_ONLY = 1

_STREAM_CONTROL = 0
_STREAM_IQ = 1
_STREAM_FFT = 4

_MSG_DEVICE_INFO = 0
_MSG_CLIENT_SYNC = 1
_MSG_PONG = 2
_IQ_MSG_IDS = (100, 101, 102, 103)  # Uint8, Int16, Int24, Float32

_FMT_UINT8 = 1
_FMT_INT16 = 2
_FMT_INT24 = 3
_FMT_FLOAT32 = 4

_PING_INTERVAL_S = 4.0

# Device types reported by SERVER_INFO (stock SpyServer numbering).
_DEVICE_AIRSPY_ONE = 1
_DEVICE_AIRSPY_HF = 2
_DEVICE_RTLSDR = 3
_DEVICE_NAMES = {
    _DEVICE_AIRSPY_ONE: "Airspy R2/Mini",
    _DEVICE_AIRSPY_HF: "Airspy HF+ / Discovery",
    _DEVICE_RTLSDR: "RTL-SDR",
}


@dataclass(frozen=True)
class SpyServerDeviceInfo:
    """Parsed DeviceInfo message — what the remote server is running."""

    device_type: int
    device_serial: int
    maximum_sample_rate: int
    maximum_bandwidth: int
    decimation_stage_count: int
    gain_stage_count: int
    max_gain_index: int
    minimum_frequency: int
    maximum_frequency: int
    resolution: int
    min_iq_decimation: int
    forced_iq_format: int

    @property
    def device_name(self) -> str:
        return _DEVICE_NAMES.get(self.device_type, f"device #{self.device_type}")


_INFO_FMT = "<12I"
_INFO_SIZE = struct.calcsize(_INFO_FMT)  # 48


def parse_server_info(body: bytes) -> SpyServerDeviceInfo:
    """Decode a DeviceInfo body (48 bytes, 12 little-endian u32)."""
    if len(body) < _INFO_SIZE:
        raise ValueError(
            f"SERVER_INFO body too short: {len(body)} bytes (expected >= {_INFO_SIZE})"
        )
    (
        device_type,
        device_serial,
        maximum_sample_rate,
        maximum_bandwidth,
        decimation_stage_count,
        gain_stage_count,
        max_gain_index,
        minimum_frequency,
        maximum_frequency,
        resolution,
        min_iq_decimation,
        forced_iq_format,
    ) = struct.unpack(_INFO_FMT, body[:_INFO_SIZE])
    return SpyServerDeviceInfo(
        device_type=device_type,
        device_serial=device_serial,
        maximum_sample_rate=maximum_sample_rate,
        maximum_bandwidth=maximum_bandwidth,
        decimation_stage_count=decimation_stage_count,
        gain_stage_count=gain_stage_count,
        max_gain_index=max_gain_index,
        minimum_frequency=minimum_frequency,
        maximum_frequency=maximum_frequency,
        resolution=resolution,
        min_iq_decimation=min_iq_decimation,
        forced_iq_format=forced_iq_format,
    )


def pick_decimation(
    target_rate: int, max_rate: int, stage_count: int
) -> tuple[int, int]:
    """Choose the decimation whose rate hits ``target_rate`` exactly.

    SpyServer rates are ``max_rate >> k`` for k in 0..stage_count. Returns
    ``(k, actual_rate)``; when no k matches, returns the CLOSEST k and its
    rate — the caller decides whether close is good enough (we don't).
    """
    best_k, best_rate, best_err = 0, max_rate, abs(max_rate - target_rate)
    for k in range(0, stage_count + 1):
        rate = max_rate >> k
        err = abs(rate - target_rate)
        if err < best_err:
            best_k, best_rate, best_err = k, rate, err
    return best_k, best_rate


def _decode_iq(body: bytes, msg_id: int) -> np.ndarray:
    """Decode one SpyServer IQ body (interleaved pairs) to complex64.

    ``msg_id`` carries the format: 100=Uint8, 101=Int16, 102=Int24,
    103=Float32."""
    if msg_id == 100:
        raw = np.frombuffer(body, dtype=np.uint8).astype(np.float32)
        pairs = raw.reshape(-1, 2)
        return ((pairs[:, 0] - 127.5) / 127.5 + 1j * (pairs[:, 1] - 127.5) / 127.5).astype(
            np.complex64
        )
    if msg_id == 101:
        raw = np.frombuffer(body, dtype="<i2").astype(np.float32) / 32768.0
        return (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)
    if msg_id == 102:
        raw24: np.ndarray = np.frombuffer(body, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        combined: np.ndarray = raw24[:, 0] | (raw24[:, 1] << 8) | (raw24[:, 2] << 16)
        signed: np.ndarray = np.where(
            combined >= 1 << 23, combined - (1 << 24), combined
        ).astype(np.float32) / 8388608.0
        # signed is interleaved I,Q ints already in sample order.
        result24: np.ndarray = (signed[0::2] + 1j * signed[1::2]).astype(np.complex64)
        return result24
    # Float32 (msg_id 103): direct complex64 view, LE real-first.
    return np.frombuffer(body, dtype=np.complex64).copy()


@dataclass
class SpyServerSource:
    """A remote SpyServer receiver as a Source (ADR-006 Tier A).

    Args:
        host: SpyServer hostname or IP (no scheme).
        port: SpyServer TCP port (default 5555).
        sample_rate: requested IQ rate in Hz. Must be exactly
            ``device_max_rate / 2**k`` for some decimation the server
            supports — 768 000 (default) matches an HF+ / Discovery
            server at full rate; 2 400 000 for RTL-SDR servers.
        gain: initial gain in dB sent at connect time (None = leave the
            device's gain/AGC as-is). Mapped to the nearest gain index.
        user: client identification sent in the HELLO — public servers
            are volunteer-run; identify honestly (ADR-006 etiquette).
        chunk_size: complex samples per yielded chunk.
        connect_timeout: seconds to wait for TCP connect + handshake.
    """

    host: str
    port: int = 5555
    sample_rate: int = 768_000
    gain: float | None = None
    user: str = _DEFAULT_CLIENT_NAME
    chunk_size: int = 65536
    connect_timeout: float = 10.0
    info: SourceInfo = field(default_factory=lambda: SourceInfo(
        type="spyserver",
        label="SpyServer (remote)",
        sample_rate=768_000,
    ))
    # Populated by spawn() after DeviceInfo arrives (tests read it).
    device_info: SpyServerDeviceInfo | None = field(
        default=None, init=False, repr=False
    )
    # Whether the server granted radio control (ClientSync.can_control).
    _can_control: bool = field(default=False, init=False, repr=False)
    # Runtime gain channel (slice-4.7) — consumed between chunks by the
    # stream loop; latest-wins. Created via default_factory so spawn()
    # can drain it from the very first iteration.
    _gain_q: asyncio.Queue[float | None] = field(
        default_factory=lambda: asyncio.Queue(maxsize=1), init=False, repr=False
    )
    # Runtime center-frequency channel (slice-15) — same pattern as
    # ``_gain_q``: latest-wins, applied between chunks via SetSetting
    # device-center + IQ-frequency.
    _freq_q: asyncio.Queue[int] = field(
        default_factory=lambda: asyncio.Queue(maxsize=1), init=False, repr=False
    )

    def __post_init__(self) -> None:
        if not self.host:
            raise ValueError("host is required (the SpyServer address)")
        if not (1 <= self.port <= 65535):
            raise ValueError(f"port must be 1-65535, got {self.port}")
        if self.sample_rate < 1000:
            raise ValueError(f"sample_rate must be >= 1000, got {self.sample_rate}")
        if self.chunk_size < 1:
            raise ValueError("chunk_size must be >= 1")
        if self.connect_timeout <= 0:
            raise ValueError("connect_timeout must be > 0")
        if self.gain is not None and self.gain < 0:
            raise ValueError("gain must be >= 0 dB or None (auto)")
        # Advertised to ReceiverSession.start() so the DSP chains are
        # built for the rate the server will actually stream at (the
        # rate contract is enforced in spawn() — see pick_decimation).
        self.fixed_sample_rate: int = self.sample_rate

    # -- wire helpers --------------------------------------------------------

    def _command(
        self, writer: asyncio.StreamWriter, cmd: int, body: bytes = b""
    ) -> None:
        """Queue one client command (8-byte header; caller drains)."""
        writer.write(struct.pack(_CMD_HEADER_FMT, cmd, len(body)) + body)

    def _set_setting(
        self, writer: asyncio.StreamWriter, setting: int, value: int
    ) -> None:
        """Queue one SetSetting command (u32 setting, u32 value)."""
        self._command(
            writer, _CMD_SET_SETTING, struct.pack("<II", setting, value & 0xFFFFFFFF)
        )

    async def _read_message(
        self, reader: asyncio.StreamReader
    ) -> tuple[int, int, int, int, bytes]:
        """Read one framed server message.

        Returns (msg_id, stream_type, sequence, packed_type, body).
        """
        header = await reader.readexactly(_MSG_HEADER_SIZE)
        _proto_id, packed_type, stream_type, seq, body_size = struct.unpack(
            _MSG_HEADER_FMT, header
        )
        body = await reader.readexactly(body_size) if body_size else b""
        return packed_type & 0xFFFF, stream_type, seq, packed_type, body

    async def _await_message(
        self,
        reader: asyncio.StreamReader,
        stream_type: int,
        msg_id: int,
        wait_secs: float,
        what: str,
    ) -> bytes:
        """Read until the wanted (stream_type, msg_id) arrives; skip the rest."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_secs
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise RuntimeError(
                    f"SpyServer {self.host}:{self.port} did not send {what} "
                    f"within {wait_secs:.0f}s"
                )
            try:
                got_id, got_stream, _seq, _packed, body = await asyncio.wait_for(
                    self._read_message(reader), timeout=remaining
                )
            except (TimeoutError, asyncio.IncompleteReadError) as exc:
                raise RuntimeError(
                    f"SpyServer {self.host}:{self.port} closed the connection "
                    f"while waiting for {what}"
                ) from exc
            if got_stream == stream_type and got_id == msg_id:
                return body
            # Pong / sync chatter while handshaking: tolerated.

    def _gain_index(self, gain_db: float) -> int:
        """Map a dB gain request to the nearest valid gain index."""
        dev = self.device_info
        max_idx = dev.max_gain_index if dev is not None else 8
        return max(0, min(max_idx, int(round(gain_db))))

    async def spawn(
        self,
        center_freq: int,
        sample_rate: int,
        gain: float | None = None,
    ) -> AsyncGenerator[np.ndarray, None]:
        """Stream complex64 IQ from the SpyServer's IQ stream."""
        if sample_rate != self.sample_rate:
            log.warning(
                "spyserver sample_rate mismatch — session did not adopt "
                "fixed_sample_rate?",
                requested=sample_rate,
                source_rate=self.sample_rate,
            )

        object.__setattr__(
            self,
            "info",
            SourceInfo(
                type="spyserver",
                label=f"SpyServer {self.host}:{self.port}",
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
                f"cannot reach SpyServer {self.host}:{self.port}: {exc}"
            ) from exc

        self._can_control = False
        try:
            # 1. Handshake: Hello (client version major=2 + name), then the
            #    server pushes DeviceInfo + ClientSync.
            hello_body = struct.pack("<I", _CLIENT_VERSION) + self.user.encode("utf-8")
            self._command(writer, _CMD_HELLO, hello_body)
            await writer.drain()
            dev = parse_server_info(
                await self._await_message(
                    reader, _STREAM_CONTROL, _MSG_DEVICE_INFO,
                    self.connect_timeout, "DeviceInfo",
                )
            )
            self.device_info = dev
            sync_body = await self._await_message(
                reader, _STREAM_CONTROL, _MSG_CLIENT_SYNC,
                self.connect_timeout, "ClientSync",
            )
            if len(sync_body) >= 4:
                self._can_control = struct.unpack_from("<I", sync_body, 0)[0] != 0

            # 2. Rate contract: exact match or actionable failure.
            decimation, actual_rate = pick_decimation(
                self.sample_rate, dev.maximum_sample_rate,
                dev.decimation_stage_count,
            )
            if actual_rate != self.sample_rate:
                achievable = [
                    dev.maximum_sample_rate >> k
                    for k in range(0, dev.decimation_stage_count + 1)
                ]
                raise RuntimeError(
                    f"SpyServer {self.host}:{self.port} ({dev.device_name}) "
                    f"cannot produce {self.sample_rate} Hz — achievable rates: "
                    f"{achievable}. Set source_kwargs.sample_rate to one of "
                    f"them (768000 matches an HF+ server at full rate)."
                )

            # 3. Configure the IQ stream (enable LAST).
            iq_format = dev.forced_iq_format or _FMT_FLOAT32
            center_u32 = int(center_freq) & 0xFFFFFFFF
            self._set_setting(writer, _SETTING_IQ_FORMAT, iq_format)
            self._set_setting(writer, _SETTING_IQ_DECIMATION, decimation)
            self._set_setting(writer, _SETTING_IQ_FREQUENCY, center_u32)
            self._set_setting(writer, _SETTING_DEVICE_CENTER, center_u32)
            self._set_setting(writer, _SETTING_STREAMING_MODE, _MODE_IQ_ONLY)
            initial_gain = gain if gain is not None else self.gain
            if initial_gain is not None:
                self._set_setting(writer, _SETTING_GAIN, self._gain_index(initial_gain))
            self._set_setting(writer, _SETTING_STREAMING_ENABLED, 1)
            await writer.drain()
            log.info(
                "spyserver streaming",
                endpoint=f"{self.host}:{self.port}",
                device=dev.device_name,
                serial=dev.device_serial,
                center_freq=center_freq,
                sample_rate=actual_rate,
                decimation=decimation,
                iq_format=iq_format,
                can_control=self._can_control,
            )

            # 4. Read loop: decode IQ frames (stream 1) into chunk_size
            #    complex64 chunks; control chatter updates state.
            pending: list[np.ndarray] = []
            pending_n = 0
            last_ping = asyncio.get_running_loop().time()
            while True:
                # Runtime gain requests (slice-4.7): latest-wins, applied
                # between chunks so the hot path never blocks.
                while True:
                    try:
                        req = self._gain_q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if req is not None:
                        self._set_setting(writer, _SETTING_GAIN, self._gain_index(req))
                        await writer.drain()
                        log.debug(
                            "spyserver runtime gain applied",
                            endpoint=f"{self.host}:{self.port}",
                            gain=req,
                        )
                    # None (auto): leave the device gain as-is (no wire verb).
                # Runtime frequency requests (slice-15): latest-wins.
                while True:
                    try:
                        hz = self._freq_q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    hz_u32 = int(hz) & 0xFFFFFFFF
                    self._set_setting(writer, _SETTING_DEVICE_CENTER, hz_u32)
                    self._set_setting(writer, _SETTING_IQ_FREQUENCY, hz_u32)
                    await writer.drain()
                    log.info(
                        "spyserver runtime tune forwarded",
                        endpoint=f"{self.host}:{self.port}",
                        center_freq=hz,
                    )
                now = asyncio.get_running_loop().time()
                if now - last_ping >= _PING_INTERVAL_S:
                    last_ping = now
                    self._command(
                        writer, _CMD_PING,
                        struct.pack("<Q", int(now * 1_000_000_000)),
                    )
                    await writer.drain()
                try:
                    msg_id, stream_type, _seq, _packed, body = await self._read_message(
                        reader
                    )
                except asyncio.IncompleteReadError:
                    log.info(
                        "spyserver closed the connection",
                        endpoint=f"{self.host}:{self.port}",
                    )
                    return
                if stream_type == _STREAM_IQ and msg_id in _IQ_MSG_IDS:
                    samples = _decode_iq(body, msg_id)
                    if samples.size:
                        pending.append(samples)
                        pending_n += int(samples.size)
                    while pending_n >= self.chunk_size:
                        joined = (
                            pending[0]
                            if len(pending) == 1
                            else np.concatenate(pending)
                        )
                        chunk = joined[: self.chunk_size]
                        rest = joined[self.chunk_size :]
                        pending = [rest] if rest.size else []
                        pending_n = int(rest.size)
                        yield np.ascontiguousarray(chunk, dtype=np.complex64)
                elif (
                    stream_type == _STREAM_CONTROL
                    and msg_id == _MSG_CLIENT_SYNC
                    and len(body) >= 4
                ):
                    self._can_control = struct.unpack_from("<I", body, 0)[0] != 0
                # FFT (stream 4), Pong and other control chatter: tolerated.
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    def set_runtime_gain(self, gain_db: float | None) -> bool:
        """Queue a runtime gain change (latest-wins; applied between chunks).

        Returns True (always queueable — even before the stream starts,
        the value applies right after connect via the initial-gain path).
        """
        with contextlib.suppress(asyncio.QueueEmpty):
            self._gain_q.get_nowait()
        self._gain_q.put_nowait(None if gain_db is None else float(gain_db))
        return True

    def set_runtime_frequency(self, hz: int) -> bool:
        """Queue a runtime center-frequency change (slice-15).

        Forwards SetSetting(device-center + IQ-frequency) mid-stream so
        the remote SpyServer physically retunes its SDR. Returns True
        (always queueable — even before the stream starts, the value
        applies right after connect alongside the initial configure).
        """
        if hz <= 0:
            return False
        with contextlib.suppress(asyncio.QueueEmpty):
            self._freq_q.get_nowait()
        self._freq_q.put_nowait(int(hz))
        return True

    async def close(self) -> None:
        return None
