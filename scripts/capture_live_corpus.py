#!/usr/bin/env python3
"""Live teacher-corpus expansion from boomerthedog captures (slice-119).

Two phases (run inside Docker; recording touches the public server
once per segment — be polite, never parallel):

    record  Connect via KiwiSdrSource (fork dialect, slice-113),
            save raw IQ .npz for one segment (ft8 | cw).
    label   Offline: decode clean (FT8 CRC-verified messages are the
            teacher; CW uses best-peak self-decode as pseudo-teacher),
            re-decode with injected AWGN at swept SNR, emit paired
            (degraded text -> clean text) JSONL records in the
            ai_teacher schema with synthetic=false, live=true.
    append  Dedupe-merge label outputs into datasets/teacher-corpus.jsonl.

    docker run --rm -v "$PWD/scripts:/bench:ro" -v /tmp/opencode/livecap:/cap \
        -v "$PWD/datasets:/data" websdr-server-test \
        python3 /bench/capture_live_corpus.py record --segment ft8 --seconds 180
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

SEGMENTS = {
    # 40 m: active overnight (20 m was quiet at 02:10 UTC in slice-119
    # probing — 6.6 dB peak prominence, zero FT8 decodes). FT8 dial is
    # 7074000; capture centered 4 kHz above it.
    "ft8": {"center_freq": 7_078_000, "dial_hz": 7_074_000},
    "cw": {"center_freq": 7_020_000, "dial_hz": 7_020_000},
    "rtty": {"center_freq": 7_080_000, "dial_hz": 7_080_000},
}
RATE = 12_000
SEED = 20261226


async def record_segment(host: str, port: int, seg: str, seconds: float, out: Path) -> None:
    from openwebrx_plus.sources.kiwi import KiwiSdrSource

    center = SEGMENTS[seg]["center_freq"]
    src = KiwiSdrSource(host=host, port=port, iq_sample_rate=RATE)
    gen = src.spawn(center_freq=center, sample_rate=RATE)
    chunks: list[np.ndarray] = []
    deadline = time.monotonic() + seconds
    try:
        async for chunk in gen:
            chunks.append(chunk)
            if time.monotonic() >= deadline:
                break
    finally:
        await gen.aclose()
    iq = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.complex64)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez(out, iq=iq, center_freq=center, rate=RATE)
    print(f"recorded {seg}: {iq.size} samples ({iq.size / RATE:.1f}s) -> {out}")


def _record(decoder: str, mode: str, freq_hz: int, snr_db: float, text: str,
            teacher: str, model: str, extra: dict) -> dict:
    return {
        "id": uuid.uuid4().hex[:12],
        "ts": datetime.now(UTC).isoformat(),
        "context": {
            "decoder": decoder, "mode": mode, "freq_hz": freq_hz,
            "snr_db": snr_db, "synthetic": False, "live": True, **extra,
        },
        "instruction": "Recover the intended transmitted text.",
        "text": text, "teacher": teacher, "model": model, "latency_ms": 0.0,
    }


def _shift(iq: np.ndarray, hz: float, rate: int = RATE) -> np.ndarray:
    t = np.arange(iq.size) / rate
    return (iq * np.exp(2j * np.pi * hz * t)).astype(np.complex64)


def _add_noise(rng: np.random.Generator, sig: np.ndarray, snr_db: float) -> np.ndarray:
    power = float(np.mean(np.abs(sig.astype(np.complex128)) ** 2)) or 1.0
    std = math.sqrt(power / (10.0 ** (snr_db / 10.0)) / 2.0)
    noise = std * (rng.standard_normal(sig.size) + 1j * rng.standard_normal(sig.size))
    return (sig + noise.astype(np.complex64)).astype(np.complex64)


# --- FT8 ---------------------------------------------------------------------

def _ft8_carriers(shifted: np.ndarray, top: int = 3) -> list[float]:
    """FT8 carrier base-tone estimates (Hz, dial-relative) from PSD clusters.

    An FT8 signal occupies base..base+43.75 Hz; over a long Welch
    average every tone appears, so the cluster's low edge estimates
    the base. Clusters are strongest-first.
    """
    seg_len = 4096
    win = np.hanning(seg_len)
    acc = np.zeros(seg_len)
    for i in range(0, shifted.size - seg_len, seg_len // 2):
        acc += np.abs(np.fft.fft(shifted[i : i + seg_len] * win)) ** 2
    freqs = np.fft.fftfreq(seg_len, 1.0 / RATE)
    band = (freqs > 150) & (freqs < 3100)
    idx = np.where(band)[0]
    floor = float(np.median(acc[idx]))
    strong = idx[acc[idx] > floor * 31]  # >15 dB over floor
    if strong.size == 0:
        return []
    # Cluster strong bins by <80 Hz gaps; rank by peak power.
    clusters: list[list[int]] = [[int(strong[0])]]
    for b in strong[1:]:
        if freqs[b] - freqs[clusters[-1][-1]] < 80:
            clusters[-1].append(int(b))
        else:
            clusters.append([int(b)])
    clusters.sort(key=lambda c: -max(acc[c]))
    bases: list[float] = []
    for cluster in clusters[:top]:
        bases.append(float(freqs[cluster[0]]))
    return bases


def _ft8_try_slot(channelized: np.ndarray, off: int) -> list[dict]:
    """One fresh-plugin slot decode attempt at ``off`` (slice-120 sync scan)."""
    from openwebrx_plus.plugins.ft8 import FT8DecoderPlugin

    plugin = FT8DecoderPlugin()
    slot = channelized[off : off + 15 * RATE]
    if slot.size < 15 * RATE:
        return []
    return [e for e in plugin.feed_iq(slot) if e.get("kind") == "message"]


def _ft8_decode_from(channelized: np.ndarray, off: int) -> list[dict]:
    """Decode from ``off`` to end with a fresh plugin; return messages."""
    from openwebrx_plus.plugins.ft8 import FT8DecoderPlugin

    plugin = FT8DecoderPlugin()
    msgs: list[dict] = []
    stream = channelized[off:]
    for i in range(0, stream.size, 4096):
        for ev in plugin.feed_iq(stream[i : i + 4096]):
            if ev.get("kind") == "message":
                msgs.append(ev)
    return msgs


def label_ft8(npz_path: Path) -> list[dict]:
    """Channelize per carrier + brute-force slot/symbol sync scan.

    Our FT8 plugin demodulates ONE channelized signal whose base tone
    sits at 1500 Hz with slot-aligned symbols (slice-120). For each
    PSD carrier cluster we try base estimates around the cluster low
    edge and scan slot offsets every 960 samples (half symbol; the
    plugin tolerates ~±480 samples timing error — validated
    synthetically against synthesize_audio-embedded traffic).
    CRC-verified clean decodes become teachers; AWGN-degraded
    re-decodes at the same sync point become student inputs.
    """
    data = np.load(npz_path)
    iq = data["iq"].astype(np.complex64)
    seg = SEGMENTS["ft8"]
    shift_hz = seg["center_freq"] - seg["dial_hz"]  # dial tones to 0..3k
    shifted = _shift(iq, shift_hz)
    carriers = _ft8_carriers(shifted)
    print(f"ft8 carrier bases (Hz): {[round(c) for c in carriers]}")
    if not carriers:
        print("ft8: no carriers over threshold — nothing to pair")
        return []

    found: tuple[np.ndarray, int, float, int] | None = None  # chan, off, base, tries
    tries_total = 0
    for base_est in carriers:
        for delta in (-12.5, -6.25, 0.0, 6.25, 12.5):
            base = base_est + delta
            channelized = _shift(shifted, 1500.0 - base)
            hit_off: int | None = None
            for off in range(0, 15 * RATE, 960):
                tries_total += 1
                if _ft8_try_slot(channelized, off):
                    hit_off = off
                    break
            print(f"  base {base:.2f} Hz: {'hit at ' + str(hit_off) if hit_off is not None else 'no sync'}")
            if hit_off is not None:
                found = (channelized, hit_off, base, tries_total)
                break
        if found is not None:
            break
    if found is None:
        print(f"ft8: no sync lock ({tries_total} trials) — nothing to pair")
        return []
    channelized, best_off, best_base, _ = found
    clean = _ft8_decode_from(channelized, best_off)
    print(f"ft8 locked: base {best_base:.2f} Hz off {best_off} -> {len(clean)} clean CRC messages")
    if not clean:
        return []

    rng = np.random.default_rng(SEED)
    records: list[dict] = []
    clean_by_slot: dict[int, str] = {}
    for m in clean:
        clean_by_slot[int(m.get("slot_utc") or 0)] = str(m.get("text") or "").strip()
    for snr in (-12.0, -6.0, 0.0, 6.0):
        degraded = _add_noise(rng, channelized, snr)
        for msg in _ft8_decode_from(degraded, best_off):
            text = str(msg.get("text") or "").strip()
            slot = int(msg.get("slot_utc") or 0)
            teacher = clean_by_slot.get(slot, "")
            if text and teacher and text != teacher:
                records.append(_record(
                    "ft8", "FT8", seg["dial_hz"], snr, text, teacher,
                    "live-capture-ft8-crc",
                    {"band": "40m", "carrier_hz": int(best_base + seg["dial_hz"])},
                ))
    print(f"ft8 paired records: {len(records)}")
    return records


# --- CW ----------------------------------------------------------------------

def _cw_peaks(iq: np.ndarray, top: int = 2) -> list[float]:
    """Strongest CW carriers via Welch PSD (offsets in Hz from center)."""
    seg_len = 4096
    win = np.hanning(seg_len)
    acc = np.zeros(seg_len)
    count = 0
    for i in range(0, iq.size - seg_len, seg_len // 2):
        acc += np.abs(np.fft.fft(iq[i : i + seg_len] * win)) ** 2
        count += 1
    if count == 0:
        return []
    psd = acc / count
    freqs = np.fft.fftfreq(seg_len, 1.0 / RATE)
    band = np.abs(freqs) < 5500
    floor = float(np.median(psd[band]))
    peaks: list[float] = []
    order = np.argsort(psd[band])[::-1]
    band_idx = np.where(band)[0]
    for idx in order:
        if psd[band_idx[idx]] < floor * 6:  # <8 dB over floor: stop
            break
        f = float(freqs[band_idx[idx]])
        if abs(f) < 100:  # DC bin, not a station
            continue
        if all(abs(f - p) > 100 for p in peaks):
            peaks.append(f)
        if len(peaks) >= top:
            break
    return peaks


def _cw_decode(audio: np.ndarray) -> str:
    from openwebrx_plus.plugins.cw import CwDecoderPlugin

    plugin = CwDecoderPlugin()
    iq = audio.astype(np.complex64)
    for i in range(0, iq.size, 1024):
        plugin.feed_iq(iq[i : i + 1024])
    plugin.stop()
    return plugin._rx.text.strip()


def label_cw(npz_path: Path) -> list[dict]:
    data = np.load(npz_path)
    iq = data["iq"].astype(np.complex64)
    seg = SEGMENTS["cw"]
    peaks = _cw_peaks(iq)
    print(f"cw peaks (Hz): {[round(p) for p in peaks]}")
    rng = np.random.default_rng(SEED + 1)
    records: list[dict] = []
    for peak in peaks:
        # Shift station to the decoder's 600 Hz sidetone, take real part.
        shifted = _shift(iq, 600.0 - peak)
        audio = np.real(shifted).astype(np.float32)
        teacher = _cw_decode(audio)
        print(f"  peak {peak:+.0f} Hz clean decode: {teacher[:60]!r}")
        if len(teacher) < 8 or not any(c.isalpha() for c in teacher):
            continue
        for snr in (-6.0, 0.0, 6.0):
            degraded = _add_noise(rng, shifted, snr)
            text = _cw_decode(np.real(degraded).astype(np.float32))
            if text and text != teacher:
                records.append(_record(
                    "cw", "CW", seg["center_freq"], snr, text, teacher,
                    "live-capture-cw-pseudo", {"offset_hz": int(peak)},
                ))
    print(f"cw paired records: {len(records)}")
    return records


def label_rtty(npz_path: Path) -> list[dict]:
    """RTTY: find mark/space peak pairs (170 Hz apart), shift mark to the
    plugin's 2125 Hz audio mark, decode clean (pseudo-teacher), then
    noise-degraded re-decodes for paired records."""
    from openwebrx_plus.plugins.rtty import RttyDecoderPlugin

    data = np.load(npz_path)
    iq = data["iq"].astype(np.complex64)
    seg = SEGMENTS["rtty"]
    # PSD peaks (clustered), then look for 170 Hz mark/space pairs.
    seg_len = 4096
    win = np.hanning(seg_len)
    acc = np.zeros(seg_len)
    for i in range(0, iq.size - seg_len, seg_len // 2):
        acc += np.abs(np.fft.fft(iq[i : i + seg_len] * win)) ** 2
    freqs = np.fft.fftfreq(seg_len, 1.0 / RATE)
    band = np.abs(freqs) < 5500
    idx = np.where(band)[0]
    floor = float(np.median(acc[idx]))
    peaks: list[float] = []
    for j in idx[np.argsort(acc[idx])[::-1]]:
        if acc[j] < floor * 6:
            break
        f = float(freqs[j])
        if abs(f) < 100 or any(abs(f - p) < 40 for p in peaks):
            continue
        peaks.append(f)
        if len(peaks) >= 24:
            break
    marks = [f for f in peaks if any(abs((f + 170.0) - p) < 20 for p in peaks)]
    print(f"rtty peaks: {[round(p) for p in peaks]}")
    print(f"rtty mark candidates: {[round(p) for p in marks]}")

    def decode(audio: np.ndarray) -> str:
        plugin = RttyDecoderPlugin()
        iq_c = audio.astype(np.complex64)
        for i in range(0, iq_c.size, 1024):
            plugin.feed_iq(iq_c[i : i + 1024])
        plugin.feed_iq(np.zeros(RATE, dtype=np.complex64))
        return plugin._text.strip()

    rng = np.random.default_rng(SEED + 2)
    records: list[dict] = []
    for mark in marks[:3]:
        shifted = _shift(iq, 2125.0 - mark)
        audio = np.real(shifted).astype(np.float32)
        teacher = decode(audio)
        print(f"  mark {mark:+.0f} Hz clean decode: {teacher[:60]!r}")
        # Validity gate: real RTTY ham traffic contains CQ/DE/RST-style
        # tokens; ITA2 garbage from noise peaks does not. Pseudo-labels
        # that fail this are rejected, never appended (slice-119).
        if len(teacher) < 10 or not any(c.isalpha() for c in teacher):
            continue
        words = teacher.split()
        ham_tokens = {"CQ", "DE", "RST", "599", "TNX", "K"}
        alpha = [c for c in teacher if c.isalpha()]
        vowel_ratio = sum(c in "AEIOU" for c in alpha) / max(len(alpha), 1)
        if not any(w in ham_tokens for w in words) or vowel_ratio < 0.28:
            print(f"    rejected: ham-token/vowel check failed (vowels {vowel_ratio:.2f})")
            continue
        for snr in (-6.0, 0.0, 6.0):
            degraded = _add_noise(rng, shifted, snr)
            text = decode(np.real(degraded).astype(np.float32))
            if text and text != teacher:
                records.append(_record(
                    "rtty", "RTTY", seg["center_freq"], snr, text, teacher,
                    "live-capture-rtty-pseudo", {"offset_hz": int(mark)},
                ))
    print(f"rtty paired records: {len(records)}")
    return records


def append_records(corpus_path: Path, new_records: list[dict]) -> None:
    from openwebrx_plus.ai_teacher import dedupe_records

    existing = []
    if corpus_path.exists():
        existing = [
            json.loads(line)
            for line in corpus_path.read_text().splitlines()
            if line.strip()
        ]
    merged = dedupe_records(existing + new_records)
    corpus_path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in merged),
        encoding="utf-8",
    )
    print(f"corpus: {len(existing)} + {len(new_records)} new -> {len(merged)} deduped")


async def _main(args: argparse.Namespace) -> None:
    cap_dir = Path(args.cap_dir)
    if args.command == "record":
        await record_segment(args.host, args.port, args.segment, args.seconds,
                             cap_dir / f"{args.segment}.npz")
    elif args.command == "label":
        labels = {"ft8": label_ft8, "cw": label_cw, "rtty": label_rtty}
        records = labels[args.segment](cap_dir / f"{args.segment}.npz")
        out = cap_dir / f"{args.segment}-records.jsonl"
        out.write_text("".join(json.dumps(r) + "\n" for r in records))
        print(f"wrote {len(records)} records -> {out}")
    elif args.command == "append":
        new: list[dict] = []
        for seg in ("ft8", "cw", "rtty"):
            p = cap_dir / f"{seg}-records.jsonl"
            if p.exists():
                new += [
                    json.loads(line) for line in p.read_text().splitlines() if line.strip()
                ]
        append_records(Path(args.corpus), new)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["record", "label", "append"])
    ap.add_argument("--segment", choices=["ft8", "cw", "rtty"], default="ft8")
    ap.add_argument("--host", default="boomerthedog.com")
    ap.add_argument("--port", type=int, default=8073)
    ap.add_argument("--seconds", type=float, default=180.0)
    ap.add_argument("--cap-dir", default="/cap")
    ap.add_argument("--corpus", default="/data/teacher-corpus.jsonl")
    a = ap.parse_args()
    asyncio.run(_main(a))
