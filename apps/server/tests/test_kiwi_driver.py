"""KiwiSDR remote-source tests — against a fake Kiwi websocket server.

The fake server (real ``websockets.serve`` on an ephemeral port) codifies
the *real* KiwiSDR protocol flow (verified live 2026-12-25 against
boomerthedog.com's Kiwi-family server): client sends ``WHO`` +
``SET auth t=kiwi p=#``; server replies with binary ``MSG`` frames
(``badp=0``); client tunes with ``SET mod=IQ``; server announces
``MSG audio_rate=<n>``; client confirms ``SET AR OK in=<n> out=<rate>``;
IQ then streams as SND-tagged binary frames (20-byte header, BE
int16 — the real stock layout, corrected slice-120). (An earlier
version of this fake codified guessed literals — root-path socket,
``SET auth t=<unix>``, client-initiated ``SET AR out=`` — that no real
server accepts; live bring-up corrected both sides.)

The client first tries ``GET /VER`` for the connection stamp; against
this fake (websocket-only server) that falls back to a millisecond
timestamp, exactly like the browser client, and the SND path is asserted
in the tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct

import numpy as np
import pytest
import websockets
from websockets.asyncio.server import Server, ServerConnection
from websockets.exceptions import ConnectionClosed

from openwebrx_plus.sources import KiwiSdrSource, SourceRegistry


class FakeKiwiServer:
    """Minimal KiwiSDR websocket server (protocol shape per ADR-006)."""

    def __init__(
        self,
        i_val: int = 10000,
        q_val: int = -20000,
        frame_samples: int = 256,
        proposal_rate: int = 12_000,
        badp_value: str = "0",
        too_busy_after: int | None = None,
        badp_first: bool = False,
        redirect_first: bool = False,
        drop_first_conn_after: int | None = None,
        badp_mid_stream_after: int | None = None,
    ) -> None:
        self.badp_value = badp_value
        self.badp_first = badp_first
        self.redirect_first = redirect_first
        self.drop_first_conn_after = drop_first_conn_after
        self.badp_mid_stream_after = badp_mid_stream_after
        self.too_busy_after = too_busy_after
        self._conn_no = 0
        self.messages: list[str] = []
        self.paths: list[str] = []
        self.tuned = asyncio.Event()
        self.ar_ok = asyncio.Event()
        self.i_val = i_val
        self.q_val = q_val
        self.frame_samples = frame_samples
        self.proposal_rate = proposal_rate
        self.server: Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await websockets.serve(self._handler, "127.0.0.1", 0)
        assert self.server.sockets is not None
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _handler(self, ws: ServerConnection) -> None:
        self.paths.append(ws.request.path)
        self._conn_no += 1
        conn_no = self._conn_no
        pump = asyncio.create_task(self._pump(ws, conn_no))
        try:
            async for message in ws:
                if isinstance(message, str):
                    self.messages.append(message)
                    if message.startswith("SET auth ") and self.redirect_first and conn_no == 1:
                        from urllib.parse import quote

                        target = quote(f"http://127.0.0.1:{self.port}", safe="")
                        await ws.send(f"MSG redirect={target}".encode())
                        await ws.close()
                        return
                    if message.startswith("SET auth "):
                        # Real servers announce sample_rate first (the
                        # official client fires its setup burst on it) —
                        # except some (websdr.heppen.be) send badp first
                        # (slice-120 badp_first variant).
                        if self.badp_first:
                            await ws.send(f"MSG badp={self.badp_value}".encode())
                            await ws.send(b"MSG sample_rate=12000")
                        else:
                            await ws.send(b"MSG sample_rate=12000")
                            await ws.send(b"MSG client_public_ip=127.0.0.1")
                            await ws.send(f"MSG badp={self.badp_value}".encode())
                    elif message.startswith("SET mod="):
                        self.tuned.set()
                        await ws.send(
                            f"MSG audio_init=0 audio_rate={self.proposal_rate} "
                            f"sample_rate={self.proposal_rate}".encode()
                        )
                    elif message.startswith("SET AR OK"):
                        self.ar_ok.set()
                else:
                    self.messages.append(f"<binary {len(message)}>")
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump

    async def _pump(self, ws: ServerConnection, conn_no: int = 1) -> None:
        await self.tuned.wait()
        await self.ar_ok.wait()
        samples = np.empty(self.frame_samples * 2, dtype=np.int16)
        samples[0::2] = self.i_val
        samples[1::2] = self.q_val
        # Real Kiwi SND frames (both dialects, slice-120): "SND" + flags
        # + u32 LE seq + smeter BE + 10B subheader + BE int16 payload.
        payload = samples.astype(">i2").tobytes()
        seq = 0
        try:
            while True:
                header = (
                    b"SND"
                    + bytes([0x08])  # flags: MODE_IQ, big-endian payload
                    + struct.pack("<I", seq)
                    + b"\x00\x00"
                    + b"\x00" * 10
                )
                await ws.send(header + payload)
                seq += 1
                if self.too_busy_after is not None and seq >= self.too_busy_after:
                    await ws.send(b"MSG too_busy=0")
                    return
                if (
                    self.badp_mid_stream_after is not None
                    and seq >= self.badp_mid_stream_after
                ):
                    await ws.send(b"MSG badp=5")
                    await asyncio.sleep(0.05)
                    return
                if (
                    conn_no == 1
                    and self.drop_first_conn_after is not None
                    and seq >= self.drop_first_conn_after
                ):
                    await ws.close()
                    return
                await asyncio.sleep(0.002)
        except ConnectionClosed:
            return


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestKiwiSdrSource:
    async def test_streams_iq_and_negotiates(self) -> None:
        server = FakeKiwiServer(i_val=10000, q_val=-20000, frame_samples=256)
        await server.start()
        gen = None
        try:
            # wf_companion explicitly on here to pin its wire behavior
            # (slice-123 made it default-off after the heppen A/B).
            src = KiwiSdrSource(
                host="127.0.0.1", port=server.port, chunk_size=512, wf_companion=True
            )
            assert src.fixed_sample_rate == 12_000
            assert src.info.type == "kiwi"

            gen = src.spawn(center_freq=14_207_000, sample_rate=12_000)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)

            assert chunk.dtype == np.complex64
            assert chunk.shape == (512,)
            expected = np.full(512, (10000 - 20000j) / 32768, dtype=np.complex64)
            np.testing.assert_allclose(chunk, expected, rtol=1e-6)
            # Runtime info carries the endpoint for the UI.
            assert src.info.endpoint == f"127.0.0.1:{server.port}"

            await asyncio.sleep(0.25)  # let the recorder flush (flake-safe)
            # Official-client sequence (slice-102): auth only on open —
            # no greeting, no WHO — then the setup burst on sample_rate.
            # Slice-120: the W/F companion legitimately sends its own
            # greeting ("SERVER DE CLIENT openwebrx.js W/F"); the SND
            # socket itself must still carry no greeting.
            assert not any(m.startswith("WHO") for m in server.messages)
            assert not any(m == "SERVER DE CLIENT openwebrx.js SND" for m in server.messages)
            assert any(m == "SERVER DE CLIENT openwebrx.js W/F" for m in server.messages)
            assert any(p.endswith("/W/F") for p in server.paths)
            assert "SET auth t=kiwi p=#" in server.messages
            assert "SET squelch=0 max=0" in server.messages
            assert any(m.startswith("SET ident_user=") for m in server.messages)
            # SND socket path carries the connection stamp.
            assert server.paths and server.paths[0].startswith("/ws/kiwi/") and server.paths[0].endswith("/SND")
            mod_msgs = [m for m in server.messages if m.startswith("SET mod=")]
            assert mod_msgs, server.messages
            assert "freq=14207.000" in mod_msgs[0]  # kHz, 3 decimals (official %.3f)
            assert "low_cut=-6000" in mod_msgs[0]  # full 12 kHz band
            assert "high_cut=6000" in mod_msgs[0]
            # The client confirms the server's announced audio_rate; it does
            # not send a rate request of its own.
            assert "SET AR OK in=12000 out=12000" in server.messages
            assert not any(m.startswith("SET AR out=") for m in server.messages)
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_connect_disables_ws_pings(self, monkeypatch) -> None:
        """Slice-120: fork WS stacks never pong — the library's default
        20s ping + 20s timeout killed boomerthedog connections at ~40s
        ('sent 1011 keepalive ping timeout') despite app keepalive."""
        server = FakeKiwiServer(frame_samples=256)
        await server.start()
        captured: dict = {}
        real_connect = websockets.connect

        def spy(uri, **kwargs):
            captured.update(kwargs)
            return real_connect(uri, **kwargs)

        monkeypatch.setattr(websockets, "connect", spy)
        gen = None
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            assert captured.get("ping_interval") is None
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    def test_parse_ext_api(self) -> None:
        from openwebrx_plus.sources.kiwi import _parse_ext_api

        assert _parse_ext_api("status=active\next_api=0\nusers=1\n") == 0
        assert _parse_ext_api("ext_api=4\n") == 4
        assert _parse_ext_api("status=active\n") is None
        assert _parse_ext_api("ext_api=abc\n") is None

    async def test_badp_before_sample_rate_still_bursts(self) -> None:
        """Slice-120 (heppen.be): badp=0 arrives before sample_rate;
        the setup burst must still fire or the session stays stale."""
        server = FakeKiwiServer(frame_samples=256, badp_first=True)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            assert chunk.shape == (512,)
            assert any(m.startswith("SET mod=") for m in server.messages)
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_too_busy_zero_raises_owner_policy(self) -> None:
        """Slice-120: ext_api=0 receivers play ~10 s then send
        too_busy=0 and hang up — surface as an honest RuntimeError."""
        server = FakeKiwiServer(frame_samples=256, too_busy_after=8)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            # Buffered chunks yield first; too_busy arrives after the
            # 8th frame — drain until the raise surfaces.
            with pytest.raises(RuntimeError, match="third-party apps"):
                for _ in range(8):
                    await asyncio.wait_for(gen.__anext__(), timeout=5.0)
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_ext_api_gate_blocks_before_connect(self) -> None:
        """Slice-120: /status ext_api=0 fails fast, no WS attempt."""
        server = FakeKiwiServer(frame_samples=256)
        await server.start()
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)

            async def fake_ext_api() -> int:
                return 0

            src._fetch_ext_api = fake_ext_api  # type: ignore[method-assign]
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            with pytest.raises(RuntimeError, match="ext_api=0"):
                await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            assert server.paths == []
        finally:
            await server.stop()

    async def test_ar_ok_resent_on_respawn_same_object(self, monkeypatch) -> None:
        """Slice-120 (Claude's catch): _ar_replied_rate resets per spawn,
        so a reused source object re-sends SET AR OK on reconnect."""
        server = FakeKiwiServer(frame_samples=256)
        await server.start()
        src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
        try:
            for _ in range(2):
                gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
                await asyncio.wait_for(gen.__anext__(), timeout=5.0)
                await gen.aclose()
            await asyncio.sleep(0.2)
            ar_oks = [m for m in server.messages if m.startswith("SET AR OK")]
            assert ar_oks.count("SET AR OK in=12000 out=12000") == 2
        finally:
            await server.stop()

    async def test_handle_text_policy_tokens_raise(self) -> None:
        """Slice-123: terminal owner-policy tokens raise _KiwiPolicyError."""
        from openwebrx_plus.sources.kiwi import _KiwiPolicyError

        class _Conn:
            def __init__(self) -> None:
                self.sent: list[str] = []

            async def send(self, msg: str) -> None:
                self.sent.append(msg)

        src = KiwiSdrSource(host="127.0.0.1", port=8073)
        cases = [
            "MSG too_busy=0",
            "MSG too_busy=3",
            "MSG down=1",
            "MSG exclusive_use=1",
            "MSG inactivity_timeout=30",
            "MSG ip_limit=30%2C127.0.0.1",
            "MSG password_timeout=1",
            "MSG reason_disabled=Owner%20maintenance",
            "MSG kiwi_kick=noise%20complaint",
            "MSG kick_by_admin=banned",
            "MSG badp=5",
        ]
        for msg in cases:
            with pytest.raises(_KiwiPolicyError):
                await src._handle_text(_Conn(), msg)

    async def test_redirect_followed_to_target(self) -> None:
        """Slice-123: redirect MSG → hop to target (ext_api re-checked),
        stream resumes there."""
        server = FakeKiwiServer(frame_samples=256, redirect_first=True)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=10.0)
            assert chunk.shape == (512,)
            snd_paths = [p for p in server.paths if p.endswith("/SND")]
            assert len(snd_paths) == 2
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_auto_reconnect_after_clean_drop(self) -> None:
        """Slice-123: opt-in reconnect (backoff) after a clean server
        close; chunks keep flowing across connections."""
        server = FakeKiwiServer(frame_samples=256, drop_first_conn_after=4)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(
                host="127.0.0.1", port=server.port, chunk_size=512,
                auto_reconnect=True, max_reconnect_attempts=3,
            )
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            chunks = []
            async def _collect() -> None:
                async for c in gen:
                    chunks.append(c)
                    if len(chunks) >= 3:
                        return

            await asyncio.wait_for(_collect(), timeout=25.0)
            snd_paths = [p for p in server.paths if p.endswith("/SND")]
            assert len(snd_paths) >= 2
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_wf_companion_can_be_disabled(self) -> None:
        """Slice-123: wf_companion=False → no W/F socket opened."""
        server = FakeKiwiServer(frame_samples=256)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(
                host="127.0.0.1", port=server.port, chunk_size=512,
                wf_companion=False, wf_enabled=False,
            )
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            await asyncio.sleep(0.3)
            assert not any(p.endswith("/W/F") for p in server.paths)
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_runtime_retune_sends_set_mod(self) -> None:
        """Slice-124: set_runtime_frequency queues SET mod=iq on the
        live connection (pre-fix tuning fell to the label-only legacy
        path and demodulated garbage outside the 12 kHz span)."""
        server = FakeKiwiServer(frame_samples=256)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            assert src.set_runtime_frequency(7_074_000) is True
            assert src.set_runtime_frequency(0) is False
            # Consume while polling: the retune drains inside the loop.
            for _ in range(40):
                chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)
                assert chunk.shape == (512,)
                if any("freq=7074.000" in m for m in server.messages):
                    break
            assert any(
                m.startswith("SET mod=iq") and "freq=7074.000" in m
                for m in server.messages
            )
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    def test_runtime_retune_rejects_out_of_kiwi_range(self) -> None:
        """Slice-125: >32 MHz retunes rejected (2 GHz UI slider sent
        literal 98.5 MHz to a 0–30 MHz Kiwi in the wild)."""
        src = KiwiSdrSource(host="127.0.0.1", port=8073)
        assert src.set_runtime_frequency(98_500_000) is False
        assert src.set_runtime_frequency(32_000_001) is False
        assert src.set_runtime_frequency(30_000_000) is True
        assert src.set_runtime_frequency(-5) is False

    async def test_auth_refused_raises_with_badp_code(self) -> None:
        """Slice-101: badp!=0 (e.g. 5 = rate-limited) fails fast, naming the code."""
        server = FakeKiwiServer(badp_value="5")
        await server.start()
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
            with pytest.raises(RuntimeError, match=r"badp=5"):
                await asyncio.wait_for(gen.__anext__(), timeout=5.0)
        finally:
            await server.stop()

    async def test_custom_rate_and_bandwidth(self) -> None:
        server = FakeKiwiServer(frame_samples=128, proposal_rate=8000)
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(
                host="127.0.0.1",
                port=server.port,
                iq_sample_rate=8000,
                iq_bandwidth=4000,
                chunk_size=256,
            )
            assert src.fixed_sample_rate == 8000
            gen = src.spawn(center_freq=3_570_000, sample_rate=8000)
            chunk = await asyncio.wait_for(gen.__anext__(), timeout=5.0)
            assert chunk.shape == (256,)
            await asyncio.sleep(0.25)
            mod_msgs = [m for m in server.messages if m.startswith("SET mod=")]
            assert mod_msgs
            assert "freq=3570.000" in mod_msgs[0]
            assert "low_cut=-2000" in mod_msgs[0]  # 4 kHz band centered
            assert "high_cut=2000" in mod_msgs[0]
            assert "SET AR OK in=8000 out=8000" in server.messages
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()

    async def test_server_close_ends_stream_cleanly(self) -> None:
        server = FakeKiwiServer(frame_samples=256)
        await server.start()
        try:
            src = KiwiSdrSource(
                host="127.0.0.1", port=server.port, chunk_size=256, auto_reconnect=False
            )
            gen = src.spawn(center_freq=7_100_000, sample_rate=12_000)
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
        src = KiwiSdrSource(
            host="127.0.0.1", port=port, connect_timeout=2.0, auto_reconnect=False
        )
        gen = src.spawn(14_207_000, 12_000)
        with pytest.raises(RuntimeError, match="cannot reach KiwiSDR"):
            await asyncio.wait_for(gen.__anext__(), timeout=6.0)


class TestKiwiConfigValidation:
    def test_host_required(self) -> None:
        with pytest.raises(ValueError, match="host is required"):
            KiwiSdrSource(host="")

    def test_bad_port_rejected(self) -> None:
        with pytest.raises(ValueError, match="port"):
            KiwiSdrSource(host="kiwi.example.com", port=70_000)

    def test_tiny_rate_rejected(self) -> None:
        with pytest.raises(ValueError, match="iq_sample_rate"):
            KiwiSdrSource(host="kiwi.example.com", iq_sample_rate=100)

    def test_bandwidth_wider_than_rate_rejected(self) -> None:
        with pytest.raises(ValueError, match="iq_bandwidth"):
            KiwiSdrSource(host="kiwi.example.com", iq_sample_rate=8000, iq_bandwidth=9000)


class FakeKiwiForkServer:
    """Fork-dialect Kiwi (ZynqSDR/Web-888, /VER maj=2026) per slice-113.

    Wire shape: auth → binary MSG burst ending badp=0 (no sample_rate);
    client answers SERVER DE greeting + setup burst; server announces
    audio_init/audio_rate=24000; client AR OK; IQ streams as 20-byte
    SND-header packets of BE int16 pairs at 24 kHz (1 kHz tone).
    """

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.paths: list[str] = []
        self.tuned = asyncio.Event()
        self.ar_ok = asyncio.Event()
        self.server: Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await websockets.serve(self._handler, "127.0.0.1", 0)
        assert self.server.sockets is not None
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def _handler(self, ws: ServerConnection) -> None:
        self.paths.append(ws.request.path)
        pump = asyncio.create_task(self._pump(ws))
        try:
            async for message in ws:
                if isinstance(message, str):
                    self.messages.append(message)
                    if message.startswith("SET auth "):
                        await ws.send(b"MSG client_public_ip=127.0.0.1")
                        await ws.send(b"MSG rx_chans=13")
                        await ws.send(b"MSG badp=0")
                    elif message.startswith("SET mod="):
                        self.tuned.set()
                        await ws.send(b"MSG audio_init=0 audio_rate=24000 sample_rate=23999.999")
                    elif message.startswith("SET AR OK"):
                        self.ar_ok.set()
        finally:
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump

    async def _pump(self, ws: ServerConnection) -> None:
        await self.tuned.wait()
        await self.ar_ok.wait()
        n = 512  # complex pairs per frame at 24 kHz
        # Phase-continuous 1 kHz tone across frames via a frame counter.
        frame_no = 0
        seq = 0
        try:
            while True:
                tt = (frame_no * n + np.arange(n)) / 24000.0
                tone = 0.3 * np.exp(2j * np.pi * 1000.0 * tt)
                inter = np.empty(n * 2, dtype=np.int16)
                inter[0::2] = np.clip(np.rint(tone.real * 32767), -32768, 32767)
                inter[1::2] = np.clip(np.rint(tone.imag * 32767), -32768, 32767)
                header = (
                    b"SND"
                    + bytes([0x08])  # flags: MODE_IQ, big-endian payload
                    + struct.pack("<I", seq)
                    + b"\x00\x00"  # smeter
                    + b"\x00" * 10  # IQ subheader
                )
                await ws.send(header + inter.astype(">i2").tobytes())
                seq += 1
                frame_no += 1
                await asyncio.sleep(0.005)
        except ConnectionClosed:
            return


class TestKiwiForkDialect:
    async def test_fork_stream_resampled(self) -> None:
        """Slice-113: maj!=1 → /kiwi/ path, greeting burst on badp=0,
        BE SND frames at 24 kHz resampled to the requested 12 kHz."""
        server = FakeKiwiForkServer()
        await server.start()
        gen = None
        try:
            src = KiwiSdrSource(host="127.0.0.1", port=server.port, chunk_size=512)
            # The fake is websocket-only (no /VER HTTP endpoint); stub the
            # VER fetch to the fork stamp it would serve (maj=2026).
            async def fake_info() -> tuple[str, int]:
                return "4611688259000000000", 2026

            src._fetch_conn_info = fake_info  # type: ignore[method-assign]
            gen = src.spawn(center_freq=14_150_000, sample_rate=12_000)
            chunks = []
            for _ in range(4):
                chunks.append(await asyncio.wait_for(gen.__anext__(), timeout=10.0))
            joined = np.concatenate(chunks)
            assert joined.shape == (2048,)
            assert np.all(np.isfinite(joined))
            # 1 kHz tone survives BE decode + 24k→12k resampling.
            spec = np.abs(np.fft.fft(joined[512:1536] * np.hanning(1024)))
            peak_bin = int(np.argmax(spec[:512]))
            assert abs(peak_bin * 12000 / 1024 - 1000.0) < 60.0, peak_bin
            await asyncio.sleep(0.2)
            assert server.paths and server.paths[0].endswith("/SND")
            assert "/ws/kiwi/" not in server.paths[0]  # fork path, no /ws
            assert "SERVER DE CLIENT openwebrx.js SND" in server.messages
            assert "SET AR OK in=24000 out=12000" in server.messages
            # Greeting leads the burst (before squelch/mod).
            gi = server.messages.index("SERVER DE CLIENT openwebrx.js SND")
            si = server.messages.index("SET squelch=0 max=0")
            assert gi < si
        finally:
            if gen is not None:
                await gen.aclose()
            await server.stop()


class TestKiwiRegistry:
    def test_manifest_registered_as_remote(self) -> None:
        m = SourceRegistry.get_manifest("kiwi")
        assert m is not None
        assert m.hardware_required is False  # remote receiver, no local hardware
        assert m.default_sample_rate == 12_000

    def test_registry_creates_kiwi_source(self) -> None:
        src = SourceRegistry.create(
            "kiwi", host="rx.example.com", port=8073, user="test-client"
        )
        assert isinstance(src, KiwiSdrSource)
        assert src.info.type == "kiwi"
        assert src.user == "test-client"

    def test_connect_stage_info_defaults_and_transitions(self) -> None:
        """Slice-161: stage telemetry starts idle and tracks _set_stage."""
        src = KiwiSdrSource(host="rx.example.com", port=8073)
        info = src.connect_stage_info()
        assert info["stage"] == "idle"
        assert src.auto_reconnect is True  # slice-161: default-on
        src._set_stage("auth", "websocket open")
        info = src.connect_stage_info()
        assert info["stage"] == "auth"
        assert info["detail"] == "websocket open"
        assert info["stage_since_s"] is not None and info["stage_since_s"] >= 0
