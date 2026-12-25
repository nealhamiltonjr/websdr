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
CODEC_SAMPLES_RICE = 1
CODEC_TRANSFORM = 2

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


def _rice_encode_ints(values: np.ndarray) -> bytes:
    """Rice-code signed ints (OpenShannon chunking: 256 values/chunk).

    Mapping u = 2v (v>=0) / -2v-1 (v<0); per chunk a 5-bit parameter k
    (encoder-chosen to minimise bits), unary prefix capped at 24 ones
    then a 32-bit escape. Bits are written MSB-first.
    """
    vals = np.asarray(values).reshape(-1)
    out = bytearray()
    bitbuf = 0
    bitlen = 0

    def put_bits(value: int, count: int) -> None:
        nonlocal bitbuf, bitlen
        bitbuf = (bitbuf << count) | (value & ((1 << count) - 1))
        bitlen += count
        while bitlen >= 8:
            bitlen -= 8
            out.append((bitbuf >> bitlen) & 0xFF)
        bitbuf &= (1 << bitlen) - 1 if bitlen else 0

    for start in range(0, vals.size, 256):
        chunk = vals[start : start + 256].astype(np.int64)
        unsigned = np.where(chunk >= 0, chunk * 2, -chunk * 2 - 1)
        best_k = 0
        best_bits: int | None = None
        for k in range(0, 17):
            quot_all = unsigned >> k
            bits = (
                int(np.minimum(quot_all, 24).sum())
                + int((quot_all >= 24).sum()) * 32
                + int(quot_all.size) * (1 + k)
            )
            if best_bits is None or bits < best_bits:
                best_k, best_bits = k, bits
        put_bits(best_k, 5)
        for u in unsigned.tolist():
            quot = int(u) >> best_k
            if quot < 24:
                put_bits((1 << quot) - 1, quot)  # quot one-bits
                put_bits(0, 1)  # unary stop bit
                if best_k:
                    put_bits(int(u) & ((1 << best_k) - 1), best_k)
            else:
                put_bits((1 << 24) - 1, 24)
                put_bits(int(u), 32)
    if bitlen:
        out.append((bitbuf << (8 - bitlen)) & 0xFF)
    return bytes(out)


def _rice_decode_ints(data: bytes, count: int) -> np.ndarray:
    """Inverse of _rice_encode_ints; bounds-checked."""
    total_bits = len(data) * 8
    pos = 0

    def get_bits(nbits: int) -> int:
        nonlocal pos
        if pos + nbits > total_bits:
            raise ValueError("Rice payload truncated")
        v = 0
        for _ in range(nbits):
            byte = data[pos >> 3]
            bit = (byte >> (7 - (pos & 7))) & 1
            v = (v << 1) | bit
            pos += 1
        return v

    out = np.empty(count, dtype=np.int64)
    done = 0
    while done < count:
        k = get_bits(5)
        chunk_n = min(256, count - done)
        for i in range(chunk_n):
            q = 0
            while True:
                bit = get_bits(1)
                if bit == 0:
                    break
                q += 1
                if q >= 24:
                    # escape marker reached: discard unary count, read u32
                    u = get_bits(32)
                    break
            else:
                u = 0  # pragma: no cover - unreachable (loop breaks)
            if q < 24:
                low = get_bits(k) if k else 0
                u = (q << k) | low
            mag = (u + 1) // 2 if (u & 1) else u // 2
            out[done + i] = -mag if (u & 1) else mag
        done += chunk_n
    return out


def encode_iq_block(
    *,
    index: int,
    time_ns: int,
    epoch: int,
    slice_id: int,
    samples: np.ndarray,
    flags: int = 0,
    lost_before: int = 0,
    codec: int = CODEC_RAW_INT16,
    step: float | None = None,
) -> bytes:
    """Encode a chunk of complex64 samples as an Iq frame.

    Codec 0: raw int16 (step 1/32768). Codec 1: samples Rice-coded at
    ``step``. Codec 2: block transform (single DFT piece = whole block,
    log2 in header) + Rice at ``step``.
    """
    arr = np.ascontiguousarray(samples, dtype=np.complex64).reshape(-1)
    n = int(arr.size)
    if step is None:
        step = 1.0 / 32768.0
    power = float(np.mean(np.abs(arr.astype(np.complex128)) ** 2)) if n else 0.0
    noise_floor_db = 10.0 * float(np.log10(power)) if power > 0 else -999.0
    clipped = int(np.count_nonzero(np.abs(arr) >= 0.999))
    transform_log2 = 0
    if codec == CODEC_RAW_INT16:
        interleaved = np.empty(n * 2, dtype=np.int16)
        interleaved[0::2] = np.clip(np.rint(arr.real / step), -32768, 32767).astype(np.int16)
        interleaved[1::2] = np.clip(np.rint(arr.imag / step), -32768, 32767).astype(np.int16)
        payload_body = interleaved.tobytes()
    elif codec == CODEC_SAMPLES_RICE:
        ints = np.empty(n * 2, dtype=np.int64)
        ints[0::2] = np.rint(arr.real / step)
        ints[1::2] = np.rint(arr.imag / step)
        payload_body = _rice_encode_ints(ints)
    elif codec == CODEC_TRANSFORM:
        if n < 256 or (n & (n - 1)) != 0:
            raise ValueError(f"transform codec needs power-of-two block >= 256 samples, got {n}")
        transform_log2 = int(round(float(np.log2(n))))
        spec = np.fft.fft(arr) / np.sqrt(n)
        ints = np.empty(n * 2, dtype=np.int64)
        ints[0::2] = np.rint(spec.real / step)
        ints[1::2] = np.rint(spec.imag / step)
        payload_body = _rice_encode_ints(ints)
    else:
        raise ValueError(f"unsupported OWRX-Link codec {codec}")
    header = struct.pack(
        IQ_HEADER_FMT,
        index,
        time_ns,
        epoch,
        slice_id,
        codec,
        flags,
        n,
        step,
        noise_floor_db,
        clipped,
        lost_before,
        transform_log2,
    )
    return encode_frame(MSG_IQ, header + payload_body)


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
    if codec == CODEC_RAW_INT16:
        raw = np.frombuffer(body, dtype="<i2").astype(np.float32) * float(step)
        expected = n_samples * 2
        if raw.size < expected:
            raise ValueError(f"Iq payload truncated: {raw.size} values for {n_samples} samples")
        raw = raw[:expected]
        samples = (raw[0::2] + 1j * raw[1::2]).astype(np.complex64)
    elif codec == CODEC_SAMPLES_RICE:
        ints = _rice_decode_ints(body, n_samples * 2).astype(np.float32) * float(step)
        samples = (ints[0::2] + 1j * ints[1::2]).astype(np.complex64)
    elif codec == CODEC_TRANSFORM:
        if n_samples < 256 or (n_samples & (n_samples - 1)) != 0:
            raise ValueError(f"transform block with non-power-of-two samples: {n_samples}")
        ints = _rice_decode_ints(body, n_samples * 2).astype(np.float64) * float(step)
        spec = ints[0::2] + 1j * ints[1::2]
        samples = (np.fft.ifft(spec) * np.sqrt(n_samples)).astype(np.complex64)
    else:
        raise ValueError(f"unsupported OWRX-Link codec {codec}")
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
