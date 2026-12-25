"""SpyServer remote-source tests — against a fake SpyServer TCP server.

The fake server (real ``asyncio.start_server`` on an ephemeral port)
speaks the REAL SpyServer wire protocol (slice-104 rewrite, verified
live against OpenSpyServer 0.2.11's simulated device): 8-byte client
command headers (Hello=0/GetSetting=1/SetSetting=2/Ping=3), 20-byte
server message headers, DeviceInfo+ClientSync after Hello, IQ frames
on stream 1 by negotiated format. Same both-ends-tested strategy as
the fake Kiwi websocket server (ADR-006: CI never talks to live
receivers).
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
from typing import Any

import numpy as np
import pytest

from openwebrx_plus.sources import (
    SourceRegistry,
    SpyServerSource,
    parse_server_info,
)

# Wire constants mirrored from the client under test (kept local so a
# constant change forces a conscious test update).
CMD_HDR = "<II"  # client commands: cmd u32, body_size u32
CMD_HDR_SIZE = struct.calcsize(CMD_HDR)
MSG_HDR = "<IIIII"  # server messages: proto_id, packed_type, stream, seq, size
MSG_HDR_SIZE = struct.calcsize(MSG_HDR)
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
SETTING_DEVICE_CENTER = 207


def _msg(msg_id: int, stream_type: int, seq: int, body: bytes) -> bytes:
    return struct.pack(MSG_HDR, PROTOCOL_ID, msg_id, stream_type, seq, len(body)) + body


def _server_info_body(
    device_type: int = 2,  # Airspy HF+
    serial: int = 0x48463332,
    max_rate: int = 768_000,
    max_bw: int = 768_000,
    stages: int = 6,
    gain_stages: int = 9,
    max_gain_index: int = 8,
    min_freq: int = 9_000,
    max_freq: int = 31_000_000,
    resolution: int = 24,
    min_iq_decimation: int = 0,
    forced_format: int = 0,
) -> bytes:
    return struct.pack(
        "<12I",
        device_type, serial, max_rate, max_bw, stages, gain_stages,
        max_gain_index, min_freq, max_freq, resolution,
        min_iq_decimation, forced_format,
    )


def _client_sync_body(can_control: int = 1) -> bytes:
    # can_control, gain, device_centre, iq_centre, fft_centre,
    # min_iq, max_iq, min_fft, max_fft, flags
    return struct.pack("<10I", can_control, 0, 0, 0, 0, 0, 0, 0, 0, 1)


class FakeSpyServer:
    """Minimal SpyServer TCP server (protocol shape per ADR-006 / spyserver.py)."""

    def __init__(
        self,
        info_body: bytes | None = None,
        refuse: bool = False,
        frame_samples: int = 512,
        i_val: float = 0.25,
        q_val: float = -0.5,
    ) -> None:
        self.commands: list[tuple[int, bytes]] = []
        self.settings: dict[int, int] = {}
        self.setting_log: list[tuple[int, int]] = []
        self.configured = asyncio.Event()
        self.info_body = info_body if info_body is not None else _server_info_body()
        self.refuse = refuse
        self.frame_samples = frame_samples
        self.i_val = i_val
        self.q_val = q_val
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        # Live client connections — asyncio.Server.close() does NOT kick
        # established connections (unlike websockets' Server.close()), so
        # stop() must terminate them explicitly or wait_closed() blocks.
        self._writers: list[asyncio.StreamWriter] = []
        self._pumps: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handler, "127.0.0.1", 0)
        assert self.server.sockets is not None
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        # Kick every live client first (see _writers note), then close the
        # listener; wait_closed then sees the handlers unwind promptly.
        for writer in self._writers:
            writer.close()
        for pump in self._pumps:
            pump.cancel()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _send(self, writer: asyncio.StreamWriter, data: bytes) -> None:
        writer.write(data)
        await writer.drain()

    async def _handler(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        pump: asyncio.Task[None] | None = None
        self._writers.append(writer)
        seq = 0

        def next_seq() -> int:
            nonlocal seq
            seq += 1
            return seq

        try:
            while True:
                try:
                    header = await reader.readexactly(CMD_HDR_SIZE)
                except asyncio.IncompleteReadError:
                    return  # client went away
                cmd, body_size = struct.unpack(CMD_HDR, header)
                body = (
                    await reader.readexactly(body_size) if body_size else b""
                )
                self.commands.append((cmd, body))

                if cmd == CMD_HELLO:
                    if self.refuse:
                        return  # slam the door like a refusing server
                    await self._send(
                        writer, _msg(MSG_DEVICE_INFO, STREAM_CONTROL, next_seq(), self.info_body)
                    )
                    await self._send(
                        writer,
                        _msg(MSG_CLIENT_SYNC, STREAM_CONTROL, next_seq(), _client_sync_body()),
                    )
                elif cmd == CMD_GET_SETTING:
                    await self._send(
                        writer,
                        _msg(MSG_CLIENT_SYNC, STREAM_CONTROL, next_seq(), _client_sync_body()),
                    )
                elif cmd == CMD_SET_SETTING:
                    if len(body) >= 8:
                        setting, value = struct.unpack_from("<II", body)
                        self.settings[setting] = value
                        self.setting_log.append((setting, value))
                        if setting == SETTING_STREAMING_ENABLED and value != 0 and pump is None:
                            pump = asyncio.create_task(self._pump(writer))
                            self._pumps.append(pump)
                            self.configured.set()
                elif cmd == CMD_PING:
                    await self._send(
                        writer, _msg(MSG_PONG, STREAM_CONTROL, next_seq(), body)
                    )
        finally:
            self._writers.remove(writer)
            if pump is not None:
                pump.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    async def _pump(self, writer: asyncio.StreamWriter) -> None:
        fmt = self.settings.get(SETTING_IQ_FORMAT, 4)
        if fmt == 2:  # Int16
            samples = np.empty(self.frame_samples * 2, dtype=np.int16)
            samples[0::2] = int(round(self.i_val * 32767))
            samples[1::2] = int(round(self.q_val * 32767))
            payload = samples.tobytes()
            msg_id = 101
        else:  # Float32 (default in tests)
            samples = np.empty(self.frame_samples * 2, dtype=np.float32)
            samples[0::2] = self.i_val
            samples[1::2] = self.q_val
            payload = samples.tobytes()
            msg_id = 103
        seq = 0
        try:
            while True:
                await self._send(writer, _msg(msg_id, STREAM_IQ, seq, payload))
                seq += 1
                await asyncio.sleep(0.002)
        except (ConnectionError, OSError):
            return

    def command_bodies(self, msg_type: int) -> list[bytes]:
        return [body for t, body in self.commands if t == msg_type]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestSpyServerStream:
    async def test_streams_iq_and_configures(self) -> None:
        server = FakeSpyServer(i_val=0.25, q_val=-0.5, frame_samples=512)
        await server.start()
        gen: Any = None
        try:
            src = SpyServerSource(host="127.0.0.1", port=server.port, chunk_size=512)
            assert src.fixed_sample_rate == 768_000
            assert src.info.type == "spyserver"

            gen = src.spawn(center_freq=14_150_000, sample_rate=768_000)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)

            assert chunk.dtype == np.complex64
            assert chunk.shape == (512,)
            expected = np.full(512, 0.25 - 0.5j, dtype=np.complex64)
            np.testing.assert_allclose(chunk, expected, rtol=1e-6)

            # Runtime info + device discovery surfaced for the UI/tests.
            assert src.info.endpoint == f"127.0.0.1:{server.port}"
            assert src.device_info is not None
            assert src.device_info.device_name == "Airspy HF+ / Discovery"
            assert src.device_info.maximum_sample_rate == 768_000
            assert src.device_info.max_gain_index == 8

            await asyncio.sleep(0.25)  # recorder catch-up (flake-safe)
            hello = server.command_bodies(CMD_HELLO)
            assert hello, server.commands
            assert hello[0] == (
                struct.pack("<I", (2 << 24) | 1922)
                + b"openwebrx_plus (federation client)"
            )
            # Configure block (real-protocol settings): float32 IQ, full
            # rate (decimation 0), subband + device center, IQ-only mode,
            # streaming enabled last.
            assert server.settings[SETTING_IQ_FORMAT] == 4
            assert server.settings[SETTING_IQ_DECIMATION] == 0
            assert server.settings[SETTING_IQ_FREQUENCY] == 14_150_000
            assert server.settings[SETTING_DEVICE_CENTER] == 14_150_000
            assert server.settings[SETTING_STREAMING_MODE] == 1
            assert server.settings[SETTING_STREAMING_ENABLED] == 1
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_decimation_picked_for_narrow_rate(self) -> None:
        # An Airspy R2-class server: 10 Msps max, 8 decimation stages.
        server = FakeSpyServer(
            info_body=_server_info_body(
                device_type=1, max_rate=10_000_000, stages=8, max_bw=10_000_000,
                min_freq=24, max_freq=1_800_000_000,
            ),
            frame_samples=256,
        )
        await server.start()
        gen: Any = None
        try:
            # 625 kHz = 10 MHz >> 4 — an exact power-of-two division.
            src = SpyServerSource(
                host="127.0.0.1", port=server.port,
                sample_rate=625_000, chunk_size=256,
            )
            gen = src.spawn(center_freq=100_000_000, sample_rate=625_000)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            assert chunk.shape == (256,)
            await asyncio.sleep(0.25)
            assert server.settings[SETTING_IQ_DECIMATION] == 4
            assert src.device_info is not None
            assert src.device_info.device_name == "Airspy R2/Mini"
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_rate_mismatch_is_actionable(self) -> None:
        # RTL-SDR-class server (2.4 Msps max) can't produce 768 kHz
        # (achievable: 2.4M, 1.2M, 600k, 300k, 150k).
        server = FakeSpyServer(
            info_body=_server_info_body(
                device_type=3, max_rate=2_400_000, stages=4, max_bw=2_400_000,
            ),
        )
        await server.start()
        try:
            src = SpyServerSource(
                host="127.0.0.1", port=server.port, sample_rate=768_000
            )
            gen = src.spawn(center_freq=1090_000_000, sample_rate=768_000)
            with pytest.raises(RuntimeError, match="achievable rates"):
                await asyncio.wait_for(gen.__anext__(), timeout=5.0)
        finally:
            await server.stop()

    async def test_initial_gain_sent_at_connect(self) -> None:
        server = FakeSpyServer(frame_samples=128)
        await server.start()
        gen: Any = None
        try:
            src = SpyServerSource(
                host="127.0.0.1", port=server.port, chunk_size=128, gain=10.0
            )
            gen = src.spawn(center_freq=7_100_000, sample_rate=768_000, gain=10.0)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            await asyncio.sleep(0.25)
            # dB request clamped to the device's max gain index (8).
            assert server.settings[SETTING_GAIN] == 8
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_runtime_gain_latest_wins(self) -> None:
        server = FakeSpyServer(frame_samples=128)
        await server.start()
        gen: Any = None
        try:
            src = SpyServerSource(host="127.0.0.1", port=server.port, chunk_size=128)
            gen = src.spawn(center_freq=14_150_000, sample_rate=768_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)

            assert src.set_runtime_gain(6.0) is True
            assert src.set_runtime_gain(9.0) is True  # latest wins
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            await asyncio.sleep(0.25)
            gains = [v for s, v in server.setting_log if s == SETTING_GAIN]
            # 9 dB clamped to max index 8; the superseded 6.0 never sent.
            assert gains == [8]
            assert (SETTING_GAIN, 6) not in server.setting_log

            # None (auto) → leave device gain untouched on the wire.
            assert src.set_runtime_gain(None) is True
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            await asyncio.sleep(0.25)
            gains_after = [v for s, v in server.setting_log if s == SETTING_GAIN]
            assert gains_after == gains
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_runtime_frequency_forwards_set_iq_frequency(self) -> None:
        """Slice-15: set_runtime_frequency queues + dispatches a
        COMMAND_SET_IQ_FREQUENCY mid-stream (latest-wins).
        """
        server = FakeSpyServer(frame_samples=128)
        await server.start()
        gen: Any = None
        try:
            src = SpyServerSource(host="127.0.0.1", port=server.port, chunk_size=128)
            gen = src.spawn(center_freq=14_150_000, sample_rate=768_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)

            # Queue two retunes; only the latest should land on the wire.
            assert src.set_runtime_frequency(14_200_000) is True
            assert src.set_runtime_frequency(7_100_000) is True  # latest wins
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            await asyncio.sleep(0.25)

            # Runtime retune forwards both device-center and IQ-frequency
            # settings at the latest frequency only.
            assert (SETTING_DEVICE_CENTER, 7_100_000) in server.setting_log
            assert (SETTING_IQ_FREQUENCY, 7_100_000) in server.setting_log
            assert (SETTING_DEVICE_CENTER, 14_200_000) not in server.setting_log
            assert (SETTING_IQ_FREQUENCY, 14_200_000) not in server.setting_log
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_runtime_frequency_rejects_non_positive(self) -> None:
        """Negative or zero hz is rejected without touching the queue."""
        src = SpyServerSource(host="sdr.example.com", port=5555)
        assert src.set_runtime_frequency(0) is False
        assert src.set_runtime_frequency(-1_000) is False
        # Queue must be empty (no spurious COMMAND_SET_IQ_FREQUENCY on
        # the next spawn that would override the explicit center).
        assert src._freq_q.empty()

    async def test_runtime_frequency_pre_spawn_queues_for_connect(self) -> None:
        """A pre-spawn set_runtime_frequency queues the new center for
        immediate dispatch on connect — same protocol as runtime gain."""
        server = FakeSpyServer(frame_samples=128)
        await server.start()
        gen: Any = None
        try:
            src = SpyServerSource(host="127.0.0.1", port=server.port, chunk_size=128)
            # Pre-spawn: queue a different center than the spawn arg.
            assert src.set_runtime_frequency(21_070_000) is True
            gen = src.spawn(center_freq=14_150_000, sample_rate=768_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            await asyncio.sleep(0.25)
            # The runtime queue is drained at the top of the first loop
            # iteration, so the queued retune lands alongside the initial
            # configure block.
            assert (SETTING_DEVICE_CENTER, 21_070_000) in server.setting_log
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_server_close_refuses_session(self) -> None:
        server = FakeSpyServer(refuse=True)
        await server.start()
        try:
            src = SpyServerSource(host="127.0.0.1", port=server.port)
            gen = src.spawn(center_freq=14_150_000, sample_rate=768_000)
            with pytest.raises(RuntimeError, match="DeviceInfo"):
                await asyncio.wait_for(gen.__anext__(), timeout=5.0)
        finally:
            await server.stop()

    async def test_server_close_ends_stream_cleanly(self) -> None:
        server = FakeSpyServer(frame_samples=256)
        await server.start()
        try:
            src = SpyServerSource(host="127.0.0.1", port=server.port, chunk_size=256)
            gen = src.spawn(center_freq=7_100_000, sample_rate=768_000)
            try:
                chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)
                assert chunk.shape == (256,)
                await server.stop()  # kicks the connection
                with pytest.raises(StopAsyncIteration):
                    await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            finally:
                await gen.aclose()
        finally:
            await server.stop()

    async def test_unreachable_server_raises(self) -> None:
        port = _free_port()  # nothing listening — connection refused
        src = SpyServerSource(host="127.0.0.1", port=port, connect_timeout=2.0)
        gen = src.spawn(14_150_000, 768_000)
        with pytest.raises(RuntimeError, match="cannot reach SpyServer"):
            await asyncio.wait_for(gen.__anext__(), timeout=6.0)


class TestSpyServerConfigValidation:
    def test_host_required(self) -> None:
        with pytest.raises(ValueError, match="host is required"):
            SpyServerSource(host="")

    def test_bad_port_rejected(self) -> None:
        with pytest.raises(ValueError, match="port"):
            SpyServerSource(host="sdr.example.com", port=70_000)

    def test_tiny_rate_rejected(self) -> None:
        with pytest.raises(ValueError, match="sample_rate"):
            SpyServerSource(host="sdr.example.com", sample_rate=100)

    def test_negative_gain_rejected(self) -> None:
        with pytest.raises(ValueError, match="gain"):
            SpyServerSource(host="sdr.example.com", gain=-3.0)


class TestSpyServerWire:
    def test_parse_server_info_full(self) -> None:
        body = _server_info_body(
            device_type=2, serial=42, max_rate=768_000, max_bw=660_480,
            stages=6, gain_stages=9, max_gain_index=8, min_freq=9_000,
            max_freq=31_000_000, resolution=24, forced_format=0,
        )
        info = parse_server_info(body)
        assert info.device_type == 2
        assert info.device_serial == 42
        assert info.maximum_sample_rate == 768_000
        assert info.maximum_bandwidth == 660_480
        assert info.decimation_stage_count == 6
        assert info.gain_stage_count == 9
        assert info.max_gain_index == 8
        assert info.minimum_frequency == 9_000
        assert info.maximum_frequency == 31_000_000
        assert info.resolution == 24
        assert info.forced_iq_format == 0

    def test_parse_server_info_truncated(self) -> None:
        with pytest.raises(ValueError, match="too short"):
            parse_server_info(b"\x02\x00\x00\x00\x2a")

    def test_parse_server_info_tolerates_trailing_bytes(self) -> None:
        # Real bodies are exactly 48 bytes; extra trailing bytes are ignored.
        body = _server_info_body() + b"TRAILING"
        info = parse_server_info(body)
        assert info.maximum_sample_rate == 768_000

    def test_pick_decimation_exact(self) -> None:
        from openwebrx_plus.sources.spyserver import pick_decimation

        assert pick_decimation(768_000, 768_000, 6) == (0, 768_000)
        assert pick_decimation(625_000, 10_000_000, 8) == (4, 625_000)
        assert pick_decimation(75_000, 2_400_000, 5) == (5, 75_000)

    def test_pick_decimation_closest_when_impossible(self) -> None:
        from openwebrx_plus.sources.spyserver import pick_decimation

        # 768k on a 2.4M device: 600k (k=2) is closest.
        assert pick_decimation(768_000, 2_400_000, 4) == (2, 600_000)
        # Stage cap respected: only k=0 is available.
        assert pick_decimation(100_000, 2_400_000, 0) == (0, 2_400_000)


class TestSpyServerRegistry:
    def test_manifest_registered_as_remote(self) -> None:
        m = SourceRegistry.get_manifest("spyserver")
        assert m is not None
        assert m.hardware_required is False  # remote receiver, no local hardware
        assert m.default_sample_rate == 768_000
        assert m.gain_range == (0.0, 48.0)

    def test_registry_creates_spyserver_source(self) -> None:
        src = SourceRegistry.create(
            "spyserver", host="sdr.example.com", port=5555, sample_rate=768_000
        )
        assert isinstance(src, SpyServerSource)
        assert src.info.type == "spyserver"
        assert src.fixed_sample_rate == 768_000
