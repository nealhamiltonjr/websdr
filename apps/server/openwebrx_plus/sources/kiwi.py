"""KiwiSDR remote source — WebSocket IQ client for the public HF network.

The KiwiSDR (kiwisdr.com) is a self-contained web SDR: a BeagleBone + 14-bit
ADC covering 0–30 MHz that up to 8 users listen to simultaneously over the
network. 1000+ receivers world-wide are public — see the directory at
rx.kiwisdr.com (proxied by ``GET /api/directory/kiwi``), or just point this
source at any ``ws://host:8073`` endpoint. This is the "test live signals in
dev without owning hardware" answer for HF: real ionospheric propagation,
real QRN, real stations, full pycsdr chain locally.

How it maps onto the Source contract:

  * The Kiwi demodulates *channels*, but its ``mod=IQ`` mode streams raw
    int16 IQ for a passband around the tuned frequency — we take that, so
    OUR pycsdr chains (waterfall + demodulators) do all the DSP.
  * The IQ stream rate equals the Kiwi sound rate (default 12 kHz here);
    ``fixed_sample_rate`` advertises it so the ReceiverSession adopts the
    right rate before building its chains.
  * Tuning is remote: ``spawn(center_freq=...)`` retunes the Kiwi via the
    ``SET mod=IQ freq=...`` message.

Protocol shape (verified live 2026-12-25 against boomerthedog.com, a
ZynqSDR/Web-888 Kiwi-protocol server — banner, ``/VER`` JSON, ``MSG``
negotiation; vanilla KiwiSDR servers speak the same flow):

  * ``GET /VER`` returns JSON with a ``ts`` connection stamp; the client
    then opens ``ws://host:port/ws/kiwi/<ts>/SND`` (millisecond fallback
    if ``/VER`` is unavailable, as the browser client does).
  * On the SND socket the official python client (jks-prv/kiwiclient,
    slice-102) sends ``SET auth t=kiwi p=<password-or-#>`` immediately —
    no greeting, no WHO. ``t=`` is the connection *type*, not a
    timestamp (an early version of this client sent unix time there and
    every real server dropped it with ``badp=1``).
  * On the first ``MSG sample_rate=..`` the client fires its setup
    burst: ``SET squelch/genattn/gen``, ``SET ident_user=..``,
    ``SET mod=iq low_cut=.. high_cut=.. freq=<kHz %.3f>``, default AGC,
    keepalive. Omitting the burst made v1.902 servers drop us right
    after ``MSG audio_init`` (slice-100/102 wire diagnosis).
  * The server replies ``MSG audio_init=.. audio_rate=<in> ..`` and the
    client confirms ``SET AR OK in=<in> out=<our rate>``; audio/IQ then
    flows as binary frames (4-byte header + interleaved int16 LE I/Q).
    ``badp`` codes (official client): 0=OK, 1=bad password/all
    non-password channels busy, 5=no multiple connections from same IP.
  * ``SET keepalive`` every few seconds or the server drops the socket.
  * Runtime gain (from the Kiwi browser client's ``set_agc``):
    ``SET agc=0 manGain=<dB>`` / ``SET agc=1`` for auto.

The in-repo fake (tests/test_kiwi_driver.py) codifies this flow;
``tests/test_kiwi_driver.py`` header notes the earlier guessed literals
(``SET auth t=<unix>``, root-path socket, ``SET AR out=`` request) were
wrong and were replaced after live bring-up.

Fork servers (ZynqSDR / Web-888 family, ``/VER`` maj != 1 — boomerthedog
wire-probed slice-113) speak a dialect: SND socket at
``/kiwi/<ts>/SND`` (no ``/ws`` prefix), setup burst fires on ``badp=0``
(not ``sample_rate``) and is led by a ``SERVER DE CLIENT openwebrx.js
SND`` greeting, MSG text rides binary frames (already handled), and IQ
arrives in 20-byte ``SND`` packets (flags + u32 LE seq + smeter + IQ
subheader) as **big-endian** int16 pairs at the server's ``audio_rate``
(24000) regardless of the requested ``out=`` — so fork mode resamples
the stream to ``iq_sample_rate`` locally. Stock maj==1 behavior above
is unchanged.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

import httpx
import numpy as np
import structlog
import websockets
from websockets.exceptions import ConnectionClosed

from ._hw_common import cs16_to_cf32
from .base import SourceInfo

log = structlog.get_logger(__name__)

# --- Protocol literals (verified live 2026-12-25, see module docstring) ---
_AUTH_FMT = "SET auth t=kiwi p={pwd}"  # t= is the connection TYPE, not a time
_SET_MOD_IQ_FMT = "SET mod=iq low_cut={low} high_cut={high} freq={freq_khz}"
_SET_AR_CONFIRM_FMT = "SET AR OK in={in_rate} out={out_rate}"  # reply to MSG audio_rate=
_AUDIO_HEADER_BYTES = 4  # u16 LE seq + flags + rx-channel
_KEEPALIVE_S = 4.0
_AUTH_TIMEOUT_S = 5.0
# Fork dialect (slice-113): "SND"+flags8 + seq32LE + smeter16BE + IQ subhdr.
_FORK_GREETING = "SERVER DE CLIENT openwebrx.js SND"
_FORK_IQ_HEADER_BYTES = 20
_FORK_FLAG_IQ = 0x08
_FORK_FLAG_LE = 0x80


class _StreamResampler:
    """Streaming rational resampler (fork-mode Kiwi rate adaptation).

    Windowed-sinc FIR with polyphase-style phase tracking for integer
    ratios up to 8x; FFT block resampling fallback for exotic ratios
    (rare — fork servers deliver 12k/24k/48k). Stateful: feed chunks,
    get target-rate chunks back.
    """

    def __init__(self, in_rate: int, out_rate: int) -> None:
        import math

        self.in_rate = in_rate
        self.out_rate = out_rate
        g = math.gcd(in_rate, out_rate)
        self._l = out_rate // g
        self._m = in_rate // g
        self._fft_mode = max(self._l, self._m) > 8
        self._hist = np.zeros(0, dtype=np.complex64)
        self._buf_start_abs = 0  # absolute upsampled index of next buf[0]
        self._next_out = 0  # absolute upsampled index of next output
        self._pending: list[np.ndarray] = []
        if not self._fft_mode:
            ntaps = 1025 if max(self._l, self._m) <= 2 else 513
            n = np.arange(ntaps) - (ntaps - 1) // 2
            cutoff = math.pi * min(1.0 / self._l, 1.0 / self._m) * 0.92
            taps = np.sinc(n * cutoff / math.pi) * np.hanning(ntaps)
            taps *= self._l / float(np.sum(taps)) if np.sum(taps) != 0 else 1.0
            self._taps = taps.astype(np.float64)
            self._delay = (ntaps - 1) // 2
            self._next_out = self._delay

    def push(self, chunk: np.ndarray) -> np.ndarray:
        if self.in_rate == self.out_rate:
            return chunk
        if self._fft_mode:
            self._pending.append(chunk)
            total = sum(c.size for c in self._pending)
            if total < 16384:
                return np.zeros(0, dtype=np.complex64)
            buf = np.concatenate(self._pending)
            self._pending = []
            return _fft_resample(buf, self.out_rate / self.in_rate)
        up = np.zeros(chunk.size * self._l, dtype=np.complex128)
        if self._l == 1:
            up = chunk.astype(np.complex128)
        else:
            up[:: self._l] = chunk
        buf = np.concatenate([self._hist, up]) if self._hist.size else up
        full = np.convolve(buf, self._taps, mode="full")
        valid = full[self._delay : self._delay + buf.size - self._taps.size + 1]
        # valid[i] sits at absolute index self._buf_start_abs + i; outputs
        # are every M-th sample starting at self._next_out (abs coords).
        first = max(self._next_out, self._buf_start_abs)
        # Align first output to the next_out phase (steps of M from delay).
        while first > self._next_out:
            self._next_out += self._m
        first = self._next_out
        start = first - self._buf_start_abs
        if start < 0:
            start = 0
            first = self._buf_start_abs
        outs = valid[start:: self._m] if start < valid.size else valid[:0]
        self._next_out = first + self._m * int(outs.size)
        keep = self._taps.size - 1
        if buf.size > keep:
            self._hist = buf[-keep:].astype(np.complex64)
            self._buf_start_abs += buf.size - keep
        else:
            self._hist = buf.astype(np.complex64)
        return outs.astype(np.complex64)


def _fft_resample(x: np.ndarray, ratio: float) -> np.ndarray:
    """FFT spectrum pad/crop resample (fallback path, block artifacts OK)."""
    n = int(round(x.size * ratio))
    if n <= 0 or x.size == 0:
        return np.zeros(0, dtype=np.complex64)
    spec = np.fft.fft(x.astype(np.complex128))
    out_spec = np.zeros(n, dtype=np.complex128)
    keep = min(x.size, n)
    pos = (keep + 1) // 2
    neg = keep - pos
    out_spec[:pos] = spec[:pos]
    if neg:
        out_spec[n - neg :] = spec[x.size - neg :]
    return (np.fft.ifft(out_spec) * (n / x.size)).astype(np.complex64)


@dataclass
class KiwiSdrSource:
    """A remote KiwiSDR receiver as a Source (ADR-006).

    Args:
        host: KiwiSDR hostname or IP (no scheme).
        port: KiwiSDR websocket port (default 8073).
        use_tls: connect via ``wss://`` (Kiwis behind TLS proxies).
        user: client identification sent to the receiver — public Kiis are
            volunteer-run; identify honestly (ADR-006 etiquette).
        password: optional password for restricted receivers (sent as
            ``SET auth p=...`` — verify support on live bring-up).
        iq_sample_rate: the Kiwi sound rate to request; the IQ stream runs
            at this rate and ``fixed_sample_rate`` advertises it.
        iq_bandwidth: passband in Hz around the tuned frequency; 0 = full
            (``-rate/2 ... +rate/2``).
        chunk_size: complex samples per yielded chunk.
        connect_timeout: seconds to wait for the websocket to open.
    """

    host: str
    port: int = 8073
    use_tls: bool = False
    user: str = "openwebrx_plus"
    password: str | None = None
    iq_sample_rate: int = 12_000
    iq_bandwidth: int = 0
    chunk_size: int = 4096
    connect_timeout: float = 10.0
    info: SourceInfo = field(default_factory=lambda: SourceInfo(
        type="kiwi",
        label="KiwiSDR (remote)",
        sample_rate=12_000,
    ))

    def __post_init__(self) -> None:
        if not self.host:
            raise ValueError("host is required (the KiwiSDR address, e.g. rx.example.com)")
        if not (1 <= self.port <= 65535):
            raise ValueError(f"port must be 1-65535, got {self.port}")
        if self.iq_sample_rate < 1000:
            raise ValueError("iq_sample_rate must be >= 1000")
        if self.iq_bandwidth < 0 or self.iq_bandwidth > self.iq_sample_rate:
            raise ValueError(
                f"iq_bandwidth must be 0 (full) or <= iq_sample_rate "
                f"({self.iq_sample_rate}), got {self.iq_bandwidth}"
            )
        # Advertised to ReceiverSession.start() so the DSP chains are built
        # for the rate the Kiwi will actually stream at.
        self.fixed_sample_rate: int = self.iq_sample_rate
        # Slice-6.5: runtime-gain connection storage. Set in spawn() after
        # the websocket opens; cleared in the finally block. Gain is sent
        # as 'SET agc=0 manGain=<dB>' / 'SET agc=1' (browser set_agc format).
        self._connection: Any = None
        self._ar_replied_rate: int = 0
        # Fork-dialect state (slice-113; set from /VER maj at spawn).
        self._fork: bool = False
        self._fork_rate: int = 0
        self._resampler: _StreamResampler | None = None
        self._fork_iq_warned: bool = False

    @property
    def _scheme(self) -> str:
        return "wss" if self.use_tls else "ws"

    async def _fetch_conn_info(self) -> tuple[str, int]:
        """GET /VER → (connection stamp, maj version).

        ``maj == 1`` is vanilla KiwiSDR (``/ws/kiwi/<ts>/SND`` + official
        client sequence); anything else is a fork (``/kiwi/<ts>/SND`` +
        greeting dialect, slice-113). Falls back to local millisecond
        time + maj=1 (exactly what the Kiwi browser client does if /VER
        is unavailable).
        """
        try:
            async with httpx.AsyncClient(timeout=self.connect_timeout) as client:
                resp = await client.get(f"{self._scheme}://{self.host}:{self.port}/VER")
                resp.raise_for_status()
                data = resp.json()
                ts = data.get("ts")
                if ts is not None:
                    try:
                        maj = int(data.get("maj", 1))
                    except (TypeError, ValueError):
                        maj = 1
                    return str(ts), maj
        except Exception:  # noqa: BLE001 — fallback below mirrors the web client
            log.debug("kiwi /VER fetch failed — using local timestamp", exc_info=True)
        return str(int(time.time() * 1000)), 1

    async def spawn(
        self,
        center_freq: int,
        sample_rate: int,
        gain: float | None = None,
    ) -> AsyncGenerator[np.ndarray, None]:
        """Stream complex64 IQ from the Kiwi's ``mod=IQ`` channel.

        ``sample_rate``/``gain`` come from the session but the Kiwi dictates
        both (rate via ``fixed_sample_rate``, gain via its server-side AGC):
        a mismatch logs a warning — the session normally adopts the fixed
        rate in ``start()`` before we get here.
        """
        if sample_rate != self.iq_sample_rate:
            log.warning(
                "kiwi sample_rate mismatch — session did not adopt fixed_sample_rate?",
                requested=sample_rate,
                kiwi_rate=self.iq_sample_rate,
            )

        bandwidth = self.iq_bandwidth or self.iq_sample_rate
        low_cut = -(bandwidth // 2)
        high_cut = bandwidth // 2
        freq_khz = center_freq / 1000.0

        object.__setattr__(
            self,
            "info",
            SourceInfo(
                type="kiwi",
                label=f"KiwiSDR {self.host}:{self.port}",
                endpoint=f"{self.host}:{self.port}",
                sample_rate=self.iq_sample_rate,
            ),
        )

        conn_ts, ver_maj = await self._fetch_conn_info()
        # Vanilla KiwiSDR web clients connect at /ws/kiwi/<ts>/SND
        # (verified against the v1.902 client JS, slice-100). Forks
        # (maj != 1) use /kiwi/<ts>/SND + greeting dialect (slice-113,
        # wire-probed against boomerthedog's own served client JS).
        self._fork = ver_maj != 1
        self._fork_rate = 0
        self._resampler = None
        prefix = "" if self._fork else "/ws"
        uri = f"{self._scheme}://{self.host}:{self.port}{prefix}/kiwi/{conn_ts}/SND"
        if self._fork:
            log.info("kiwisdr fork dialect detected", endpoint=f"{self.host}:{self.port}", maj=ver_maj)
        try:
            connection: Any = await asyncio.wait_for(
                websockets.connect(uri, open_timeout=self.connect_timeout),
                timeout=self.connect_timeout + 2.0,
            )
            # Slice-6.5: stash the connection so set_runtime_gain() can
            # send 'SET agc=.. manGain=..' text messages on the live ws.
            self._connection = connection
        except TimeoutError:
            raise RuntimeError(
                f"KiwiSDR {self.host}:{self.port} did not open a websocket "
                f"within {self.connect_timeout:.0f}s"
            ) from None
        except OSError as exc:
            raise RuntimeError(
                f"cannot reach KiwiSDR {self.host}:{self.port}: {exc}"
            ) from exc

        keepalive: asyncio.Task[None] | None = None
        try:
            # Slice-102: mirror the official KiwiSDR python client
            # (jks-prv/kiwiclient) — auth immediately on open (no greeting,
            # no WHO), then the setup burst (squelch/gen/ident/mod/agc/
            # keepalive) fires on the first MSG sample_rate. Skipping the
            # burst made v1.902 servers drop us right after audio_init.
            from urllib.parse import quote

            pwd = quote(self.password, safe="") if self.password else "#"
            await connection.send(_AUTH_FMT.format(pwd=pwd))
            setup_messages = ([_FORK_GREETING] if self._fork else []) + [
                "SET squelch=0 max=0",
                "SET genattn=0",
                "SET gen=0 mix=-1",
                f"SET ident_user={self.user[:16]}",
                _SET_MOD_IQ_FMT.format(
                    low=low_cut, high=high_cut, freq_khz=f"{freq_khz:.3f}"
                ),
                "SET agc=1 hang=0 thresh=-100 slope=6 decay=1000 manGain=50",
                "SET keepalive",
            ]
            await self._wait_for_auth(
                connection, setup_messages, burst_on_badp=self._fork
            )
            keepalive = asyncio.create_task(self._keepalive_loop(connection))
            log.info(
                "kiwisdr streaming",
                endpoint=f"{self.host}:{self.port}",
                center_freq=center_freq,
                iq_rate=self.iq_sample_rate,
                bandwidth=bandwidth,
            )

            buf = bytearray()
            need = self.chunk_size * 4  # int16 stereo pair = 4 bytes/sample
            fork_pending: list[np.ndarray] = []
            fork_n = 0
            async for message in connection:
                text = self._msg_text(message)
                if text is not None:
                    await self._handle_text(connection, text)
                    continue
                if self._fork:
                    chunk = self._decode_fork_frame(message)
                    if chunk is None or not chunk.size:
                        continue
                    fork_pending.append(chunk)
                    fork_n += int(chunk.size)
                    while fork_n >= self.chunk_size:
                        joined = (
                            fork_pending[0]
                            if len(fork_pending) == 1
                            else np.concatenate(fork_pending)
                        )
                        out = joined[: self.chunk_size]
                        rest = joined[self.chunk_size :]
                        fork_pending = [rest] if rest.size else []
                        fork_n = int(rest.size)
                        yield np.ascontiguousarray(out, dtype=np.complex64)
                    continue
                if len(message) <= _AUDIO_HEADER_BYTES:
                    continue  # header-only keepalive
                buf += message[_AUDIO_HEADER_BYTES:]
                while len(buf) >= need:
                    chunk = cs16_to_cf32(
                        np.frombuffer(bytes(buf[:need]), dtype=np.int16)
                    )
                    del buf[:need]
                    yield chunk
        except ConnectionClosed:
            log.info(
                "kiwisdr closed the connection", endpoint=f"{self.host}:{self.port}"
            )
            return
        finally:
            if keepalive is not None:
                keepalive.cancel()
            await connection.close()
            # Slice-6.5: clear the runtime-gain connection handle.
            self._connection = None

    def _decode_fork_frame(self, message: Any) -> np.ndarray | None:
        """Decode one fork ``SND`` IQ packet (20-byte header, BE int16).

        Returns complex64 at ``iq_sample_rate`` (resampled from the
        server's audio_rate when they differ), or None for non-IQ /
        malformed frames.
        """
        if not isinstance(message, (bytes, bytearray)) or len(message) <= _FORK_IQ_HEADER_BYTES:
            return None
        frame = bytes(message)
        if frame[:3] != b"SND":
            return None
        flags = frame[3]
        if not (flags & _FORK_FLAG_IQ):
            if not self._fork_iq_warned:
                self._fork_iq_warned = True
                log.warning(
                    "kiwisdr fork frame without IQ flag — skipping (mod=iq not active?)",
                    endpoint=f"{self.host}:{self.port}",
                    flags=flags,
                )
            return None
        payload = frame[_FORK_IQ_HEADER_BYTES:]
        payload = payload[: len(payload) - (len(payload) % 4)]
        if not payload:
            return None
        dtype = "<i2" if (flags & _FORK_FLAG_LE) else ">i2"
        raw = np.frombuffer(payload, dtype=dtype).astype(np.int16)
        chunk = cs16_to_cf32(raw)
        in_rate = self._fork_rate or self.iq_sample_rate
        if in_rate != self.iq_sample_rate:
            if self._resampler is None:
                self._resampler = _StreamResampler(in_rate, self.iq_sample_rate)
                log.info(
                    "kiwisdr fork rate adaptation",
                    endpoint=f"{self.host}:{self.port}",
                    server_rate=in_rate,
                    target_rate=self.iq_sample_rate,
                )
            chunk = self._resampler.push(chunk)
        return chunk

    @staticmethod
    def _msg_text(message: Any) -> str | None:
        """Return the text payload if this frame is a Kiwi MSG frame.

        Real Kiwi servers send their text protocol as *binary* frames
        starting with ``MSG ``; some send plain text frames. Audio frames
        never start with that prefix.
        """
        if isinstance(message, str):
            return message
        if isinstance(message, (bytes, bytearray)) and message[:4] == b"MSG ":
            return bytes(message).decode("utf-8", "replace")
        return None

    async def _wait_for_auth(
        self,
        connection: Any,
        setup_messages: list[str] | None = None,
        burst_on_badp: bool = False,
    ) -> None:
        """Read MSG frames until ``badp=`` arrives (or a short timeout).

        The setup burst fires on the first ``sample_rate`` MSG (the
        official client's trigger — it precedes badp in the server's
        burst). Anything else arriving meanwhile is handled normally;
        on timeout we proceed anyway — some servers omit badp on the
        SND socket and the setup burst will surface it. Explicit
        refusal (badp!=0) fails fast naming the code.
        """
        setup_sent = False

        async def _send_setup() -> None:
            nonlocal setup_sent
            if setup_sent or not setup_messages:
                return
            setup_sent = True
            for msg in setup_messages:
                await connection.send(msg)

        deadline = asyncio.get_running_loop().time() + _AUTH_TIMEOUT_S
        while asyncio.get_running_loop().time() < deadline:
            remaining = deadline - asyncio.get_running_loop().time()
            try:
                message = await asyncio.wait_for(connection.recv(), timeout=remaining)
            except TimeoutError:
                log.warning("kiwisdr auth timed out waiting for badp — proceeding")
                await _send_setup()
                return
            text = self._msg_text(message)
            if text is None:
                continue  # pre-auth binary: discard
            if "sample_rate=" in text:
                await _send_setup()
            await self._handle_text(connection, text)
            if "badp=" in text:
                # Explicit refusal (bad password, rate limit, ...): fail
                # fast with the code instead of tuning into a dead socket
                # (slice-101; observed badp=5 when servers rate-limit us).
                value = text.split("badp=", 1)[1].split()[0].strip(",") if "badp=" in text else ""
                if value not in ("0", ""):
                    raise RuntimeError(
                        f"kiwisdr auth refused (badp={value}) at {self.host}:{self.port} "
                        "— server may require a password or be rate-limiting this IP"
                    )
                if burst_on_badp:
                    # Fork dialect: badp precedes sample_rate; the burst
                    # (greeting + mod=iq …) must fire here or the server
                    # closes the socket waiting for mod= (slice-113).
                    await _send_setup()
                return

    async def _keepalive_loop(self, connection: Any) -> None:
        try:
            while True:
                await asyncio.sleep(_KEEPALIVE_S)
                await connection.send("SET keepalive")
        except Exception:  # noqa: BLE001 — closed/cancelled sockets end the loop
            return

    def set_runtime_gain(self, gain_db: float | None) -> bool:
        """Apply a gain change while streaming (slice-6.5 RuntimeGainSource).

        - ``gain_db`` numeric: send 'SET agc=0 manGain=<dB>' (the browser
          client's set_agc format) on the live websocket.
        - ``None``: send 'SET agc=1' to enable the Kiwi's server-side AGC.

        Returns True when the connection is live and the request was
        dispatched (the ws send is fire-and-forget — the Kiwi echoes a
        status line back via _handle_text on success or stays silent
        on failure; we don't wait for the echo).

        This schedules the ws send onto the running event loop via
        ``asyncio.run_coroutine_threadsafe`` — safe to call from the WS
        listener task while spawn()'s ``async for message in connection``
        is being consumed.
        """
        connection = self._connection
        if connection is None:
            return False
        try:
            loop = asyncio.get_event_loop()
            if gain_db is None:
                loop.create_task(connection.send("SET agc=1"))
            else:
                gain_int = int(round(gain_db))
                loop.create_task(connection.send(f"SET agc=0 manGain={gain_int}"))
            return True
        except Exception:  # noqa: BLE001
            log.debug("kiwi runtime gain failed", exc_info=True)
            return False

    async def _handle_text(self, connection: Any, message: str) -> None:
        """React to server MSG frames (``MSG k=v k=v`` text payloads).

        The only server→client items that need a reply: ``audio_rate=<n>``
        (answer ``SET AR OK in=<n> out=<our rate>`` once per rate — the
        server starts/continues audio only after this) and ``badp=<n>``
        (auth verdict; non-zero is logged with its code). Everything else
        (identity/config/load chatter) is informational.
        """
        text = message[4:] if message.startswith("MSG ") else message
        for token in text.split():
            key, sep, value = token.partition("=")
            if not sep:
                continue
            if key == "audio_rate":
                try:
                    in_rate = int(float(value))
                except ValueError:
                    continue
                if in_rate and in_rate != self._ar_replied_rate:
                    self._ar_replied_rate = in_rate
                    if self._fork and in_rate != self._fork_rate:
                        self._fork_rate = in_rate
                        self._resampler = None  # rebuild on next frame
                    await connection.send(
                        _SET_AR_CONFIRM_FMT.format(
                            in_rate=in_rate, out_rate=self.iq_sample_rate
                        )
                    )
            elif key == "badp" and value not in ("0", ""):
                log.warning("kiwisdr auth refused", badp=value, endpoint=f"{self.host}:{self.port}")

    async def close(self) -> None:
        return None
