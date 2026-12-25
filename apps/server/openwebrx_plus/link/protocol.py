"""OWRX-Link wire format v1 (slice-106).

Binary framing over TCP, modeled on OpenShannon's shape (see
docs/owrx-link-design.md for rationale and provenance):

    frame := magic 'OW' | type u8 | flags u8 | payload_len u32 LE | payload

Text payloads (Hello/Info/State/Set/Status/Notice) are UTF-8
``key=value`` lines. Unknown types/keys are ignored by receivers.

IqBlocks carry a 48-byte header (index, capture time, epoch, slice,
codec/flags, step, noise floor, clipped/lost counters) followed by the
coded payload. v1 codec 0 = raw interleaved int16 (step = 1/32768);
Rice/transform codecs are constants reserved for later phases.
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass

import numpy as np

MAGIC = b"OW"
HEADER_FMT = "<2sBBI"
HEADER_SIZE = struct.calcsize(HEADER_FMT)  # 8
MAX_PAYLOAD = 4 * 1024 * 1024

# Message types (numeric values mirror OpenShannon for familiarity).
MSG_INFO = 1
MSG_STATE = 2
MSG_IQ = 3
MSG_STATUS = 4
MSG_NOTICE = 5
MSG_DROPPED = 6
MSG_PONG = 7
MSG_SET = 16
MSG_HELLO = 17
MSG_PING = 18

# Capability bits (Hello caps, negotiated by intersection).
CAP_TLV = 0x01
CAP_FFT = 0x02
CAP_MULTI_DDC = 0x04
CAP_PING = 0x08
CAP_RESUME = 0x10

CODEC_RAW_INT16 = 0
CODEC_SAMPLES_RICE = 1  # reserved (M4)
CODEC_TRANSFORM = 2  # reserved (M4)

FLAG_GAP_BEFORE = 0x01
FLAG_LOST_BEFORE = 0x02

IQ_HEADER_FMT = "<QqIHBBIffIIB3x"
IQ_HEADER_SIZE = struct.calcsize(IQ_HEADER_FMT)  # 48

DROPPED_FMT = "<QQIHB"  # first_index, count, epoch, slice_id, cause
DROPPED_SIZE = struct.calcsize(DROPPED_FMT)

CAUSE_QUEUE_FULL = 1
CAUSE_RADIO_LOST = 2


def encode_frame(msg_type: int, payload: bytes, flags: int = 0) -> bytes:
    return struct.pack(HEADER_FMT, MAGIC, msg_type, flags, len(payload)) + payload


def encode_text(fields: dict[str, object]) -> bytes:
    lines = "".join(f"{k}={v}\n" for k, v in fields.items())
    return lines.encode("utf-8")


def decode_text(payload: bytes) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in payload.decode("utf-8", "replace").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out


@dataclass(frozen=True)
class IqBlock:
    index: int
    time_ns: int
    epoch: int
    slice_id: int
    codec: int
    flags: int
    samples: np.ndarray  # complex64, decoded
    step: float
    noise_floor_db: float
    clipped: int
    lost_before: int


def encode_iq_block(
    *,
    index: int,
    time_ns: int,
    epoch: int,
    slice_id: int,
    samples: np.ndarray,
    flags: int = 0,
    lost_before: int = 0,
) -> bytes:
    """Encode a chunk of complex64 samples as a codec-0 Iq frame."""
    arr = np.ascontiguousarray(samples, dtype=np.complex64).reshape(-1)
    n = int(arr.size)
    step = 1.0 / 32768.0
    # Noise floor estimate: block power in dBFS (mean |x|^2).
    power = float(np.mean(np.abs(arr.astype(np.complex128)) ** 2)) if n else 0.0
    noise_floor_db = 10.0 * float(np.log10(power)) if power > 0 else -999.0
    clipped = int(np.count_nonzero(np.abs(arr) >= 0.999))
    header = struct.pack(
        IQ_HEADER_FMT,
        index,
        time_ns,
        epoch,
        slice_id,
        CODEC_RAW_INT16,
        flags,
        n,
        step,
        noise_floor_db,
        clipped,
        lost_before,
        0,  # transform_log2 (unused for codec 0)
    )
    interleaved = np.empty(n * 2, dtype=np.int16)
    scaled = np.clip(np.rint(arr.real / step), -32768, 32767).astype(np.int16)
    interleaved[0::2] = scaled
    scaled_q = np.clip(np.rint(arr.imag / step), -32768, 32767).astype(np.int16)
    interleaved[1::2] = scaled_q
    return encode_frame(MSG_IQ, header + interleaved.tobytes())


def decode_iq_block(payload: bytes) -> IqBlock:
    """Decode an Iq frame payload (48-byte header + int16 samples)."""
    if len(payload) < IQ_HEADER_SIZE:
        raise ValueError("Iq payload shorter than 48-byte header")
    (
        index,
        time_ns,
        epoch,
        slice_id,
        codec,
        flags,
        n_samples,
        step,
        noise_floor_db,
        clipped,
        lost_before,
        _transform_log2,
    ) = struct.unpack(IQ_HEADER_FMT, payload[:IQ_HEADER_SIZE])
    body = payload[IQ_HEADER_SIZE:]
    if codec != CODEC_RAW_INT16:
        raise ValueError(f"unsupported OWRX-Link codec {codec} (v1: raw int16 only)")
    raw = np.frombuffer(body, dtype="<i2").astype(np.float32) * float(step)
    expected = n_samples * 2
    if raw.size < expected:
        raise ValueError(f"Iq payload truncated: {raw.size} values for {n_samples} samples")
    raw = raw[:expected]
    samples = (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)
    return IqBlock(
        index=index,
        time_ns=time_ns,
        epoch=epoch,
        slice_id=slice_id,
        codec=codec,
        flags=flags,
        samples=samples,
        step=float(step),
        noise_floor_db=float(noise_floor_db),
        clipped=clipped,
        lost_before=lost_before,
    )


async def read_frame(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    """Read one frame → (msg_type, flags, payload).

    Raises EOFError on clean end-of-stream, ValueError on bad magic or
    an oversize payload (protocol desync — caller should close).
    """
    header = await reader.readexactly(HEADER_SIZE)
    magic, msg_type, flags, length = struct.unpack(HEADER_FMT, header)
    if magic != MAGIC:
        raise ValueError(f"bad OWRX-Link magic {magic!r}")
    if length > MAX_PAYLOAD:
        raise ValueError(f"OWRX-Link payload too large: {length} > {MAX_PAYLOAD}")
    payload = await reader.readexactly(length) if length else b""
    return msg_type, flags, payload


def encode_dropped(
    *, first_index: int, count: int, epoch: int, slice_id: int, cause: int = CAUSE_QUEUE_FULL
) -> bytes:
    return encode_frame(
        MSG_DROPPED,
        struct.pack(DROPPED_FMT, first_index, count, epoch, slice_id, cause),
    )
