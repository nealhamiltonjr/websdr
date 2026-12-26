#!/usr/bin/env python3
"""Generate a labeled teacher corpus synthetically (slice-115).

Unblocks student-model training (previously blocked on an empty
teacher dataset, slice-90/94): synthesizes CW and RTTY signals with
known ground-truth text at swept SNR/WPM, decodes them with this
app's own decoder plugins, and writes JSONL records in the AI-teacher
schema ({context, instruction, text=decoder output, teacher=ground
truth, model="synthetic-ground-truth"}). Low-SNR records pair corrupt
decodes with the intended text — exactly the correction signal a
local student decoder-assist needs. Noise-only segments pair garbage
decodes with teacher="(no signal)".

Deterministic (fixed seed). Run inside Docker:

    docker run --rm -v "$PWD/scripts:/bench:ro" -v "$PWD/datasets:/data" \
        websdr-server-test python3 /bench/generate_teacher_dataset.py

Live-capture corpora (boomerthedog CW/FT8 via KiwiSource) follow the
same schema; see datasets/README.md.
"""

from __future__ import annotations

import argparse
import json
import math
import uuid
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from openwebrx_plus.ai_teacher import dataset_stats, dedupe_records
from openwebrx_plus.plugins.cw import CwDecoderPlugin
from openwebrx_plus.plugins.cw_protocol import MORSE_TABLE, wpm_to_dit_ms
from openwebrx_plus.plugins.rtty import RttyDecoderPlugin
from openwebrx_plus.plugins.rtty_demod import (
    DEFAULT_BAUD,
    DEFAULT_MARK_HZ,
    DEFAULT_SPACE_HZ,
)
from openwebrx_plus.plugins.rtty_demod import DEFAULT_SAMPLE_RATE as RTTY_RATE
from openwebrx_plus.plugins.rtty_protocol import _LETTERS

SEED = 20261226
CW_TEXTS = [
    "CQ DE DL1ABC DL1ABC K",
    "DL1ABC DE G4SJH RST 599",
    "CQ CQ DE F8XYZ K",
    "G4SJH DE DL1ABC 5NN TNX",
    "CQ DE JA1XYZ JA1XYZ K",
    "DL1ABC DE SM6XYZ GM ES 73",
    "HELLO WORLD THIS IS A TEST",
    "CQ DE W1AW W1AW K",
]
RTTY_TEXTS = [
    "CQ DE DL1ABC DL1ABC K",
    "THE QUICK BROWN FOX JUMPS",
    "RTTY TESTING ONE TWO THREE",
    "HELO WORLD THIS IS RTTY",
    "CQ CQ DE G4SJH G4SJH K",
    "PACKET RADIO OVER HF IS FUN",
]
SNRS_DB = [-12.0, -6.0, 0.0, 6.0, 12.0, 20.0]
LETTER_TO_CODE = {ch: i for i, ch in enumerate(_LETTERS) if ch.isalpha() or ch == " "}


def _add_noise(rng: np.random.Generator, sig: np.ndarray, snr_db: float) -> np.ndarray:
    power = float(np.mean(sig.astype(np.float64) ** 2)) or 1.0
    noise_var = power / (10.0 ** (snr_db / 10.0))
    noise = rng.standard_normal(sig.size) * math.sqrt(noise_var)
    return (sig + noise).astype(np.float32)


def _record(
    decoder: str,
    mode: str,
    freq_hz: int,
    snr_db: float,
    text: str,
    teacher: str,
    extra: dict,
) -> dict:
    return {
        "id": uuid.uuid4().hex[:12],
        "ts": datetime.now(UTC).isoformat(),
        "context": {
            "decoder": decoder,
            "mode": mode,
            "freq_hz": freq_hz,
            "snr_db": snr_db,
            "synthetic": True,
            **extra,
        },
        "instruction": "Recover the intended transmitted text.",
        "text": text,
        "teacher": teacher,
        "model": "synthetic-ground-truth",
        "latency_ms": 0.0,
    }


def gen_cw(rng: np.random.Generator) -> list[dict]:
    rate = 8000
    sidetone = 600.0
    records: list[dict] = []
    for wpm in (15, 20, 25):
        dit_s = wpm_to_dit_ms(float(wpm)) / 1000.0
        for text in CW_TEXTS:
            # Keyed-tone envelope at the dit scale.
            env: list[np.ndarray] = []
            for ch in text:
                if ch == " ":
                    env.append(np.zeros(int(4 * dit_s * rate)))  # word gap tail
                    continue
                pattern = MORSE_TABLE.get(ch)
                if pattern is None:
                    continue
                for sym in pattern:
                    dur = dit_s if sym == "." else 3 * dit_s
                    env.append(np.ones(int(dur * rate)))
                    env.append(np.zeros(int(dit_s * rate)))
                env.append(np.zeros(int(2 * dit_s * rate)))  # inter-char
            sig_env = np.concatenate(env) if env else np.zeros(rate)
            t = np.arange(sig_env.size + rate // 2) / rate  # + trailing silence
            carrier = np.sin(2 * np.pi * sidetone * t)
            pad = np.zeros(t.size - sig_env.size, dtype=np.float32)
            signal = (np.concatenate([sig_env, pad]) * carrier * 0.5).astype(np.float32)
            for snr in SNRS_DB:
                noisy = _add_noise(rng, signal, snr)
                plugin = CwDecoderPlugin()
                iq = noisy.astype(np.complex64)  # real channel carries audio
                for i in range(0, iq.size, 1024):
                    plugin.feed_iq(iq[i : i + 1024])
                plugin.stop()  # flushes the pending char
                decoded = plugin._rx.text.strip()  # accumulated decode
                if not decoded:
                    continue
                records.append(
                    _record("cw", "CW", 7_020_000, snr, decoded, text, {"wpm": wpm})
                )
    # Noise-only negatives: garbage decodes paired with "(no signal)".
    for snr in (0.0, 20.0):
        for _ in range(4):
            noisy = rng.standard_normal(rate * 3).astype(np.float32) * 0.3
            plugin = CwDecoderPlugin()
            iq = noisy.astype(np.complex64)
            for i in range(0, iq.size, 1024):
                plugin.feed_iq(iq[i : i + 1024])
            plugin.stop()
            decoded = plugin._rx.text.strip()
            if decoded:
                records.append(
                    _record("cw", "CW", 7_020_000, snr, decoded, "(no signal)", {"wpm": 20})
                )
    return records


def _rtty_audio(codes: list[int], rate: int, rng: np.random.Generator, snr_db: float) -> np.ndarray:
    spb = int(round(rate / DEFAULT_BAUD))
    samples: list[float] = []
    for code in codes:
        bits = [0] + [(code >> b) & 1 for b in range(5)] + [1]
        for bit in bits:
            freq = DEFAULT_MARK_HZ if bit == 1 else DEFAULT_SPACE_HZ
            t = np.arange(spb) / rate
            samples.extend((0.5 * np.sin(2 * np.pi * freq * t)).tolist())
    idle = int(round(spb * 3))
    t_idle = np.arange(idle) / rate
    idle_tone = 0.5 * np.sin(2 * np.pi * DEFAULT_MARK_HZ * t_idle)
    audio = np.concatenate([idle_tone, np.array(samples, dtype=np.float32), idle_tone])
    return _add_noise(rng, audio, snr_db)


def gen_rtty(rng: np.random.Generator) -> list[dict]:
    records: list[dict] = []
    for text in RTTY_TEXTS:
        codes = [LETTER_TO_CODE[ch] for ch in text if ch in LETTER_TO_CODE]
        for snr in SNRS_DB:
            audio = _rtty_audio(codes, RTTY_RATE, rng, snr)
            plugin = RttyDecoderPlugin()
            iq = audio.astype(np.complex64)
            for i in range(0, iq.size, 1024):
                plugin.feed_iq(iq[i : i + 1024])
            tail = np.zeros(RTTY_RATE, dtype=np.float32)
            plugin.feed_iq(tail.astype(np.complex64))
            decoded = plugin._text.strip()  # accumulated decode
            if not decoded:
                continue
            records.append(
                _record("rtty", "RTTY", 7_080_000, snr, decoded, text, {"baud": DEFAULT_BAUD})
            )
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="datasets/teacher-corpus.jsonl")
    args = parser.parse_args()
    rng = np.random.default_rng(SEED)
    records = gen_cw(rng) + gen_rtty(rng)
    clean = dedupe_records(records)
    stats = dataset_stats(clean)
    correct = sum(1 for r in clean if r["text"].strip() == r["teacher"].strip())
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for rec in clean:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"generated {len(records)} raw -> {len(clean)} deduped records")
    print(f"  by_decoder={stats['by_decoder']} by_mode={stats['by_mode']}")
    print(f"  exact-match decodes: {correct}/{len(clean)}")
    print(f"wrote -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
