"""Opus encoder for audio frames (slice-74) — thin ctypes wrapper.

The server encodes each session's demodulated audio *once* (Opus,
~24 kbps mono speech) and fans the same packets out to every listener;
the browser decodes via WebCodecs with a PCM fallback. Encoding via
ctypes against the system ``libopus`` avoids a Python binding dependency;
if the library is absent, :class:`OpusEncoder` construction raises
RuntimeError and the session stays on PCM (honest fallback, logged).

Frame contract: input is int16 mono PCM at the encoder's sample rate;
each ``encode`` call takes one drained AudioChain chunk (any length —
Opus accepts arbitrary frame sizes, best at 20 ms multiples) and
returns one Opus packet. This is a streaming encoder (no lookahead
games); latency contribution is one packet duration.
"""

from __future__ import annotations

import ctypes
import ctypes.util

OPUS_OK = 0
OPUS_APPLICATION_VOIP = 2048
OPUS_SET_BITRATE_REQUEST = 4002  # opus_encoder_ctl: OPUS_SET_BITRATE


def _load_libopus() -> ctypes.CDLL:
    name = ctypes.util.find_library("opus") or "libopus.so.0"
    return ctypes.CDLL(name)


class OpusEncoder:
    """Streaming mono Opus encoder (ctypes, libopus)."""

    def __init__(self, sample_rate: int, bitrate: int = 24_000) -> None:
        self.sample_rate = sample_rate
        self._lib = _load_libopus()
        lib = self._lib
        lib.opus_encoder_create.restype = ctypes.c_void_p
        lib.opus_encoder_create.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        lib.opus_encode.restype = ctypes.c_int
        lib.opus_encode.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int16),
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_ubyte),
            ctypes.c_int,
        ]
        lib.opus_encoder_ctl.restype = ctypes.c_int
        lib.opus_encoder_ctl.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.opus_encoder_destroy.argtypes = [ctypes.c_void_p]

        err = ctypes.c_int(0)
        handle = lib.opus_encoder_create(sample_rate, 1, OPUS_APPLICATION_VOIP, ctypes.byref(err))
        if err.value != OPUS_OK or not handle:
            raise RuntimeError(f"opus_encoder_create failed (error {err.value})")
        self._handle: int = handle
        lib.opus_encoder_ctl(self._handle, OPUS_SET_BITRATE_REQUEST, bitrate)
        self._out_buf = (ctypes.c_ubyte * 4000)()
        # Opus only accepts 2.5–60 ms frames (at 8 kHz: 20/40/80/160/320/
        # 480 samples). AudioChain chunks are arbitrary sizes, so buffer
        # until a full 20 ms frame is available.
        self.frame_samples = sample_rate // 50
        self._pending = bytearray()

    def _encode_raw(self, pcm_int16_le: bytes) -> bytes:
        n = len(pcm_int16_le) // 2
        samples = (ctypes.c_int16 * n).from_buffer_copy(pcm_int16_le[: n * 2])
        written = self._lib.opus_encode(
            self._handle, samples, n, self._out_buf, ctypes.sizeof(self._out_buf)
        )
        if written < 0:
            raise RuntimeError(f"opus_encode failed ({written})")
        return bytes(self._out_buf[:written])

    def encode(self, pcm_int16_le: bytes) -> bytes:
        """Encode exactly one valid-size frame of int16-LE PCM → packet."""
        return self._encode_raw(pcm_int16_le[: self.frame_samples * 2])

    def encode_buffered(self, pcm_int16_le: bytes) -> list[bytes]:
        """Buffer PCM and return one packet per complete 20 ms frame."""
        self._pending += pcm_int16_le[: len(pcm_int16_le) // 2 * 2]
        packets: list[bytes] = []
        need = self.frame_samples * 2
        while len(self._pending) >= need:
            packets.append(self._encode_raw(bytes(self._pending[:need])))
            del self._pending[:need]
        return packets

    def close(self) -> None:
        if self._handle:
            self._lib.opus_encoder_destroy(self._handle)
            self._handle = 0


__all__ = ["OpusEncoder"]
