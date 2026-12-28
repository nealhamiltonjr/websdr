"""Server-side ReceiverSession — owns one source, one DSP chain, one freq/mode.

This is the counterpart of the frontend ReceiverSession. The frontend session
is a thin proxy; this server-side session holds the real state:
  - The Source (subscribed and streaming IQ)
  - The DSP chains (pycsdr FftChain + AudioChain per ADR-004; optional
    DeepFilterNet on the audio path per ADR-002)
  - A list of WebSocket subscribers (clients receiving FFT + audio + metadata)
  - A configurable FFT frame rate and bin count
  - An IqHub (ADR-005): the session consumes its own source THROUGH the
    hub, so VFO sub-receiver taps can share the same stream. The hub is
    created lazily on start() and destroyed on stop().

Slice-3 status: pycsdr is live. The numpy FFT / magnitude-demod stubs are
replaced by pycsdr's SIMD C++ blocks (Fft → LogAveragePower → FftSwap for
the waterfall; Shift → FirDecimate → Bandpass → demod → AudioResampler →
Convert for the audio path). Binary wire formats are unchanged — see
packages/shared-types/src/{fft,audio}.ts.

Timing model: real-time sources (hardware, paced file/simulated replay)
flow at wall-clock rate; ``fft_fps`` throttles the FFT *broadcast* (surplus
frames are dropped — a 10 fps waterfall doesn't need 2300 fps of FFT),
while audio frames are never dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import struct
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import numpy as np
import structlog

from ..config import Settings
from ..dsp import AIDenoiser, AIDenoiserConfig, AudioChain, DSPParams, FftChain, IQPreprocessor
from ..dsp.ai_denoise_rust import RustAIDenoiser
from ..dsp.ai_denoise_rust import is_available as rust_denoiser_available
from ..dsp.audio import effective_cuts, resolve_demod_mode
from ..dsp.opus_codec import OpusEncoder
from ..plugins.audio_stages import SupervisedStageAdapter
from ..plugins.base import (
    DecoderAlreadyAttached,
    DecoderAttachContext,
    DecoderAttachError,
    DecoderPlugin,
)
from ..plugins.registry import audio_stage_registry, decoder_registry
from ..plugins.supervisor import get_supervisor
from ..recording import peek_iq_recorder
from ..sources.base import (
    RemoteAudioFrame,
    RemoteDecoderEvent,
    RemoteFftFrame,
    RemoteSecondaryFftFrame,
    Source,
    SourceRegistry,
)
from ..sources.file_source import FileSource
from ..sources.wideband import IqHub, destroy_hub, get_or_create_hub
from ..student_model import StudentModel, correct_event, load_student_model

log = structlog.get_logger(__name__)

# Wire-format constants — MUST match packages/shared-types/src/fft.ts
# Protocol v2 (slice-70): u64 Hz (float32 quantized tuning above ~16 MHz),
# per-channel seq + first-sample-index (loss/jitter measurable client-side),
# int16 centi-dB bins (half the v1 float32 body, 0.01 dB resolution).
FFT_HEADER_MAGIC = 0x4F465257  # "WRFO"
FFT_HEADER_VERSION = 2
FFT_HEADER_SIZE_BYTES = 56

# <IIIQQQQffI: magic version rxIdHash centerHz(u64) sampleRate(u64) seq(u64)
#              sampleIndex(u64) minDb maxDb binCount  → 12+32+8+4 = 56 bytes
# Range stamped on dBm spectrum frames (see web lib/signalLevel.ts).
DBM_MIN_DB = -137.0
DBM_MAX_DB = -13.0
_HEADER_PACK_FMT = "<IIIQQQQffI"

# Slice-22: secondary FFT wire format. Same v2 layout as the primary FFT,
# distinct magic so the frontend WS demux routes the frames to a separate
# stream. MUST match packages/shared-types/src/fft.ts.
SECONDARY_FFT_HEADER_MAGIC = 0x46535257  # "WRSF"
SECONDARY_FFT_HEADER_VERSION = 2
SECONDARY_FFT_HEADER_SIZE_BYTES = 56

# Wire-format constants — MUST match packages/shared-types/src/audio.ts
# v2 adds seq(u64) + sampleIndex(u64); v3 (slice-74) adds codec(u32):
# "<IIIIIQQ" = 36 bytes. frameCount always counts PCM samples (for Opus
# frames the body is one packet; the count is the decoded sample count).
AUDIO_HEADER_MAGIC = 0x41554449  # "AUDI"
AUDIO_HEADER_VERSION = 3
AUDIO_HEADER_SIZE_BYTES = 36
AUDIO_PACK_FMT = "<IIIIIQQ"  # magic version sampleRate frameCount codec seq sampleIndex
AUDIO_CODEC_PCM = 0
AUDIO_CODEC_OPUS = 1
AUDIO_SAMPLE_RATE = 8000  # Hz, mono Int16 PCM

# ADR-002 DSP+AI cascade — the four-mode control surface. raw + classic are
# LIVE (AudioChain conditioning topology, slice-4.7); ai + cascade now run
# the in-process AIDenoiser (Stage 2a, slice-10 — a real spectral-
# subtraction noise reducer that ships before DeepFilterNet). The gate
# `AI_DSP_MODES_AVAILABLE` was flipped to True in slice-10.
DSP_MODES = ("raw", "classic", "ai", "cascade")
AI_DSP_MODES_AVAILABLE = True


def _fnv1a32(text: str) -> int:
    """FNV-1a 32-bit hash — wire receiverIdHash (slice-126; the frontend
    worker recomputes it to verify frames belong to their socket's
    receiver before fan-out)."""
    h = 2166136261
    for b in text.encode("utf-8"):
        h ^= b
        h = (h * 16777619) & 0xFFFFFFFF
    return h


def _deepfilternet_enabled() -> bool:
    """Whether the Rust DeepFilterNet3 denoiser is promoted (slice-85).

    The DFN3 cdylib ships in the image and is used only when the
    operator opts in via ``DSPSettings.enable_deepfilternet`` (env
    ``OPENWEBRX_DSP__ENABLE_DEEPFILTERNET=1`` or TOML ``[dsp]``).
    Measured on the eval corpus (scripts/eval_denoise.py): DFN3 beats
    the numpy spectral denoiser at input SNR ≤ 0 dB (the weak-signal
    regime) but loses at ≥ +5 dB, so it is not silently preferred —
    promotion awaits input-conditioning work (see worklog slice-85).
    """
    try:
        return bool(Settings().dsp.enable_deepfilternet)
    except Exception:  # noqa: BLE001 — a broken config must not break AI modes
        return False


def _audio_stage_name() -> str:
    """Configured audio-stage plugin name for AI modes (slice-89).

    Empty (default) keeps the built-in selection. Env:
    ``OPENWEBRX_DSP__AUDIO_STAGE=<registered-stage-name>``.
    """
    try:
        return str(Settings().dsp.audio_stage or "")
    except Exception:  # noqa: BLE001
        return ""


def _gain_range_of(source_type: str) -> tuple[float, float] | None:
    """Manifest gain range for a source type (None = no advertised range)."""
    from ..sources import SourceRegistry

    manifest = SourceRegistry.get_manifest(source_type)
    return manifest.gain_range if manifest is not None else None


@dataclass
class _DecoderAttachment:
    """One running decoder: the plugin instance + its feed task."""

    plugin: DecoderPlugin
    task: asyncio.Task[None]


@dataclass
class ReceiverSession:
    """Server-side counterpart of the frontend ReceiverSession."""

    receiver_id: str
    source: Source
    center_freq: int = 14_205_000
    sample_rate: int = 2_400_000
    mode: str = "USB"
    # Manual gain in dB, or None = auto/AGC (slice-4.7). Applied to the
    # source at spawn time AND live via Source.set_runtime_gain.
    gain: float | None = None
    # ADR-002 DSP mode: "raw" (unconditioned demod output) or "classic"
    # (DC block / deemphasis / limiter). "ai"/"cascade" pending the
    # DeepFilterNet module — see DSP_MODES above.
    dsp_mode: str = "classic"
    # Slice-5.2 fine-grained DSP controls. When any field is non-None,
    # the AudioChain rebuilds with the optional blocks (Agc/Squelch/Gain/
    # NfmDeemphasis/manual bandpass). Changes via set_dsp_params() merge
    # into this struct and trigger a chain rebuild.
    dsp_params: DSPParams = field(default_factory=DSPParams)
    fft_size: int = 1024
    fft_fps: int = 10
    audio_codec: str = "pcm"  # "pcm" | "opus" (slice-74, session-level)
    min_db: float = -100.0
    max_db: float = -20.0
    # WebSocket subscriber queues — each client gets its own queue. Binary
    # frames (FFT/audio) arrive as bytes; decoder events as JSON strings.
    _subscribers: list[asyncio.Queue[bytes | str]] = field(default_factory=list, init=False)
    _stream_task: asyncio.Task[None] | None = field(default=None, init=False)
    _receiver_id_hash: int = field(default=0, init=False)
    # Slice-126: debug audio tap state (see start/stop_audio_tap).
    _tap_wave: Any = field(default=None, init=False, repr=False)
    _tap_path: Path | None = field(default=None, init=False, repr=False)
    _tap_frames: int = field(default=0, init=False, repr=False)
    _tap_samples: int = field(default=0, init=False, repr=False)
    _tap_clicks: int = field(default=0, init=False, repr=False)
    _tap_prev: int = field(default=0, init=False, repr=False)
    _tap_rate: int = field(default=0, init=False, repr=False)
    _fft_chain: FftChain | None = field(default=None, init=False)
    _audio_chain: AudioChain | None = field(default=None, init=False)
    # Slice-7: IQ preprocessor (notch + noise blanker). Built alongside
    # the AudioChain; reconfigured on set_dsp_params. Operates on the
    # raw complex64 chunks from the hub BEFORE they're fed to the
    # pycsdr chains (so both FFT + audio see the cleaned IQ).
    _iq_preprocessor: IQPreprocessor | None = field(default=None, init=False)
    # Slice-10: AI denoiser (Stage 2a of ADR-002 cascade). Instantiated
    # lazily when dsp_mode is first set to 'ai' or 'cascade'; reset on
    # mode/source change so the noise-floor estimate starts fresh.
    _ai_denoiser: AIDenoiser | RustAIDenoiser | SupervisedStageAdapter | None = field(
        default=None, init=False
    )
    # Slice-151: which engine _ai_denoiser actually is (echoed in
    # metadata so the UI can show ground truth): "off" |
    # "spectral-subtraction" | "deepfilternet3" | audio-stage name.
    _denoiser_name: str = field(default="off", init=False, repr=False)
    _hub: IqHub | None = field(default=None, init=False)
    _decoders: dict[str, _DecoderAttachment] = field(default_factory=dict, init=False)
    # Serializes chain swaps (set_mode / set_dsp_mode / stop) against the
    # feed+drain cycle in _run — a rebuild must never interleave with a
    # half-fed old chain (slice-4.7).
    _chain_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    # Lazily-resolved (gain_range, supports_agc) for this session's source
    # type — computed once, read by the 10 fps metadata pump.
    _gain_caps: tuple[tuple[float, float] | None, bool] | None = field(
        default=None, init=False, repr=False
    )
    # Protocol-v2 stream counters. Seq increments per *drained* frame
    # (including fps-throttled FFT frames we don't broadcast) so clients
    # can measure loss/gaps; sample_index advances by frame size.
    _fft_seq: int = field(default=0, init=False, repr=False)
    # Connection health (slice-99): last frame timestamp (monotonic) +
    # terminal stream error, surfaced via connection_status() so the UI
    # can show live/stale/error instead of silently-empty panels.
    _last_frame_at: float = field(default=0.0, init=False, repr=False)
    _stream_error: str = field(default="", init=False, repr=False)
    _fft_sample_next: int = field(default=0, init=False, repr=False)
    _secondary_seq: int = field(default=0, init=False, repr=False)
    _secondary_sample_next: int = field(default=0, init=False, repr=False)
    _audio_seq: int = field(default=0, init=False, repr=False)
    _audio_sample_next: int = field(default=0, init=False, repr=False)
    _opus_encoder: OpusEncoder | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        # Stable hash of the receiver_id (32-bit FNV-1a, for wire format;
        # slice-126 — frontend worker verifies it per frame).
        self._receiver_id_hash = _fnv1a32(self.receiver_id)
        if (
            self.fft_size < 256
            or self.fft_size > 65536
            or (self.fft_size & (self.fft_size - 1)) != 0
        ):
            raise ValueError(
                f"fft_size must be a power of two in [256, 65536], got {self.fft_size}"
            )
        if not (1 <= self.fft_fps <= 60):
            raise ValueError(f"fft_fps must be in [1, 60], got {self.fft_fps}")

    def _build_fft_chain(self) -> FftChain:
        return FftChain(
            fft_size=self.fft_size,
            avg_number=1,
            add_db=-10.0,
            center_freq=self.center_freq,
            sample_rate=self.sample_rate,
            min_db=self.min_db,
            max_db=self.max_db,
        )

    def denoiser_name(self) -> str:
        """Active AI denoiser engine for metadata echo (slice-151)."""
        return self._denoiser_name if self._ai_denoiser is not None else "off"

    def effective_dsp_cuts(self) -> tuple[float, float]:
        """(low_hz, high_hz) the audio chain will actually use."""
        return effective_cuts(self.mode, self.dsp_params)

    def calibration(self) -> dict[str, Any]:
        """Effective level-calibration profile for this session's source."""
        from ..config.calibration import get_calibration_service

        return get_calibration_service().profile_for(self.source.info.type).to_dict()

    def connection_status(self) -> dict[str, Any]:
        """Live connection health for UI/REST (slice-99).

        States: ``streaming`` (frames flowing), ``stale`` (task alive
        but no frame for >5 s), ``error`` (stream died with an error),
        ``idle`` (not started). ``error`` carries the terminal stream
        exception text when present.
        """
        age: float | None = None
        if self._last_frame_at > 0:
            age = round(time.monotonic() - self._last_frame_at, 1)
        task = self._stream_task
        running = task is not None and not task.done()
        if self._stream_error and (not running or (age is not None and age > 10.0)):
            state = "error"
        elif running and age is not None and age <= 5.0:
            state = "streaming"
        elif running:
            state = "stale"
        else:
            state = "idle"
        # Slice-161: explain WHY — hub pump error, source stage
        # telemetry (Kiwi handshake/retry), or plain silence.
        stage_info: dict[str, Any] = {}
        getter = getattr(self.source, "connect_stage_info", None)
        if callable(getter):
            try:
                stage_info = getter() or {}
            except Exception:  # noqa: BLE001 — status is advisory
                stage_info = {}
        pump_error = getattr(self._hub, "pump_error", None) if self._hub else None
        err_text = self._stream_error or pump_error or stage_info.get("last_error") or ""
        stage = stage_info.get("stage")
        since_s = stage_info.get("stage_since_s")
        if state == "streaming":
            detail = ""
        elif err_text and state == "error":
            detail = str(err_text)
        elif age is None:
            bits = [f"waiting for first frames — stage: {stage}"]
            if since_s is not None:
                bits.append(f"for {since_s}s")
            if stage_info.get("detail"):
                bits.append(f"({stage_info['detail']})")
            detail = " ".join(bits)
        elif state == "stale":
            bits = [f"no frames for {age}s"]
            if err_text:
                bits.append(f"last error: {err_text}")
            elif stage and stage != "streaming":
                bits.append(f"source stage: {stage}" + (f" ({since_s}s)" if since_s is not None else ""))
            detail = " — ".join(bits)
        else:
            detail = str(err_text) if err_text else ""
        out: dict[str, Any] = {
            "state": state,
            "error": self._stream_error or None,
            "last_frame_age_s": age,
            "fft_frames": self._fft_seq,
            "audio_frames": self._audio_seq,
            "detail": detail,
            "stage": stage,
            "stage_since_s": since_s,
        }
        if stage_info.get("reconnect"):
            out["reconnect"] = stage_info["reconnect"]
        if stage_info.get("last_error"):
            out["last_error"] = stage_info["last_error"]
        return out

    async def set_fft_params(
        self, fft_size: int | None = None, fft_fps: int | None = None
    ) -> tuple[bool, str]:
        """Live-change FFT size/fps. Size changes rebuild the FFT chain
        under the chain lock (audio path untouched); seq/sample counters
        keep running so clients see continuity, not a silent reset."""
        if fft_size is not None and (
            fft_size < 256 or fft_size > 65536 or (fft_size & (fft_size - 1)) != 0
        ):
            return False, f"fft_size must be a power of two in [256, 65536], got {fft_size}"
        if fft_fps is not None and not (1 <= fft_fps <= 60):
            return False, f"fft_fps must be in [1, 60], got {fft_fps}"
        async with self._chain_lock:
            if fft_fps is not None:
                self.fft_fps = fft_fps
            if fft_size is not None and fft_size != self.fft_size:
                self.fft_size = fft_size
                if self._fft_chain is not None:
                    old, self._fft_chain = self._fft_chain, self._build_fft_chain()
                    old.stop()
        return True, "ok"

    def set_audio_codec(self, codec: str) -> tuple[bool, str]:
        """Switch session audio between PCM and Opus (slice-74).

        Opus is encoded once per session and fanned out compressed;
        failure to create the encoder (libopus missing) is an honest
        refusal, leaving the session on PCM.
        """
        codec = codec.strip().lower()
        if codec not in ("pcm", "opus"):
            return False, f"audio codec must be 'pcm' or 'opus', got {codec!r}"
        if codec == "opus" and self._opus_encoder is None:
            try:
                self._opus_encoder = OpusEncoder(AUDIO_SAMPLE_RATE)
            except Exception as exc:  # noqa: BLE001 — surfaced as refusal reason
                return False, f"opus unavailable: {exc}"
        if codec == "pcm" and self._opus_encoder is not None:
            self._opus_encoder.close()
            self._opus_encoder = None
        self.audio_codec = codec
        return True, "ok"

    async def start(self) -> None:
        if self._stream_task is not None:
            return
        self._stream_error = ""
        self._last_frame_at = 0.0
        # Display-stream source (ADR-006 federation client): the remote
        # receiver already computed the waterfall + demodulated the audio —
        # there is no IQ, so no pycsdr chains and no IqHub. Frames are
        # repacked into the standard wire formats in _run_display().
        if hasattr(self.source, "display_stream"):
            self._stream_task = asyncio.create_task(self._run_display())
            return
        # File-style sources ignore spawn() rate/freq — adopt the recording's
        # actual values so the FFT header and DSP chains match the data.
        fixed_rate = getattr(self.source, "fixed_sample_rate", None)
        if fixed_rate and int(fixed_rate) != self.sample_rate:
            fixed_center = int(getattr(self.source, "fixed_center_freq", self.center_freq))
            log.info(
                "session adopting source's fixed rate",
                receiver_id=self.receiver_id,
                old_rate=self.sample_rate,
                new_rate=int(fixed_rate),
                old_center=self.center_freq,
                new_center=fixed_center,
            )
            self.sample_rate = int(fixed_rate)
            self.center_freq = fixed_center

        # Build the pycsdr DSP chains (replacing the slice-1 numpy stubs).
        self._fft_chain = self._build_fft_chain()
        self._audio_chain = self._build_audio_chain()
        # Slice-7: build the IQ preprocessor (notch + NB) from the
        # current dsp_params. Reused on set_dsp_params via reconfigure().
        self._iq_preprocessor = IQPreprocessor(
            sample_rate=self.sample_rate,
            params=self.dsp_params,
        )
        # ADR-005: consume through a hub so VFO taps can share this stream.
        # The hub passes self.gain into source.spawn() (pre-start gain),
        # while later changes go through Source.set_runtime_gain.
        self._hub = get_or_create_hub(self)
        await self._hub.start()
        self._stream_task = asyncio.create_task(self._run())

    def _capture_center_hz(self) -> int:
        """Actual IQ capture centre for this session's stream.

        Hub-parent sources WITHOUT runtime retune (file/simulated)
        keep the hub's spawn centre forever — the session centre is
        only the tuned channel within that capture. Runtime-retune
        sources (Kiwi/SpyServer/rtl_tcp/USB) physically recentre,
        so capture centre == session centre. VFO taps DDC-shift
        their channel to DC, so capture centre == session centre.
        """
        hub = self._hub
        if (
            hub is not None
            and getattr(hub, "source", None) is self.source
            and not callable(getattr(self.source, "set_runtime_frequency", None))
        ):
            return int(hub.center_freq)
        return int(self.center_freq)

    def _fft_view(self) -> tuple[int, int]:
        """(centre, rate) stamped on local FFT frames: the capture
        view for legacy hub parents (axis stays on the capture span
        while the tuned marker moves inside it), else the session's
        own centre/rate."""
        hub = self._hub
        if (
            hub is not None
            and getattr(hub, "source", None) is self.source
            and not callable(getattr(self.source, "set_runtime_frequency", None))
        ):
            return int(hub.center_freq), int(hub.sample_rate)
        return int(self.center_freq), int(self.sample_rate)

    def _build_audio_chain(self) -> AudioChain:
        """Construct an AudioChain for the CURRENT mode + dsp_mode + dsp_params.

        Conditioning (DcBlock / WfmDeemphasis / Limit) is ON for:
          - classic: the standard analog-audio path (ADR-002 mode matrix).
          - cascade: classic + AI — the WDSP stages run, then AI denoises.
        It's OFF for raw (no processing) and ai (denoiser only, no conditioning).

        Slice-156: the Shift offset is tuned-centre minus capture
        centre. It was hard-coded 0.0, so legacy (non-retuning)
        sources demodulated the SPAWN centre forever while the UI
        claimed the tuned frequency — everything sounded off-note.
        """
        return AudioChain(
            # Slice-151: alias SAM/NBFM/WBFM onto supported profiles;
            # unresolvable labels (decoder protocols) fall back to
            # USB here — set_mode rejects them before rebuild, so
            # this only guards spawn-time defaults.
            mode=resolve_demod_mode(self.mode) or "USB",  # type: ignore[arg-type]
            input_rate=self.sample_rate,
            output_rate=AUDIO_SAMPLE_RATE,
            channel_offset_hz=float(self.center_freq - self._capture_center_hz()),
            conditioning=(self.dsp_mode in ("classic", "cascade")),
            dsp_params=self.dsp_params,
        )

    async def stop(self) -> None:
        # Decoder feed tasks consume the hub — stop them before the hub
        # itself goes away (detach cancels the task; the hub stream's
        # finally-block unsubscribes its queue).
        for name in list(self._decoders):
            await self.detach_decoder(name)
        if self._stream_task:
            self._stream_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._stream_task
            self._stream_task = None
        if self._fft_chain is not None:
            self._fft_chain.stop()
            self._fft_chain = None
        if self._audio_chain is not None:
            self._audio_chain.stop()
            self._audio_chain = None
        # Slice-7: the IQ preprocessor holds no external resources (it's
        # pure numpy state) — drop the reference so GC can reclaim it.
        self._iq_preprocessor = None
        # Slice-10: the AI denoiser is pure-numpy too — drop it so a
        # re-adopted receiver starts with a fresh noise-floor estimate.
        self._ai_denoiser = None
        # Slice-74: release the Opus encoder; re-adopted sessions start on PCM.
        if self._opus_encoder is not None:
            self._opus_encoder.close()
            self._opus_encoder = None
        self.audio_codec = "pcm"
        # Destroying the hub stops the source once and sentinel-ends every
        # VFO tap sharing it (the hub owns the source lifecycle now).
        # Display-stream sessions never create a hub; destroy_hub is a no-op
        # for them.
        await destroy_hub(self.receiver_id)
        self._hub = None
        # Display-stream sources own a websocket — release the user slot on
        # the far end promptly (ADR-006 etiquette). Only they get an explicit
        # close: IQ sources are owned (and closed) by their IqHub.
        if hasattr(self.source, "display_stream"):
            close = getattr(self.source, "close", None)
            if close is not None:
                await close()

    def subscribe(self) -> asyncio.Queue[bytes | str]:
        q: asyncio.Queue[bytes | str] = asyncio.Queue(maxsize=64)
        self._subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[bytes | str]) -> None:
        if q in self._subscribers:
            self._subscribers.remove(q)

    # ------------------------------------------------------------------
    # Decoder plugins (ADR-003) — tap the session's IQ via its IqHub
    # ------------------------------------------------------------------

    async def attach_decoder(self, name: str) -> dict[str, Any]:
        """Start a decoder plugin on this receiver's IQ stream.

        Raises:
            KeyError: unknown decoder name.
            DecoderAlreadyAttached: this decoder is already running.
            DecoderAttachError: the receiver can't host it (display-stream
                source, or an incompatible sample rate).
        """
        plugin_cls = decoder_registry.get(name)
        if plugin_cls is None:
            raise KeyError(f"unknown decoder: {name!r}")
        if name in self._decoders:
            raise DecoderAlreadyAttached(f"decoder already attached: {name}")
        if hasattr(self.source, "display_stream"):
            raise DecoderAttachError(
                "display-stream receivers carry no raw IQ — attach the "
                "decoder to a local (IQ) receiver instead"
            )
        manifest = plugin_cls.manifest
        if (
            manifest.tap_point == "rf_band"
            and manifest.required_sample_rate is not None
            and self.sample_rate != manifest.required_sample_rate
        ):
            raise DecoderAttachError(
                f"decoder {name!r} requires {manifest.required_sample_rate} S/s; "
                f"this receiver runs {self.sample_rate} S/s"
            )
        # The decoder consumes the hub — make sure it exists (idempotent).
        await self.start()
        hub = self._hub
        assert hub is not None  # IQ sessions always build one in start()
        plugin = plugin_cls()
        # Subprocess plugins spawn their child here so failures surface as
        # attach-time errors (REST 400/502) instead of silent IQ drops.
        await plugin.on_attach(
            DecoderAttachContext(
                receiver_id=self.receiver_id,
                sample_rate=self.sample_rate,
                center_freq=self.center_freq,
            )
        )
        task = asyncio.create_task(
            self._run_decoder(name, plugin),
            name=f"decoder-{self.receiver_id}-{name}",
        )
        self._decoders[name] = _DecoderAttachment(plugin=plugin, task=task)
        get_supervisor().note_attach(name, self.receiver_id)
        log.info(
            "decoder attached",
            receiver_id=self.receiver_id,
            decoder=name,
            tap_point=manifest.tap_point,
        )
        return {"name": name, **plugin.status()}

    async def detach_decoder(self, name: str) -> bool:
        """Stop a running decoder. Returns False if it wasn't attached."""
        attachment = self._decoders.pop(name, None)
        if attachment is None:
            return False
        attachment.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await attachment.task
        # astop() awaits subprocess teardown (bounded, then SIGKILL);
        # in-process plugins default to the sync stop() hook.
        await attachment.plugin.astop()
        get_supervisor().note_detach(name, self.receiver_id)
        log.info("decoder detached", receiver_id=self.receiver_id, decoder=name)
        return True

    def decoder_status(self) -> list[dict[str, Any]]:
        """Live state of every attached decoder (REST polling surface)."""
        return [
            {"name": name, **attachment.plugin.status()}
            for name, attachment in self._decoders.items()
        ]

    async def _run_decoder(self, name: str, plugin: DecoderPlugin) -> None:
        """Feed the plugin from the IQ hub; broadcast its events as JSON.

        Ends gracefully on the hub sentinel (session stop) — same
        lifecycle as the main stream loop.
        """
        hub = self._hub
        assert hub is not None
        supervisor = get_supervisor()
        student = _student_model_for_correction()
        try:
            async for env in hub.stream():
                chunk = env.samples
                t0 = time.perf_counter()
                events = plugin.feed_iq(chunk)
                supervisor.note_feed(name, self.receiver_id, time.perf_counter() - t0)
                for event in events:
                    if student is not None:
                        event = correct_event(event, student)
                    payload = json.dumps(
                        {
                            "type": "decoder",
                            "decoder": name,
                            "receiverId": self.receiver_id,
                            "event": event,
                        }
                    )
                    await self._broadcast(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            supervisor.note_crash(name, self.receiver_id, exc)
            log.exception(
                "decoder stream error",
                receiver_id=self.receiver_id,
                decoder=name,
                error=str(exc),
            )

    async def _run(self) -> None:
        """Main loop: read IQ from the hub, feed pycsdr chains, broadcast.

        The source streams at its natural (real-time) pace. ``fft_fps``
        throttles only the FFT *broadcast* — surplus FFT frames are drained
        and dropped, audio frames are always delivered. This keeps the pycsdr
        rings and hub queues healthy even when a client's waterfall renders
        at a lower rate than the FFT chain produces frames.
        """
        frame_interval = 1.0 / max(1, self.fft_fps)
        wf_seen = float("-inf")  # last source-supplied spectrum row
        last_bcast = 0.0
        hub = self._hub
        assert hub is not None  # set in start()
        try:
            async for env in hub.stream():
                chunk = env.samples
                self._last_frame_at = env.time_ns / 1e9
                # Slice-7: apply IQ preprocessor (notch + NB) before
                # feeding the pycsdr chains. The preprocessor is a pure-
                # numpy filter that runs in the asyncio task; it returns
                # the same complex64 view (no copy) when no stage is
                # active. When the notch or NB IS active, it produces a
                # new array — and we tobytes() that array for the chains.
                iq_arr = np.ascontiguousarray(chunk, dtype=np.complex64)
                # Slice-83: archive raw hub IQ when a recording is active
                # for this receiver (pre-preprocessor, archival fidelity).
                _recorder = peek_iq_recorder()
                if _recorder is not None and _recorder.is_recording(self.receiver_id):
                    _recorder.write(self.receiver_id, iq_arr)
                pre = self._iq_preprocessor
                if pre is not None and pre.active:
                    iq_arr = pre.process(iq_arr)
                iq_bytes = iq_arr.tobytes()
                now = time.monotonic()
                # Feed + drain under the chain lock so a concurrent
                # set_mode/set_dsp_mode rebuild can't interleave with a
                # half-fed old chain (the swap waits for this cycle).
                async with self._chain_lock:
                    # A source with its own spectrum feed (Kiwi W/F) drives
                    # the scopes; the local FFT is the fallback if it stops.
                    # Slice-159: drain ALL queued rows per chunk — taking
                    # only the newest dropped burst rows (hang-then-jump).
                    wf_rows: list[tuple[np.ndarray, int, int]] = []
                    take_many = getattr(self.source, "take_spectrums", None)
                    if callable(take_many):
                        wf_rows = take_many()
                    if not wf_rows:
                        take = getattr(self.source, "take_spectrum", None)
                        single = take() if callable(take) else None
                        wf_rows = [single] if single is not None else []
                    for row in wf_rows:
                        wf_seen = now
                        bins, center, span = row
                        await self._broadcast(
                            self._pack_fft_frame(
                                bins, self._fft_seq, self._fft_sample_next, (center, span)
                            )
                        )
                        self._fft_seq += 1
                        self._fft_sample_next += len(bins)
                    if self._fft_chain is not None:
                        self._fft_chain.feed(iq_bytes)
                        for frame in self._fft_chain.drain():
                            # Seq/sample advance per drained frame (even
                            # fps-dropped ones) so clients can see gaps.
                            seq, sidx = self._fft_seq, self._fft_sample_next
                            self._fft_seq += 1
                            self._fft_sample_next += self.fft_size
                            if now - wf_seen > 3.0 and now - last_bcast >= frame_interval:
                                await self._broadcast(
                                    self._pack_fft_frame(frame.bins, seq, sidx)
                                )
                                last_bcast = now
                            # else: surplus frame intentionally dropped (fps cap)
                    if self._audio_chain is not None:
                        self._audio_chain.feed(iq_bytes)
                        for audio_frame in self._audio_chain.drain():
                            # Type widening so we can reassign to a numpy
                            # array when the AI denoiser runs (slice-10).
                            pcm: memoryview | np.ndarray = audio_frame.pcm
                            # ADR-002 Stage 2a — apply the in-process AI
                            # denoiser when dsp_mode is 'ai' or 'cascade'.
                            # 'cascade' has already passed through the
                            # classic conditioning path (DcBlock / Limit
                            # / WfmDeemphasis) before this point.
                            if self._ai_denoiser is not None and self.dsp_mode in ("ai", "cascade"):
                                # Convert memoryview → int16 ndarray for the denoiser.
                                if isinstance(pcm, memoryview):
                                    arr = np.frombuffer(pcm, dtype="<i2").copy()
                                else:
                                    arr = np.asarray(pcm, dtype="<i2").copy()
                                pcm = self._ai_denoiser.feed(arr)
                            if self._tap_wave is not None:
                                self._tap_write(pcm, audio_frame.sample_rate)
                            for wire in self._pack_audio_frames(pcm):
                                await self._broadcast(wire)
            # Loop ended without cancellation: the source/hub closed underneath
            # us (e.g. remote server dropped the connection) — surface it as a
            # stream error instead of a misleading idle (slice-99).
            # Slice-120: prefer the hub pump's captured source error
            # (e.g. ext_api=0 refusal) over the generic text.
            if not self._stream_error:
                pump_error = self._hub.pump_error if self._hub is not None else ""
                self._stream_error = pump_error or (
                    "stream ended (source closed the connection)"
                )
        except Exception as exc:
            self._stream_error = f"{type(exc).__name__}: {exc}"[:300]
            log.exception("receiver stream error", receiver_id=self.receiver_id, error=str(exc))

    # ------------------------------------------------------------------
    # Display-stream path (remote OpenWebRX receivers, ADR-006)
    # ------------------------------------------------------------------

    @property
    def display_frequency(self) -> int:
        """The frequency the operator thinks of as "the" frequency.

        For local IQ sessions this is the center frequency; for remote
        display sessions it is the tuned VFO (remote center + offset) so the
        UI's frequency display follows dspcontrol tuning.
        """
        tuned = getattr(self.source, "tuned_freq", None)
        return int(tuned) if tuned is not None else self.center_freq

    async def set_frequency(self, freq: int) -> bool:
        """Handle a setFrequency control command. Returns True if applied.

        Display sessions forward the tune to the remote demodulator; raw-IQ
        sources that implement ``set_runtime_frequency`` (slice-15 —
        SpyServer, rtl_tcp, USB drivers) ask the SDR to physically recenter
        on the new frequency; everything else keeps the legacy behavior of
        moving only the session ``center_freq`` (the local Shift block
        performs offset-demod against the still-original IQ stream).
        """
        if freq <= 0:
            return False
        tune = getattr(self.source, "tune", None)
        if callable(tune):
            await tune(freq)
            return True
        # Slice-15: prefer runtime-frequency forwarding to the source when
        # the source can physically retune. This recenter both the IQ
        # stream AND the metadata the frontend uses to label the axis.
        # The local AudioChain's Shift block is built with offset=0
        # (see _build_audio_chain), so once the source retunes the
        # demodulator naturally picks up the new center freq — no Shift
        # adjustment needed.
        apply_freq = getattr(self.source, "set_runtime_frequency", None)
        if callable(apply_freq) and self._stream_task is not None:
            applied = apply_freq(int(freq))
            if applied:
                if freq != self.center_freq:
                    log.info(
                        "setFrequency (source-retuned)",
                        receiver_id=self.receiver_id,
                        old=self.center_freq,
                        new=freq,
                        source_type=self.source.info.type,
                    )
                    self.center_freq = int(freq)
                return True
        if freq != self.center_freq:
            # Slice-124: hub-parent sources without runtime retune
            # (file/simulated) can only demod within the capture span.
            # Beyond it the legacy label-only move produced aliased
            # static (Kiwi 12 kHz span tuned ±MHz). Reject honestly:
            # frontend keeps the current frequency. VFO taps (source
            # is not the hub's own source) are unaffected.
            hub = self._hub
            if (
                hub is not None
                and getattr(hub, "source", None) is self.source
                and abs(int(freq) - int(hub.center_freq)) > int(hub.sample_rate) // 2
            ):
                log.warning(
                    "setFrequency rejected: outside capture span",
                    receiver_id=self.receiver_id,
                    freq=int(freq),
                    hub_center=int(hub.center_freq),
                    span_hz=int(hub.sample_rate),
                )
                return False
            log.info(
                "setFrequency",
                receiver_id=self.receiver_id,
                old=self.center_freq,
                new=freq,
            )
            self.center_freq = freq
            # Slice-156: the demodulator must FOLLOW the tune — the
            # chain's Shift offset is tuned-minus-capture (see
            # _build_audio_chain). Without this rebuild the label
            # moved but the audio stayed at the spawn centre.
            await self._rebuild_audio_chain()
            return True
        return False

    # ------------------------------------------------------------------
    # Debug audio tap (slice-126): WAV of exactly what we send the
    # browser for this receiver, for pop/crackle forensics.
    # ------------------------------------------------------------------

    def start_audio_tap(self, recordings_dir: Path) -> Path:
        """Start recording post-denoise PCM to a WAV (idempotent)."""
        if self._tap_wave is not None and self._tap_path is not None:
            return self._tap_path
        tap_dir = Path(recordings_dir) / "debug-taps"
        tap_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        path = tap_dir / f"{self.receiver_id}-{stamp}.wav"
        self._tap_wave = wave.open(str(path), "wb")  # noqa: SIM115 — long-lived tap, closed in stop_audio_tap
        self._tap_path = path
        self._tap_frames = 0
        self._tap_samples = 0
        self._tap_clicks = 0
        self._tap_prev = 0
        self._tap_rate = 0
        log.info("audio tap started", receiver_id=self.receiver_id, path=str(path))
        return path

    def stop_audio_tap(self) -> dict[str, Any]:
        """Finalize the tap WAV; returns stats (path never None-guarded)."""
        if self._tap_wave is None:
            return {"path": None, "frames": 0, "samples": 0, "clicks": 0, "duration_s": 0.0}
        self._tap_wave.close()
        self._tap_wave = None
        stats = {
            "path": str(self._tap_path),
            "frames": self._tap_frames,
            "samples": self._tap_samples,
            "clicks": self._tap_clicks,
            "duration_s": round(self._tap_samples / self._tap_rate, 2)
            if self._tap_rate
            else 0.0,
        }
        log.info("audio tap stopped", receiver_id=self.receiver_id, **stats)
        return stats

    def _tap_write(self, pcm: Any, rate: int) -> None:
        if self._tap_wave is None:
            return
        arr = np.frombuffer(pcm, dtype="<i2") if isinstance(pcm, memoryview) else np.asarray(pcm, dtype="<i2")
        if self._tap_rate == 0 and arr.size:
            self._tap_rate = int(rate)
            self._tap_wave.setnchannels(1)
            self._tap_wave.setsampwidth(2)
            self._tap_wave.setframerate(self._tap_rate)
        if arr.size:
            # Click detector: |Δsample| > half full-scale between
            # consecutive samples (incl. across frame boundaries).
            joined = np.concatenate([[self._tap_prev], arr.astype(np.int32)])
            self._tap_clicks += int(np.count_nonzero(np.abs(np.diff(joined)) > 16384))
            self._tap_prev = int(arr[-1])
            self._tap_wave.writeframes(arr.astype("<i2").tobytes())
            self._tap_samples += int(arr.size)
        self._tap_frames += 1

    async def set_mode(self, mode: str) -> bool:
        """Handle a setMode control command. Returns True if applied.

        Display sessions forward the mode switch to the remote; local
        sessions update the field AND rebuild the AudioChain so the new
        demodulator actually takes effect (slice-4.7 fix — before this,
        only the metadata echo changed while the original demodulator
        kept running).
        """
        if not mode:
            return False
        set_remote_mode = getattr(self.source, "set_mode", None)
        if callable(set_remote_mode):
            await set_remote_mode(mode)
            self.mode = mode
            return True
        # Slice-151: validate BEFORE mutating — previously an
        # unsupported label (FT8, SAM, …) was stored and then the
        # chain rebuild raised, leaving metadata claiming the new
        # mode while the old demodulator kept running ("modes do
        # nothing"). Reject honestly; the WS handler still reports
        # same-mode re-clicks as applied (idempotent True below).
        if resolve_demod_mode(mode) is None:
            log.warning(
                "setMode rejected: not a demodulator mode",
                receiver_id=self.receiver_id,
                mode=mode,
            )
            return False
        if mode == self.mode:
            return True
        log.info(
            "setMode",
            receiver_id=self.receiver_id,
            old=self.mode,
            new=mode,
        )
        self.mode = mode
        # Slice-158: a mode switch restores the mode's profile filter
        # — manual cuts are usually patched for the OLD sideband
        # (e.g. USB aperture edges dragged across the carrier) and
        # would otherwise override the new mode's cuts verbatim,
        # making USB↔LSB clicks inaudible. Explicit-null merge
        # clears them (slice-151 semantics).
        self.dsp_params = self.dsp_params.merge(
            DSPParams.from_dict({"low_cut_hz": None, "high_cut_hz": None})
        )
        # Rebuild the demodulator for the new mode (display sessions
        # return above; only IQ sessions have a local chain).
        await self._rebuild_audio_chain()
        return True

    # ------------------------------------------------------------------
    # Gain + DSP mode controls (slice-4.7 — de-stubbed setGain/setDSPMode)
    # ------------------------------------------------------------------

    async def set_gain(self, value: float | None) -> tuple[bool, str]:
        """Handle a setGain control command.

        ``value`` is dB (manual gain) or None (auto / AGC where the
        hardware has it; unit gain otherwise). Returns (applied, reason) —
        reason is human-readable and goes straight into a WS error frame
        when applied is False.
        """
        if hasattr(self.source, "display_stream"):
            return False, "gain is managed by the remote receiver"
        # Validate against the source's advertised range, when it has one.
        gain_range = _gain_range_of(self.source.info.type)
        if value is not None and gain_range is not None:
            lo, hi = gain_range
            if not (lo <= value <= hi):
                return False, (
                    f"gain {value:g} dB outside the {self.source.info.type} "
                    f"range [{lo:g}, {hi:g}] dB"
                )
        apply_gain = getattr(self.source, "set_runtime_gain", None)
        if self._stream_task is None:
            # Not started yet: remember it — start() passes it into
            # source.spawn() through the IqHub.
            self.gain = None if value is None else float(value)
            return True, ""
        if not callable(apply_gain):
            return False, (
                f"source {self.source.info.type!r} has no runtime gain control"
            )
        applied = apply_gain(None if value is None else float(value))
        if not applied:
            return False, (
                f"source {self.source.info.type!r} could not apply gain "
                "(not streaming on a gain-capable transport?)"
            )
        self.gain = None if value is None else float(value)
        log.info("setGain", receiver_id=self.receiver_id, gain=self.gain)
        return True, ""

    async def set_dsp_mode(self, mode: str) -> tuple[bool, str]:
        """Handle a setDSPMode control command (ADR-002 four-mode surface).

        raw  → demodulator output unconditioned (no DC block, no WFM
               de-emphasis, no limiter).
        classic → conditioned audio (the default chain).
        ai → demodulator output unconditioned + AIDenoiser (Stage 2a).
        cascade → classic conditioning + AIDenoiser (Stage 2a).
        """
        if mode not in DSP_MODES:
            return False, f"unknown DSP mode {mode!r}; valid: {list(DSP_MODES)}"
        if mode in ("ai", "cascade") and not AI_DSP_MODES_AVAILABLE:
            return False, (
                f"DSP mode {mode!r} requires the AI denoiser "
                "(ADR-002) which is not built yet — use 'raw' or 'classic'"
            )
        if hasattr(self.source, "display_stream"):
            return False, "the remote receiver runs its own DSP chain"
        if mode != self.dsp_mode:
            log.info(
                "setDSPMode",
                receiver_id=self.receiver_id,
                old=self.dsp_mode,
                new=mode,
            )
            self.dsp_mode = mode
            # Slice-10: spin up or reset the AI denoiser when entering/
            # leaving an AI mode. The denoiser is a streaming filter
            # with inter-frame state — a fresh start on mode switch
            # avoids the noise-floor estimate carrying stale samples.
            if mode in ("ai", "cascade"):
                if self._ai_denoiser is None:
                    # Slice-89: a configured audio-stage plugin wins;
                    # construction failure falls through to the built-in
                    # selection (logged, never fatal to the mode switch).
                    stage_name = _audio_stage_name()
                    if stage_name:
                        try:
                            stage = audio_stage_registry.create(stage_name)
                            self._ai_denoiser = SupervisedStageAdapter(stage, self.receiver_id)
                            self._denoiser_name = stage_name
                            log.info("ai denoiser: audio-stage plugin", stage=stage_name)
                        except Exception as exc:  # noqa: BLE001
                            log.warning(
                                "ai denoiser: audio stage unavailable, built-in selection",
                                stage=stage_name,
                                error=str(exc),
                            )
                    # Slice-36/85: use the Rust DeepFilterNet3 cdylib
                    # when built AND promoted via
                    # DSPSettings.enable_deepfilternet (default off —
                    # see _deepfilternet_enabled); otherwise the
                    # pure-numpy AIDenoiser. Native construction failure
                    # also falls back. Both share feed/drain/reset.
                    if self._ai_denoiser is not None:
                        pass
                    elif rust_denoiser_available() and _deepfilternet_enabled():
                        try:
                            self._ai_denoiser = RustAIDenoiser(frame_size=480)
                            self._denoiser_name = "deepfilternet3"
                            log.info("ai denoiser: rust DeepFilterNet3 (native)")
                        except Exception as exc:  # noqa: BLE001 — fall back, don't fail the mode switch
                            log.warning(
                                "ai denoiser: native init failed, numpy fallback",
                                error=str(exc),
                            )
                            self._ai_denoiser = AIDenoiser(
                                config=AIDenoiserConfig(sample_rate=AUDIO_SAMPLE_RATE)
                            )
                            self._denoiser_name = "spectral-subtraction"
                    else:
                        self._ai_denoiser = AIDenoiser(
                            config=AIDenoiserConfig(sample_rate=AUDIO_SAMPLE_RATE)
                        )
                        self._denoiser_name = "spectral-subtraction"
                        log.info("ai denoiser: numpy (fallback)")
                else:
                    self._ai_denoiser.reset()
            else:
                # Leaving an AI mode — flush any buffered samples via
                # drain() (preserves the last hop), then drop the denoiser
                # so the wire path doesn't pay the spectral-overhead tax.
                if self._ai_denoiser is not None:
                    close = getattr(self._ai_denoiser, "close", None)
                    if callable(close):
                        close()  # supervisor detach accounting (slice-89)
                    self._ai_denoiser = None
                    self._denoiser_name = "off"
            await self._rebuild_audio_chain()
            return True, ""
        return True, ""

    async def set_dsp_params(self, patch: DSPParams) -> tuple[bool, str]:
        """Merge fine-grained DSP params into the session and rebuild the
        AudioChain if any field actually changed (slice-5.2).

        The patch is a partial update — only non-None fields override the
        corresponding fields on the session's current dsp_params. Setting
        a field back to None (the "use mode default" state) requires the
        caller to send an explicit ``None`` value; pydantic-validated WS
        payloads treat missing fields as "unchanged".

        Returns (applied, reason) like set_gain — when applied is False,
        reason carries the human-readable rejection message.
        """
        if hasattr(self.source, "display_stream"):
            return False, "the remote receiver runs its own DSP chain"
        new_params = self.dsp_params.merge(patch)
        if new_params.to_dict() == self.dsp_params.to_dict():
            return True, ""  # no-op
        log.info(
            "setDSPParams",
            receiver_id=self.receiver_id,
            patch=patch.to_dict(),
        )
        self.dsp_params = new_params
        # Slice-7: reconfigure the IQ preprocessor (notch + NB). The
        # preprocessor is rebuilt from scratch — its IIR state is reset,
        # which is fine because the new params might notch a different
        # frequency entirely.
        if self._iq_preprocessor is not None:
            self._iq_preprocessor.reconfigure(new_params)
        await self._rebuild_audio_chain()
        return True, ""

    async def _rebuild_audio_chain(self) -> None:
        """Swap in a fresh AudioChain for the current mode + dsp_mode.

        The swap happens under the chain lock, so the _run loop never feeds
        a half-torn-down chain. The old chain is stopped (reader thread +
        pycsdr AsyncRunners) AFTER the new one is assigned. Not started
        sessions (no chain yet) are a no-op — start() builds the right
        chain from the current fields.
        """
        if self._stream_task is None or hasattr(self.source, "display_stream"):
            return
        async with self._chain_lock:
            old = self._audio_chain
            self._audio_chain = self._build_audio_chain()
        if old is not None:
            old.stop()

    def gain_capabilities(self) -> tuple[tuple[float, float] | None, bool]:
        """(gainRange, supportsAgc) for THIS session's source — UI hints.

        Cached after the first call (the metadata pump asks at stream fps).
        """
        if self._gain_caps is None:
            from ..sources import SourceRegistry

            manifest = SourceRegistry.get_manifest(self.source.info.type)
            self._gain_caps = (
                (manifest.gain_range, manifest.supports_agc)
                if manifest is not None
                else (None, False)
            )
        return self._gain_caps

    async def _run_display(self) -> None:
        """Remote-display loop: repack remote frames into wire formats.

        No throttling — the remote already paces the stream at its own fft
        fps; slow local subscribers are protected by the bounded broadcast
        queues (frames drop, latency never grows).
        """
        try:
            stream = self.source.display_stream()  # type: ignore[attr-defined]
            async for frame in stream:
                self._last_frame_at = time.monotonic()
                if isinstance(frame, RemoteFftFrame):
                    if frame.center_freq:
                        self.center_freq = int(frame.center_freq)
                    if frame.sample_rate:
                        self.sample_rate = int(frame.sample_rate)
                    if len(frame.bins) != self.fft_size:
                        self.fft_size = len(frame.bins)
                    if frame.min_db is not None:
                        self.min_db = float(frame.min_db)
                    if frame.max_db is not None:
                        self.max_db = float(frame.max_db)
                    seq, sidx = self._fft_seq, self._fft_sample_next
                    self._fft_seq += 1
                    self._fft_sample_next += len(frame.bins)
                    await self._broadcast(self._pack_fft_frame(frame.bins, seq, sidx))
                elif isinstance(frame, RemoteSecondaryFftFrame):
                    # Slice-22: forward the secondary FFT frame as a
                    # separate "WRSF" wire frame so the frontend WS demux
                    # routes it to a secondary waterfall stream. We do NOT
                    # update self.center_freq / sample_rate from the
                    # secondary — those describe the demod channel, not
                    # the wideband span the primary FFT covers.
                    seq, sidx = self._secondary_seq, self._secondary_sample_next
                    self._secondary_seq += 1
                    self._secondary_sample_next += len(frame.bins)
                    await self._broadcast(self._pack_secondary_fft_frame(frame, seq, sidx))
                elif isinstance(frame, RemoteAudioFrame):
                    n_samples = int(frame.pcm.size)
                    await self._broadcast(
                        self._pack_audio_frame(
                            frame.pcm,
                            int(frame.sample_rate),
                            self._audio_seq,
                            self._audio_sample_next,
                        )
                    )
                    self._audio_seq += 1
                    self._audio_sample_next += n_samples
                elif isinstance(frame, RemoteDecoderEvent):
                    # Slice-32: forward the remote decoder event to all
                    # local WS subscribers in the same JSON envelope
                    # shape that local decoders use, so the frontend
                    # viz panels (DigiMessageListViz, AircraftListViz,
                    # VesselListViz) treat remote events identically to
                    # local ones. The "decoder" field carries the
                    # remote's decoder_name (ft8 / adsb / ais / cw / ...)
                    # so the demux in the frontend's WS handler routes
                    # it to the correct viz panel.
                    payload = json.dumps(
                        {
                            "type": "decoder",
                            "decoder": frame.decoder_name,
                            "receiverId": self.receiver_id,
                            "event": frame.event,
                            # Tag the event as remote-sourced so the
                            # frontend can optionally render an indicator
                            # ("remote" badge on the digi-message row).
                            "remote": True,
                        }
                    )
                    await self._broadcast(payload)
            if not self._stream_error:
                self._stream_error = "stream ended (remote closed the connection)"
        except Exception as exc:
            self._stream_error = f"{type(exc).__name__}: {exc}"[:300]
            log.exception(
                "remote display stream error",
                receiver_id=self.receiver_id,
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # Wire-format packing (pycsdr output → binary ws frames)
    # ------------------------------------------------------------------

    @staticmethod
    def _quantize_bins(bins: memoryview | np.ndarray) -> bytes:
        """float32 dB bins → int16 centi-dB body (protocol v2)."""
        # NOTE: np.asarray(memoryview_of_bytes, dtype=float32) would cast
        # byte-wise; interpret the raw buffer as float32 via frombuffer.
        arr = np.frombuffer(bins, dtype="<f4") if isinstance(bins, memoryview) else np.asarray(bins, dtype=np.float32)
        scaled: np.ndarray = np.clip(np.rint(arr * 100.0), -32768, 32767).astype("<i2")
        return scaled.tobytes()

    def _pack_fft_frame(
        self,
        bins: memoryview | np.ndarray,
        seq: int,
        sample_index: int,
        view: tuple[int, int] | None = None,
    ) -> bytes:
        """Pack one FFT frame (protocol v2 header + int16 centi-dB bins).

        ``bins`` is ``fft_size`` float32 dB power values (DC-centered by
        pycsdr's FftSwap). Remote display frames pass the same values as
        float32 ndarrays.
        """
        # Bins go out at their true level. Display leveling belongs to the
        # browser (AutoRanger); shifting here broke level readings.
        arr = (
            np.frombuffer(bins, dtype="<f4")
            if isinstance(bins, memoryview)
            else np.asarray(bins, dtype=np.float32)
        )
        # Slice-156: legacy hub parents stamp the CAPTURE view (the
        # bins span the capture, not the tuned channel).
        fft_center, fft_rate = self._fft_view()
        header = struct.pack(
            _HEADER_PACK_FMT,
            FFT_HEADER_MAGIC,
            FFT_HEADER_VERSION,
            self._receiver_id_hash,
            int(view[0] if view else fft_center),
            int(view[1] if view else fft_rate),
            int(seq),
            int(sample_index),
            # A source-supplied view is in dBm; this range marks it.
            float(DBM_MIN_DB if view else self.min_db),
            float(DBM_MAX_DB if view else self.max_db),
            # Header bin count must describe THIS body: source views
            # (Kiwi W/F) carry 1024 bins regardless of session fft_size.
            int(arr.size),
        )
        return header + self._quantize_bins(arr)

    def _pack_secondary_fft_frame(
        self, frame: RemoteSecondaryFftFrame, seq: int, sample_index: int
    ) -> bytes:
        """Pack one secondary FFT frame into the binary wire format.

        Slice-22: same v2 header layout as the primary, distinct magic
        ("WRSF"). The center_freq / sample_rate come from the remote's
        ``secondary_config`` JSON message — they describe the DEMOD
        channel (much narrower than the wideband span).
        """
        bins = frame.bins
        header = struct.pack(
            _HEADER_PACK_FMT,
            SECONDARY_FFT_HEADER_MAGIC,
            SECONDARY_FFT_HEADER_VERSION,
            self._receiver_id_hash,
            int(frame.center_freq),
            int(frame.sample_rate),
            int(seq),
            int(sample_index),
            float(frame.min_db) if frame.min_db is not None else 0.0,
            float(frame.max_db) if frame.max_db is not None else 0.0,
            len(bins),
        )
        return header + self._quantize_bins(bins)

    def _pack_audio_frame(
        self,
        pcm: memoryview | np.ndarray | bytes,
        sample_rate: int = AUDIO_SAMPLE_RATE,
        seq: int = 0,
        sample_index: int = 0,
        codec: int = AUDIO_CODEC_PCM,
        _body_is_packet: bool = False,
        _frame_count: int | None = None,
    ) -> bytes:
        """Pack one audio frame (protocol v3: PCM or Opus body).

        ``pcm`` is mono int16 samples — from the pycsdr demod chain at
        AUDIO_SAMPLE_RATE, or from a remote receiver at whatever rate the
        far side streams (the header carries it; the frontend AudioPlayer
        resamples on playback). With codec=OPUS the body is one Opus
        packet (frameCount still counts PCM samples); encoder failure
        falls back to a PCM body for that frame.
        """
        if isinstance(pcm, np.ndarray):
            pcm_bytes = np.ascontiguousarray(pcm).astype("<i2", copy=False).tobytes()
        else:
            pcm_bytes = bytes(pcm)
        frame_count = _frame_count if _frame_count is not None else len(pcm_bytes) // 2
        body = pcm_bytes
        if _body_is_packet:
            pass  # body already one Opus packet (see _pack_audio_frames)
        elif codec == AUDIO_CODEC_OPUS and self._opus_encoder is not None:
            try:
                body = self._opus_encoder.encode(pcm_bytes)
            except Exception:  # noqa: BLE001 — per-frame fallback, no stream break
                log.warning("opus encode failed — sending PCM frame", exc_info=True)
                codec = AUDIO_CODEC_PCM
                body = pcm_bytes
        header = struct.pack(
            AUDIO_PACK_FMT,
            AUDIO_HEADER_MAGIC,
            AUDIO_HEADER_VERSION,
            sample_rate,
            frame_count,
            int(codec),
            int(seq),
            int(sample_index),
        )
        return header + body

    def _pack_audio_frames(self, pcm: memoryview | np.ndarray) -> list[bytes]:
        """Pack one drained audio chunk into 0..n wire frames (slice-74).

        PCM: exactly one frame. Opus: the encoder buffers arbitrary
        AudioChain chunk sizes into 20 ms packets — zero frames out
        until a full packet accumulates, then one frame per packet with
        seq/sampleIndex advancing per packet. Counters are owned here.
        """
        if isinstance(pcm, np.ndarray):
            pcm_bytes = np.ascontiguousarray(pcm).astype("<i2", copy=False).tobytes()
        else:
            pcm_bytes = bytes(pcm)
        if self.audio_codec == "opus" and self._opus_encoder is not None:
            try:
                packets = self._opus_encoder.encode_buffered(pcm_bytes)
            except Exception:  # noqa: BLE001 — fall through to one PCM frame
                log.warning("opus encode failed — sending PCM frame", exc_info=True)
                packets = []
                return self._pack_audio_frames_pcm(pcm_bytes)
            frames: list[bytes] = []
            for packet in packets:
                frames.append(
                    self._pack_audio_frame(
                        packet,
                        AUDIO_SAMPLE_RATE,
                        self._audio_seq,
                        self._audio_sample_next,
                        AUDIO_CODEC_OPUS,
                        _body_is_packet=True,
                        _frame_count=self._opus_encoder.frame_samples,
                    )
                )
                self._audio_seq += 1
                self._audio_sample_next += self._opus_encoder.frame_samples
            return frames
        return self._pack_audio_frames_pcm(pcm_bytes)

    def _pack_audio_frames_pcm(self, pcm_bytes: bytes) -> list[bytes]:
        frame = self._pack_audio_frame(
            pcm_bytes, AUDIO_SAMPLE_RATE, self._audio_seq, self._audio_sample_next
        )
        self._audio_seq += 1
        self._audio_sample_next += len(pcm_bytes) // 2
        return [frame]

    async def _broadcast(self, frame: bytes | str) -> None:
        """Fan out to all subscribers. Drop frame if a queue is full."""
        for q in list(self._subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(frame)


_student_cache: dict[str, Any] = {"key": None, "model": None}


def _student_model_for_correction() -> StudentModel | None:
    """Cached student model for decoder-event correction (slice-119).

    Returns None unless ai.student_correction_enabled is set and a
    readable model exists at <recordings_dir>/student-model.json.
    Reloads when the artifact's mtime changes.
    """
    try:
        settings = Settings()
    except Exception:  # noqa: BLE001 — correction is best-effort
        return None
    if not settings.ai.student_correction_enabled:
        return None
    path = Path(settings.recordings_dir) / "student-model.json"
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        log.warning("student correction enabled but model missing", path=str(path))
        return None
    if _student_cache["key"] != key:
        _student_cache["model"] = load_student_model(path)
        _student_cache["key"] = key
        if _student_cache["model"] is None:
            log.warning("student model unreadable", path=str(path))
    return cast(StudentModel | None, _student_cache["model"])


def _default_fixture_path(settings: Settings | None) -> Path:
    """The dev-default IQ recording: baked 20 m evening scene (ADR-005).

    Wired as the default source so the frontend sees realistic signals
    (CW, SSB, FT8 traces, QRN) with zero hardware — swap in a real capture
    or a hardware source any time.
    """
    configured = settings.default_iq_fixture if settings is not None else None
    if configured is not None and str(configured) not in ("", "."):
        return Path(configured)
    return Path(__file__).resolve().parents[2] / "fixtures" / "iq" / "hf_20m_evening.cf32"


def create_default_session(
    receiver_id: str = "rx-default",
    settings: Settings | None = None,
) -> ReceiverSession:
    """Factory for the default session: hardware-free by design.

    Order of preference (ADR-004/005):
      1. settings.default_source_type == "file" (default) → replay the baked
         20 m fixture — real signals, deterministic, no hardware.
      2. any other source_type → SourceRegistry (e.g. rtl_sdr when the user
         configures it on hardware-equipped hosts).
      3. fixture missing → SimulatedSource (always available).
    """
    st = settings or Settings()
    if st.default_source_type == "file":
        fixture = _default_fixture_path(st)
        try:
            src = FileSource(file_path=fixture, loop=True, realtime=True)
            log.info("default session uses IQ fixture", path=str(fixture))
            return ReceiverSession(
                receiver_id=receiver_id,
                source=src,
                center_freq=src.fixed_center_freq,
                sample_rate=src.fixed_sample_rate,
                mode="USB",
            )
        except (FileNotFoundError, ValueError):
            log.warning(
                "default IQ fixture missing — falling back to simulated source",
                path=str(fixture),
                hint="run scripts/generate_iq_fixtures.py",
            )
            source = SourceRegistry.create("simulated")
            return ReceiverSession(
                receiver_id=receiver_id,
                source=source,
                center_freq=st.default_center_freq,
                sample_rate=st.default_sample_rate,
                mode="USB",
            )

    source = SourceRegistry.create(st.default_source_type)
    return ReceiverSession(
        receiver_id=receiver_id,
        source=source,
        center_freq=st.default_center_freq,
        sample_rate=st.default_sample_rate,
        mode="USB",
    )
