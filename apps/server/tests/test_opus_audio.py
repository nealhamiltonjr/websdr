"""Opus audio codec tests (slice-74).

Encoder round-trip is skipped (not failed) when libopus is absent —
the Docker test image installs libopus0, so in CI/Docker it runs.
Session-level tests verify v3 header packing and codec switching.
"""

from __future__ import annotations

import struct

import numpy as np
import pytest

from openwebrx_plus.dsp.opus_codec import OpusEncoder
from openwebrx_plus.sessions import create_session, destroy_session
from openwebrx_plus.sessions.receiver_session import (
    AUDIO_CODEC_OPUS,
    AUDIO_CODEC_PCM,
    AUDIO_HEADER_MAGIC,
    AUDIO_HEADER_SIZE_BYTES,
)


def _sine_pcm(n: int = 160, rate: int = 8000) -> bytes:
    t = np.arange(n, dtype=np.float32) / rate
    samples = (np.sin(2 * np.pi * 1000.0 * t) * 12000).astype("<i2")
    return samples.tobytes()


def test_opus_encoder_packets() -> None:
    try:
        enc = OpusEncoder(8000)
    except (RuntimeError, OSError) as exc:
        pytest.skip(f"libopus unavailable: {exc}")
    try:
        packet = enc.encode(_sine_pcm())
        assert 0 < len(packet) < 320  # smaller than the 320-byte PCM frame
    finally:
        enc.close()


def test_opus_encoder_buffered_accumulates_20ms_frames() -> None:
    try:
        enc = OpusEncoder(8000)
    except (RuntimeError, OSError) as exc:
        pytest.skip(f"libopus unavailable: {exc}")
    try:
        pcm = _sine_pcm()
        assert enc.frame_samples == 160
        assert enc.encode_buffered(pcm[:80]) == []  # 40 samples: incomplete
        packets = enc.encode_buffered(pcm[80:])  # +120 = one 160-sample frame
        assert len(packets) == 1 and 0 < len(packets[0]) < 320
        # Odd trailing byte is dropped, split frames still packetize.
        packets = enc.encode_buffered(pcm + b"\x00")
        assert len(packets) == 1
    finally:
        enc.close()


@pytest.mark.asyncio
async def test_session_opus_packing_and_codec_switch() -> None:
    session = create_session(
        receiver_id="rx-opus-test",
        center_freq=14_150_000,
        sample_rate=250_000,
        mode="USB",
        source_type="simulated",
        source_kwargs={"sample_rate": 250_000, "realtime": False},
    )
    try:
        pcm = np.frombuffer(_sine_pcm(), dtype="<i2").copy()
        # PCM default: v3 header, codec 0, body is the PCM itself.
        frame = session._pack_audio_frame(pcm, 8000, 7, 12345)
        magic, ver, rate, count, codec, seq, sidx = struct.unpack(
            "<IIIIIQQ", frame[:AUDIO_HEADER_SIZE_BYTES]
        )
        assert (magic, ver, codec) == (AUDIO_HEADER_MAGIC, 3, AUDIO_CODEC_PCM)
        assert (rate, count, seq, sidx) == (8000, 160, 7, 12345)
        assert len(frame) == AUDIO_HEADER_SIZE_BYTES + 320

        ok, _ = session.set_audio_codec("opus")
        if not ok:
            pytest.skip("opus unavailable in this environment")
        frame = session._pack_audio_frame(
            pcm, 8000, 8, 12345 + 160, codec=AUDIO_CODEC_OPUS
        )
        magic, ver, rate, count, codec, seq, sidx = struct.unpack(
            "<IIIIIQQ", frame[:AUDIO_HEADER_SIZE_BYTES]
        )
        assert codec == AUDIO_CODEC_OPUS
        assert count == 160  # PCM sample count, not packet bytes
        assert 0 < len(frame) - AUDIO_HEADER_SIZE_BYTES < 320

        ok, reason = session.set_audio_codec("mp3")
        assert ok is False and "must be" in reason
        assert session.audio_codec == "opus"  # unchanged on refusal

        ok, _ = session.set_audio_codec("pcm")
        assert ok is True and session._opus_encoder is None
    finally:
        await destroy_session("rx-opus-test")
