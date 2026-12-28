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
the stream to ``iq_sample_rate`` locally.

Slice-120 corrections applying to BOTH dialects: (1) ``SND`` packets
are the frame format on stock servers too (official kiwiclient
``_process_aud`` layout) — the stock path previously stripped only a
4-byte header and decoded seq/smeter/GPS bytes as audio every frame;
both dialects now share ``_decode_snd_frame`` (legacy 4-byte strip
kept only for untagged frames). (2) ``websockets.connect`` uses
``ping_interval=None``: embedded fork WS stacks never answer protocol
pings, so the library default (20 s + 20 s timeout) killed fork
connections at ~40 s despite app keepalive flowing. (3) Full
connection-attempt logging (VER/connect/auth/burst/AR/first-frame
milestones + classified close summaries in stage/frames/connected_s).
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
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
# Official kiwiclient sends SET keepalive at 1 Hz per stream ("ensure
# we don't get kicked due to timeouts"); slice-120 live traces showed
# stock servers reaping SND+WF at ~10 s with 4 s cadence.
_KEEPALIVE_S = 1.0


class _KiwiPolicyError(RuntimeError):
    """Owner-policy / auth refusal: never auto-retry (slice-123)."""


class _KiwiRedirect(Exception):
    """Server asked us to continue at another receiver (redirect MSG)."""

    def __init__(self, scheme: str, host: str, port: int) -> None:
        super().__init__(f"redirect to {scheme}://{host}:{port}")
        self.scheme = scheme
        self.host = host
        self.port = port


_MAX_REDIRECT_HOPS = 3


def _parse_redirect(value: str) -> tuple[str, str, int] | None:
    """Parse a redirect MSG value (URL-encoded URL) → (scheme, host, port)."""
    from urllib.parse import unquote, urlparse

    try:
        parsed = urlparse(unquote(value))
        host = parsed.hostname
        if not host:
            return None
        scheme = "wss" if parsed.scheme == "https" else "ws"
        port = parsed.port or (443 if scheme == "wss" else 8073)
        return scheme, host, int(port)
    except ValueError:
        return None


def _parse_ext_api(status_text: str) -> int | None:
    """Extract ``ext_api=<n>`` from a Kiwi ``/status`` body (None if absent)."""
    for line in status_text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "ext_api":
            try:
                return int(value.strip())
            except ValueError:
                return None
    return None
_AUTH_TIMEOUT_S = 5.0
# Fork dialect (slice-113): "SND"+flags8 + seq32LE + smeter16BE + IQ subhdr.
_FORK_GREETING = "SERVER DE CLIENT openwebrx.js SND"
_SND_IQ_HEADER_BYTES = 20
_SND_FLAG_IQ = 0x08
_SND_FLAG_LE = 0x80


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


# W/F frame: "W/F", 1 pad byte, three uint32 LE (start bin at max zoom,
# flags|zoom, sequence), then 1024 uncompressed bytes. From kiwiclient.
_WF_MAX_KHZ = 30_000.0
_WF_BINS = 1024
_WF_MAX_ZOOM = 14
_WF_CAL_DB = -13.0


def parse_wf_frame(
    message: bytes, max_khz: float = _WF_MAX_KHZ
) -> tuple[np.ndarray, int, int] | None:
    """Decode one W/F message into (dBm bins, center Hz, span Hz)."""
    if len(message) != 16 + _WF_BINS or message[:3] != b"W/F":
        return None
    x_bin, flags_zoom = struct.unpack_from("<II", message, 4)
    zoom = flags_zoom & 0xFFFF
    if zoom > _WF_MAX_ZOOM:
        return None
    start_khz = x_bin * max_khz / (_WF_BINS << _WF_MAX_ZOOM)
    span_khz = max_khz / 2**zoom
    bins = np.frombuffer(message, dtype=np.uint8, offset=16).astype(np.float32)
    bins += _WF_CAL_DB - 255.0
    return bins, round((start_khz + span_khz / 2) * 1000), round(span_khz * 1000)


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
    # Slice-130: 1024 samples (~12 chunks/s at 12 kHz) so the FFT/
    # waterfall scrolls at the session's 10 fps cap; 4096 gave ~3/s.
    chunk_size: int = 1024
    connect_timeout: float = 10.0
    # Slice-123: stock-dialect W/F companion socket (see
    # _wf_companion_loop). A/B-verified unneeded on heppen.be (4 min
    # WF-off streaming) — g3sdr's ~10 s deaths were ext_api=0 policy,
    # not missing WF. Default off (less load on volunteer receivers);
    # opt in per-receiver via source_kwargs if a server ever needs it.
    wf_companion: bool = False
    # Draw scopes from the server's own W/F waterfall (stock dialect
    # only). Zoom z spans 30 MHz / 2**z: 10 is about 29 kHz.
    wf_enabled: bool = True
    wf_zoom: int = 10
    # Slice-123: transparent reconnect with backoff on transient
    # failure (policy refusals never retry). Slice-161: default ON —
    # drops are routine on public Kiwi servers; a permanently stale
    # session with no explanation was worse than a visible retry
    # (attempt + countdown ride in connection_status).
    auto_reconnect: bool = True
    max_reconnect_attempts: int = 5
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
        # Slice-124: runtime retune queue (drained in the spawn loop).
        self._freq_q: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
        self._last_retune_at: float = 0.0
        self._cur_low: int = 0
        self._cur_high: int = 0
        # Fork-dialect state (slice-113; set from /VER maj at spawn).
        self._fork: bool = False
        self._snd_rate: int = 0
        # Slice-161: connection stage telemetry for honest stale/error
        # messaging (session.connection_status reads connect_stage_info).
        self._stage: str = "idle"
        self._stage_since: float = 0.0
        self._stage_detail: str = ""
        self._last_error: str = ""
        self._reconnect_attempt: int = 0
        self._reconnect_next_at: float = 0.0
        self._resampler: _StreamResampler | None = None
        self._snd_iq_warned: bool = False
        if self.max_reconnect_attempts < 0:
            raise ValueError("max_reconnect_attempts must be >= 0")
        # Active hop target (redirect following, slice-123): defaults to
        # the configured endpoint; _spawn_stream updates per hop.
        self._active_host: str = self.host
        self._active_port: int = self.port
        self._active_scheme: str = self._scheme

    @property
    def _scheme(self) -> str:
        return "wss" if self.use_tls else "ws"

    def _endpoint(self) -> str:
        return f"{self._active_host}:{self._active_port}"

    async def _fetch_conn_info(
        self, scheme: str | None = None, host: str | None = None, port: int | None = None
    ) -> tuple[str, int]:
        """GET /VER → (connection stamp, maj version).

        ``maj == 1`` is vanilla KiwiSDR (``/ws/kiwi/<ts>/SND`` + official
        client sequence); anything else is a fork (``/kiwi/<ts>/SND`` +
        greeting dialect, slice-113). Falls back to local millisecond
        time + maj=1 (exactly what the Kiwi browser client does if /VER
        is unavailable).
        """
        scheme = scheme or self._active_scheme
        host = host or self._active_host
        port = port or self._active_port
        try:
            async with httpx.AsyncClient(timeout=self.connect_timeout) as client:
                resp = await client.get(f"{scheme}://{host}:{port}/VER")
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

    async def _fetch_ext_api(
        self, scheme: str | None = None, host: str | None = None, port: int | None = None
    ) -> int | None:
        """GET /status → ext_api app-connection allowance (None = unknown).

        ``ext_api=0`` means the owner refuses third-party apps (the
        server plays ~10 s, sends ``too_busy=0``, hangs up — slice-120,
        Claude's diagnosis). Absent/unreachable status (some forks)
        returns None and the caller proceeds.
        """
        scheme = scheme or self._active_scheme
        host = host or self._active_host
        port = port or self._active_port
        try:
            timeout = min(float(self.connect_timeout), 5.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(f"{scheme}://{host}:{port}/status")
                resp.raise_for_status()
                return _parse_ext_api(resp.text)
        except Exception:  # noqa: BLE001 — status is advisory; proceed
            log.debug("kiwi /status fetch failed — ext_api unknown", exc_info=True)
            return None

    async def spawn(
        self,
        center_freq: int,
        sample_rate: int,
        gain: float | None = None,
    ) -> AsyncGenerator[np.ndarray, None]:
        """Stream IQ, following redirects and (opt-in) reconnecting.

        Slice-123 wrapper around `_spawn_stream`: `redirect` MSG hops
        are followed (≤3, ext_api re-checked per hop via the stream's
        own gate); policy refusals (`_KiwiPolicyError`) never retry;
        transient failures retry only when `auto_reconnect` is set,
        with 5 s→60 s backoff.
        """
        scheme, host, port = self._scheme, self.host, self.port
        hops = 0
        attempts = 0
        delay = 5.0
        while True:
            self._set_stage("connecting", f"attempt {attempts + 1}")
            gen = self._spawn_stream(center_freq, sample_rate, gain, scheme, host, port)
            try:
                async for chunk in gen:
                    yield chunk
            except _KiwiRedirect as redir:
                if hops >= _MAX_REDIRECT_HOPS:
                    raise RuntimeError(
                        f"too many Kiwi redirects (>{_MAX_REDIRECT_HOPS}); "
                        f"last target {redir.scheme}://{redir.host}:{redir.port}"
                    ) from None
                hops += 1
                log.warning(
                    "kiwisdr redirecting",
                    endpoint=self._endpoint(),
                    target=f"{redir.scheme}://{redir.host}:{redir.port}",
                    hop=hops,
                )
                scheme, host, port = redir.scheme, redir.host, redir.port
                await asyncio.sleep(2.0)
                continue
            except _KiwiPolicyError as exc:
                self._last_error = str(exc)
                self._set_stage("refused", str(exc))
                raise
            except (RuntimeError, OSError, ConnectionClosed) as exc:
                self._last_error = str(exc)
                if not self.auto_reconnect or attempts >= self.max_reconnect_attempts:
                    self._set_stage("failed", str(exc))
                    raise
                attempts += 1
                self._reconnect_attempt = attempts
                self._reconnect_next_at = time.monotonic() + delay
                self._set_stage("waiting-retry", str(exc))
                log.warning(
                    "kiwisdr reconnecting",
                    endpoint=self._endpoint(),
                    attempt=attempts,
                    delay_s=delay,
                    error=str(exc),
                )
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60.0)
                continue
            finally:
                await gen.aclose()
            # Clean end of stream (server closed): reconnect if enabled.
            if not self.auto_reconnect or attempts >= self.max_reconnect_attempts:
                self._set_stage("ended", "server closed the stream")
                return
            attempts += 1
            self._last_error = "server closed the stream"
            self._reconnect_attempt = attempts
            self._reconnect_next_at = time.monotonic() + delay
            self._set_stage("waiting-retry", "server closed the stream")
            log.warning(
                "kiwisdr stream ended; reconnecting",
                endpoint=self._endpoint(),
                attempt=attempts,
                delay_s=delay,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    async def _spawn_stream(
        self,
        center_freq: int,
        sample_rate: int,
        gain: float | None = None,
        scheme: str | None = None,
        host: str | None = None,
        port: int | None = None,
    ) -> AsyncGenerator[np.ndarray, None]:
        """One connection attempt to (scheme, host, port).

        ``sample_rate``/``gain`` come from the session but the Kiwi dictates
        both (rate via ``fixed_sample_rate``, gain via its server-side AGC):
        a mismatch logs a warning — the session normally adopts the fixed
        rate in ``start()`` before we get here.
        """
        self._active_scheme = scheme or self._scheme
        self._active_host = host or self.host
        self._active_port = port or self.port
        scheme = self._active_scheme
        host = self._active_host
        port = self._active_port
        if sample_rate != self.iq_sample_rate:
            log.warning(
                "kiwi sample_rate mismatch — session did not adopt fixed_sample_rate?",
                requested=sample_rate,
                kiwi_rate=self.iq_sample_rate,
            )

        bandwidth = self.iq_bandwidth or self.iq_sample_rate
        low_cut = -(bandwidth // 2)
        high_cut = bandwidth // 2
        self._cur_low, self._cur_high = low_cut, high_cut
        freq_khz = center_freq / 1000.0

        object.__setattr__(
            self,
            "info",
            SourceInfo(
                type="kiwi",
                label=f"KiwiSDR {self._endpoint()}",
                endpoint=self._endpoint(),
                sample_rate=self.iq_sample_rate,
            ),
        )

        # Slice-120: full connection-attempt trace. Every milestone logs
        # (INFO) or handshake chatter (DEBUG); close paths summarise
        # stage/frames/lifetime so failures are diagnosable from
        # /api/debug/logs alone, without a wire probe.
        _started_at = time.monotonic()
        stage = "ver"
        conn_ts, ver_maj = await self._fetch_conn_info()
        _elapsed = round(time.monotonic() - _started_at, 2)
        log.info(
            "kiwisdr /VER",
            endpoint=self._endpoint(),
            maj=ver_maj,
            elapsed_s=_elapsed,
        )
        stage = "connect"
        # Reset per-connection negotiation state (Claude's slice-120
        # catch: _ar_replied_rate otherwise suppresses SET AR OK on a
        # reused source object reconnecting at the same rate).
        self._ar_replied_rate = 0
        self._snd_iq_warned = False
        # Owner-policy gate (slice-120): ext_api=0 receivers refuse
        # third-party apps — they play ~10 s, send too_busy=0, hang up.
        # Fail fast from /status instead of a doomed WS session.
        # Absent/unparseable status (forks) is tolerated as allowed.
        ext_api = await self._fetch_ext_api()
        log.info(
            "kiwisdr ext_api",
            endpoint=self._endpoint(),
            ext_api=ext_api,
        )
        if ext_api == 0:
            raise _KiwiPolicyError(
                f"Receiver at {self._endpoint()} refuses third-party "
                "apps (ext_api=0 owner policy) — pick another receiver "
                "or ask the owner"
            )
        # Vanilla KiwiSDR web clients connect at /ws/kiwi/<ts>/SND
        # (verified against the v1.902 client JS, slice-100). Forks
        # (maj != 1) use /kiwi/<ts>/SND + greeting dialect (slice-113,
        # wire-probed against boomerthedog's own served client JS).
        self._fork = ver_maj != 1
        self._snd_rate = 0
        self._resampler = None
        prefix = "" if self._fork else "/ws"
        uri = f"{scheme}://{host}:{port}{prefix}/kiwi/{conn_ts}/SND"
        log.info(
            "kiwisdr connecting",
            endpoint=self._endpoint(),
            path=f"{prefix}/kiwi/*/SND",
            dialect="fork" if self._fork else "stock",
        )
        if self._fork:
            log.info("kiwisdr fork dialect detected", endpoint=self._endpoint(), maj=ver_maj)
        # ping_interval=None (slice-120): embedded fork WS stacks don't
        # answer protocol pings, so the library's default 20 s ping +
        # 20 s timeout killed fork connections at ~40 s ("sent 1011
        # keepalive ping timeout") even though the app-level SET
        # keepalive was flowing. Liveness is covered by that keepalive
        # loop + read failure on real closes.
        try:
            connection: Any = await asyncio.wait_for(
                websockets.connect(
                    uri, open_timeout=self.connect_timeout, ping_interval=None
                ),
                timeout=self.connect_timeout + 2.0,
            )
            # Slice-6.5: stash the connection so set_runtime_gain() can
            # send 'SET agc=.. manGain=..' text messages on the live ws.
            self._connection = connection
            self._set_stage("auth", "websocket open")
            log.info(
                "kiwisdr websocket open",
                endpoint=self._endpoint(),
                handshake_s=round(time.monotonic() - _started_at, 2),
            )
        except TimeoutError:
            log.warning(
                "kiwisdr websocket open timed out",
                endpoint=self._endpoint(),
                timeout_s=self.connect_timeout,
            )
            raise RuntimeError(
                f"KiwiSDR {self._endpoint()} did not open a websocket "
                f"within {self.connect_timeout:.0f}s"
            ) from None
        except OSError as exc:
            log.warning(
                "kiwisdr websocket connect failed",
                endpoint=self._endpoint(),
                error=str(exc),
            )
            raise RuntimeError(
                f"cannot reach KiwiSDR {self._endpoint()}: {exc}"
            ) from exc

        keepalive: asyncio.Task[None] | None = None
        wf_task: asyncio.Task[None] | None = None
        frames_seen = 0
        bytes_seen = 0
        first_frame_logged = False
        try:
            # Slice-102: mirror the official KiwiSDR python client
            # (jks-prv/kiwiclient) — auth immediately on open (no greeting,
            # no WHO), then the setup burst (squelch/gen/ident/mod/agc/
            # keepalive) fires on the first MSG sample_rate. Skipping the
            # burst made v1.902 servers drop us right after audio_init.
            from urllib.parse import quote

            pwd = quote(self.password, safe="") if self.password else "#"
            await connection.send(_AUTH_FMT.format(pwd=pwd))
            stage = "auth"
            log.debug(
                "kiwisdr auth sent",
                endpoint=self._endpoint(),
                password_set=bool(self.password),
                elapsed_s=round(time.monotonic() - _started_at, 2),
            )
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
            stage = "handshake"
            await self._wait_for_auth(connection, setup_messages)
            self._set_stage("handshake", "auth done, waiting for audio frames")
            stage = "streaming"
            keepalive = asyncio.create_task(self._keepalive_loop(connection))
            # WF companion socket (slice-120, stock dialect only):
            # reference clients (browser, official kiwiclient) always
            # open SND + W/F pairs; SND-only sessions were cleanly
            # closed by stock servers at ~11 s in live probes. Fork
            # servers survived 75-95 s without WF (and a WF open
            # preceded an SND death there), so fork stays SND-only.
            self._wf_target_hz = center_freq
            self._wf_row: tuple[np.ndarray, int, int] | None = None
            from collections import deque as _deque

            self._wf_rows: _deque[tuple[np.ndarray, int, int]] = _deque(maxlen=32)
            if not self._fork and (self.wf_enabled or self.wf_companion):
                wf_uri = f"{scheme}://{host}:{port}{prefix}/kiwi/{conn_ts}/W/F"
                wf_task = asyncio.create_task(
                    self._wf_companion_loop(wf_uri, pwd)
                )
            log.info(
                "kiwisdr streaming",
                endpoint=self._endpoint(),
                center_freq=center_freq,
                iq_rate=self.iq_sample_rate,
                bandwidth=bandwidth,
            )

            buf = bytearray()
            need = self.chunk_size * 4  # int16 stereo pair = 4 bytes/sample
            snd_pending: list[np.ndarray] = []
            snd_n = 0
            async for message in connection:
                # Slice-124: runtime retune queued by set_runtime_frequency.
                # Slice-125: throttle sends to ≥150 ms apart — tuning-bar
                # drags otherwise flood the server with SET mod bursts
                # (24 retunes in 3 s observed live). Latest queued wins.
                while (
                    not self._freq_q.empty()
                    and time.monotonic() - self._last_retune_at >= 0.15
                ):
                    hz = self._freq_q.get_nowait()
                    self._last_retune_at = time.monotonic()
                    await connection.send(
                        _SET_MOD_IQ_FMT.format(
                            low=self._cur_low,
                            high=self._cur_high,
                            freq_khz=f"{hz / 1000.0:.3f}",
                        )
                    )
                    # Server re-announces audio_rate → must re-AR-OK.
                    self._ar_replied_rate = 0
                    log.info(
                        "kiwisdr runtime retune",
                        endpoint=self._endpoint(),
                        new_freq=hz,
                    )
                text = self._msg_text(message)
                if text is not None:
                    await self._handle_text(connection, text)
                    continue
                frames_seen += 1
                bytes_seen += len(message)
                if not first_frame_logged:
                    first_frame_logged = True
                    self._set_stage("streaming")
                    self._reconnect_attempt = 0
                    log.info(
                        "kiwisdr first audio frame",
                        endpoint=self._endpoint(),
                        frame_bytes=len(message),
                        header_hex=bytes(message[:8]).hex(),
                        after_s=round(time.monotonic() - _started_at, 2),
                    )
                elif frames_seen % 1000 == 0:
                    log.debug(
                        "kiwisdr frames",
                        endpoint=self._endpoint(),
                        frames=frames_seen,
                        bytes=bytes_seen,
                        elapsed_s=round(time.monotonic() - _started_at, 1),
                    )
                # SND-tagged packets are the frame format on BOTH
                # dialects (slice-120: stock frames carry the same
                # 20-byte header — the old 4-byte strip decoded
                # seq/smeter/GPS bytes as audio every frame).
                if isinstance(message, (bytes, bytearray)) and bytes(message[:3]) == b"SND":
                    chunk = self._decode_snd_frame(message)
                    if chunk is None or not chunk.size:
                        continue
                    snd_pending.append(chunk)
                    snd_n += int(chunk.size)
                    while snd_n >= self.chunk_size:
                        joined = (
                            snd_pending[0]
                            if len(snd_pending) == 1
                            else np.concatenate(snd_pending)
                        )
                        out = joined[: self.chunk_size]
                        rest = joined[self.chunk_size :]
                        snd_pending = [rest] if rest.size else []
                        snd_n = int(rest.size)
                        yield np.ascontiguousarray(out, dtype=np.complex64)
                    continue
                if self._fork:
                    continue  # unknown binary on fork dialect: skip
                if len(message) <= _AUDIO_HEADER_BYTES:
                    continue  # header-only keepalive
                buf += message[_AUDIO_HEADER_BYTES:]
                while len(buf) >= need:
                    chunk = cs16_to_cf32(
                        np.frombuffer(bytes(buf[:need]), dtype=np.int16)
                    )
                    del buf[:need]
                    yield chunk
        except ConnectionClosed as exc:
            # Slice-120: log the close code/reason + lifetime — bare
            # "closed" hid the fork ping-timeout failure for weeks.
            log.warning(
                "kiwisdr closed the connection",
                endpoint=self._endpoint(),
                code=getattr(exc, "close_code", getattr(exc, "code", None)),
                reason=str(getattr(exc, "close_reason", getattr(exc, "reason", ""))),
                stage=stage,
                dialect="fork" if self._fork else "stock",
                frames=frames_seen,
                bytes=bytes_seen,
                connected_s=round(time.monotonic() - _started_at, 1),
            )
            return
        else:
            # Clean server close (async iteration exhausted without an
            # exception) — previously completely silent (slice-120).
            log.warning(
                "kiwisdr stream ended by server (clean close)",
                endpoint=self._endpoint(),
                stage=stage,
                dialect="fork" if self._fork else "stock",
                frames=frames_seen,
                bytes=bytes_seen,
                connected_s=round(time.monotonic() - _started_at, 1),
            )
        finally:
            if keepalive is not None:
                keepalive.cancel()
            if wf_task is not None:
                wf_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await wf_task
            await connection.close()
            # Slice-6.5: clear the runtime-gain connection handle.
            self._connection = None

    def _decode_snd_frame(self, message: Any) -> np.ndarray | None:
        """Decode one ``SND`` IQ packet (20-byte header, BE int16).

        Used by both dialects (slice-120): stock KiwiSDR frames are
        ``SND``-tagged with the identical layout (flags + u32 LE seq +
        smeter BE + 10-byte GPS/IQ subheader), per the official
        kiwiclient ``_process_aud`` format.

        Returns complex64 at ``iq_sample_rate`` (resampled from the
        server's audio_rate when they differ), or None for non-IQ /
        malformed frames.
        """
        if not isinstance(message, (bytes, bytearray)) or len(message) <= _SND_IQ_HEADER_BYTES:
            return None
        frame = bytes(message)
        if frame[:3] != b"SND":
            return None
        flags = frame[3]
        if not (flags & _SND_FLAG_IQ):
            if not self._snd_iq_warned:
                self._snd_iq_warned = True
                log.warning(
                    "kiwisdr SND frame without IQ flag — skipping (mod=iq not active?)",
                    endpoint=self._endpoint(),
                    flags=flags,
                )
            return None
        payload = frame[_SND_IQ_HEADER_BYTES:]
        payload = payload[: len(payload) - (len(payload) % 4)]
        if not payload:
            return None
        dtype = "<i2" if (flags & _SND_FLAG_LE) else ">i2"
        raw = np.frombuffer(payload, dtype=dtype).astype(np.int16)
        chunk = cs16_to_cf32(raw)
        in_rate = self._snd_rate or self.iq_sample_rate
        if in_rate != self.iq_sample_rate:
            if self._resampler is None:
                self._resampler = _StreamResampler(in_rate, self.iq_sample_rate)
                log.info(
                    "kiwisdr SND rate adaptation",
                    endpoint=self._endpoint(),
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
            log.info(
                "kiwisdr setup burst sent",
                endpoint=self._endpoint(),
                count=len(setup_messages),
                mod=setup_messages[-3] if len(setup_messages) > 2 else "",
            )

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
            # INFO (not DEBUG): the debug ring runs at INFO in prod, so
            # handshake chatter must be INFO to be diagnosable later.
            log.info(
                "kiwisdr MSG (handshake)",
                endpoint=self._endpoint(),
                text=text[:220],
            )
            if "sample_rate=" in text:
                await _send_setup()
            await self._handle_text(connection, text)
            if "badp=" in text:
                # Explicit refusal (bad password, rate limit, ...): fail
                # fast with the code instead of tuning into a dead socket
                # (slice-101; observed badp=5 when servers rate-limit us).
                value = text.split("badp=", 1)[1].split()[0].strip(",") if "badp=" in text else ""
                log.info(
                    "kiwisdr auth verdict",
                    endpoint=self._endpoint(),
                    badp=value,
                )
                if value not in ("0", ""):
                    raise _KiwiPolicyError(
                        f"kiwisdr auth refused (badp={value}) at {self._endpoint()} "
                        "— server may require a password or be rate-limiting this IP"
                    )
                # Burst on badp=0 too (slice-120 heppen.be trace): some
                # stock servers send badp BEFORE sample_rate, and
                # returning here without the burst left the session
                # stale forever (no mod=, no frames). Fork dialect
                # needs it here as well (slice-113). _send_setup is
                # idempotent, so firing on both triggers is safe.
                await _send_setup()
                return

    async def _keepalive_loop(self, connection: Any) -> None:
        try:
            while True:
                await asyncio.sleep(_KEEPALIVE_S)
                await connection.send("SET keepalive")
        except Exception:  # noqa: BLE001 — closed/cancelled sockets end the loop
            return

    def _set_stage(self, stage: str, detail: str = "") -> None:
        self._stage = stage
        self._stage_since = time.monotonic()
        self._stage_detail = detail

    def connect_stage_info(self) -> dict[str, Any]:
        """Stage telemetry for session.connection_status (slice-161)."""
        now = time.monotonic()
        info: dict[str, Any] = {
            "stage": self._stage,
            "stage_since_s": round(now - self._stage_since, 1) if self._stage_since else None,
            "detail": self._stage_detail,
            "last_error": self._last_error,
        }
        if self._reconnect_attempt:
            info["reconnect"] = {
                "attempt": self._reconnect_attempt,
                "next_in_s": max(0.0, round(self._reconnect_next_at - now, 1)),
            }
        return info

    def take_spectrum(self) -> tuple[np.ndarray, int, int] | None:
        """Newest unread W/F row as (dBm bins, center Hz, span Hz)."""
        row, self._wf_row = getattr(self, "_wf_row", None), None
        return row

    def take_spectrums(self) -> list[tuple[np.ndarray, int, int]]:
        """All queued W/F rows (slice-159): draining only the newest
        dropped burst rows, which read as waterfall hang-then-jump."""
        rows = getattr(self._wf_rows, "copy", None)
        if rows is None:
            return []
        out = list(self._wf_rows)
        self._wf_rows.clear()
        self._wf_row = None
        return out

    async def _wf_companion_loop(self, wf_uri: str, pwd: str) -> None:
        """Stock-dialect W/F companion socket (slice-120).

        Mirrors the browser/official-client pairing: auth, SERVER DE
        greeting, minimal waterfall setup, drained continuously with
        app keepalive. Failure is non-fatal — the SND stream continues
        without it (logged, never raised).
        """
        endpoint = f"{self._endpoint()}"
        # Slice-159: retry forever with backoff. Servers reap idle/
        # long-lived WF sockets; the previous one-shot loop meant a
        # single drop silently demoted the session to the slow local
        # FFT fallback for the rest of its life (2.4 fps waterfall).
        backoff = 2.0
        while True:
            try:
                async with websockets.connect(
                    wf_uri, open_timeout=self.connect_timeout, ping_interval=None
                ) as wf:
                    await wf.send(_AUTH_FMT.format(pwd=pwd))
                    # Per-attempt state dict: view() closure binds the
                    # dict (not loop vars — ruff B023), bandwidth=
                    # tokens update it in place.
                    view_state = {
                        "zoom": max(0, min(14, int(self.wf_zoom))) if self.wf_enabled else 0,
                        "max_khz": _WF_MAX_KHZ,
                    }
                    zoom = view_state["zoom"]

                    def view(hz: int, _st: dict[str, float] = view_state) -> str:
                        z = int(_st["zoom"])
                        mk = _st["max_khz"]
                        half = mk / 2**z / 2
                        khz = max(half, min(mk - half, hz / 1000.0)) if z else 0.0
                        return f"SET zoom={z} cf={khz:.6f}"

                    viewed = getattr(self, "_wf_target_hz", 0)
                    setup = [
                        "SERVER DE CLIENT openwebrx.js W/F",
                        "SET send_dB=1",
                        view(viewed),
                        "SET maxdb=0 mindb=-100",
                        f"SET wf_speed={6 if self.wf_enabled else 1}",
                        "SET wf_comp=0",
                    ]
                    for msg in setup:
                        await wf.send(msg)
                    log.info("kiwisdr WF companion open", endpoint=endpoint)
                    # Independent keepalive task: tying it to recv timeout
                    # (first attempt) meant keepalive was never sent while
                    # WF frames flowed — the server reaped WF, then SND,
                    # at ~10 s (slice-120 live trace).
                    ka = asyncio.create_task(self._keepalive_loop(wf))
                    try:
                        while True:
                            message = await wf.recv()
                            backoff = 2.0  # flowing — reset retry delay
                            text = self._msg_text(message)
                            if text is not None:
                                for token in text.split():
                                    if token.startswith("bandwidth="):
                                        with contextlib.suppress(ValueError):
                                            view_state["max_khz"] = float(token[10:]) / 1000.0
                                    elif token == "wf_setup":
                                        # Official client configures on this.
                                        for msg in setup[1:]:
                                            await wf.send(msg)
                            elif self.wf_enabled:
                                assert not isinstance(message, str)
                                row = parse_wf_frame(bytes(message), view_state["max_khz"])
                                if row is not None:
                                    self._wf_row = row
                                    queue = getattr(self, "_wf_rows", None)
                                    if queue is not None:
                                        queue.append(row)
                            # Follow tuning once it nears the edge of the view.
                            target = getattr(self, "_wf_target_hz", viewed)
                            if zoom and abs(target - viewed) > view_state["max_khz"] * 1000 / 2**zoom * 0.4:
                                viewed = target
                                await wf.send(view(viewed))
                    finally:
                        ka.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — companion is best-effort
                log.warning(
                    "kiwisdr WF companion ended (SND unaffected, retrying)",
                    endpoint=endpoint,
                    error=str(exc),
                    retry_in_s=backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    def set_runtime_frequency(self, hz: int) -> bool:
        """Queue a capture retune on the live connection (slice-124).

        The Kiwi capture span is only ±iq_sample_rate/2 around the
        spawn center; without this, session tuning fell into the
        legacy label-only path and demodulated garbage (static).
        Slice-125: frequencies beyond the KiwiSDR hardware range
        (0–30 MHz; 32 MHz guard) are rejected — a 2 GHz UI slider
        sent literal 98.5 MHz retunes in the wild.
        """
        if hz <= 0 or hz > 32_000_000:
            log.warning(
                "kiwisdr runtime retune rejected (outside Kiwi range)",
                endpoint=self._endpoint(),
                freq=int(hz),
            )
            return False
        with contextlib.suppress(asyncio.QueueEmpty):
            self._freq_q.get_nowait()
        self._freq_q.put_nowait(int(hz))
        self._wf_target_hz = int(hz)
        return True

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

        ``audio_rate=<n>`` gets ``SET AR OK in=<n> out=<our rate>``
        once per rate. Terminal owner-policy tokens (``too_busy``,
        ``down``, ``exclusive_use``, ``inactivity_timeout``,
        ``ip_limit``, ``password_timeout``, ``reason_disabled``,
        ``kiwi_kick``/``kick_by_admin``, non-zero ``badp``) raise
        `_KiwiPolicyError` — honest, never auto-retried (slice-123).
        ``redirect`` raises `_KiwiRedirect` for the spawn wrapper to
        follow (hop-limited, ext_api re-checked per hop). Everything
        else (identity/config/load chatter) is informational.
        """
        text = message[4:] if message.startswith("MSG ") else message
        log.debug(
            "kiwisdr MSG",
            endpoint=self._endpoint(),
            text=message[:220],
        )
        for token in text.split():
            key, sep, value = token.partition("=")
            if not sep:
                continue
            if key == "too_busy":
                # Owner policy (slice-120, ext_api=0): server plays
                # ~10 s, sends too_busy and hangs up. Fail honestly
                # instead of a silent clean-close. value=0 means the
                # receiver refuses third-party apps outright.
                log.warning(
                    "kiwisdr too_busy",
                    endpoint=self._endpoint(),
                    value=value,
                    text=message[:220],
                )
                if value == "0":
                    raise _KiwiPolicyError(
                        f"Receiver at {self._endpoint()} refuses "
                        "third-party apps (ext_api=0 owner policy) — "
                        "pick another receiver or ask the owner"
                    )
                raise _KiwiPolicyError(
                    f"Receiver app channels full (too_busy={value}) "
                    f"at {self._endpoint()}"
                )
            if key == "down":
                log.warning(
                    "kiwisdr down",
                    endpoint=self._endpoint(),
                    text=message[:220],
                )
                raise _KiwiPolicyError(f"Receiver at {self._endpoint()} is down")
            if key == "redirect":
                target = _parse_redirect(value)
                log.warning(
                    "kiwisdr redirect",
                    endpoint=self._endpoint(),
                    value=value,
                    target=target,
                )
                if target is None:
                    raise _KiwiPolicyError(
                        f"Unparseable redirect from {self._endpoint()}: {value[:120]}"
                    )
                raise _KiwiRedirect(*target)
            if key == "camp_disconnect":
                log.warning(
                    "kiwisdr server notice",
                    endpoint=self._endpoint(),
                    token=key,
                    value=value,
                )
                continue
            # Slice-123: terminal owner-policy tokens (names verified
            # against the served kiwi.js MSG dispatch). All are policy
            # refusals — surface honestly, never auto-retry.
            if key == "exclusive_use":
                raise _KiwiPolicyError(
                    f"Receiver at {self._endpoint()} is locked for special "
                    "use (exclusive_use — e.g. a DRM extension owns all channels)"
                )
            if key == "inactivity_timeout":
                raise _KiwiPolicyError(
                    f"Receiver at {self._endpoint()} disconnected us: "
                    f"inactivity timeout ({value} min policy)"
                )
            if key == "ip_limit":
                from urllib.parse import unquote

                mins = unquote(value).split(",")[0].strip()
                raise _KiwiPolicyError(
                    f"Receiver at {self._endpoint()} 24-hour IP limit "
                    f"reached (allowance {mins} min) — owner exemption required"
                )
            if key == "password_timeout":
                raise _KiwiPolicyError(
                    f"Receiver at {self._endpoint()} timed out waiting "
                    "for password entry (password_timeout)"
                )
            if key == "reason_disabled":
                from urllib.parse import unquote

                reason = unquote(value).strip()
                suffix = f": {reason}" if reason else ""
                raise _KiwiPolicyError(
                    f"Receiver at {self._endpoint()} disabled user "
                    f"connections (reason_disabled){suffix}"
                )
            if key in ("kiwi_kick", "kick_by_admin"):
                from urllib.parse import unquote

                reason = unquote(value).strip()
                raise _KiwiPolicyError(
                    f"Kicked by admin at {self._endpoint()}"
                    + (f": {reason}" if reason else " (no reason given)")
                )
            if key == "badp" and value not in ("0", ""):
                # Non-zero badp mid-stream is a terminal refusal too
                # (slice-123), not a warning to limp past.
                log.warning(
                    "kiwisdr auth refused (mid-stream)",
                    endpoint=self._endpoint(),
                    badp=value,
                    text=message[:220],
                )
                raise _KiwiPolicyError(
                    f"Kiwi auth refused (badp={value}) at {self._endpoint()} "
                    "— bad password, channels busy, or rate-limited"
                )
            if key == "audio_rate":
                try:
                    in_rate = int(float(value))
                except ValueError:
                    continue
                if in_rate and in_rate != self._ar_replied_rate:
                    self._ar_replied_rate = in_rate
                    if in_rate != self._snd_rate:
                        self._snd_rate = in_rate
                        self._resampler = None  # rebuild on next frame
                    await connection.send(
                        _SET_AR_CONFIRM_FMT.format(
                            in_rate=in_rate, out_rate=self.iq_sample_rate
                        )
                    )
                    log.info(
                        "kiwisdr AR OK sent",
                        endpoint=self._endpoint(),
                        in_rate=in_rate,
                        out_rate=self.iq_sample_rate,
                    )
    async def close(self) -> None:
        return None
