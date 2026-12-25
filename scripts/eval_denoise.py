#!/usr/bin/env python3
"""Denoiser evaluation harness (slice-78).

Measures the shipped Stage-2a spectral-subtraction denoiser
(``dsp/ai_denoise.py`` AIDenoiser) against a synthetic weak-signal
corpus: a tone/voice-like signal buried in broadband noise at several
input SNRs. Reports input SNR vs output SNR (signal-band power vs
out-of-signal residual) so "AI mode" claims stay measured, not
marketing. Run inside Docker:

    docker run --rm -v "$PWD/scripts:/bench:ro" websdr-server-test \
        python3 /bench/eval_denoise.py

This is the baseline future real-model work (DeepFilterNet/RNNoise
server-side) must beat on the same corpus before promotion.
"""

from __future__ import annotations

import numpy as np

from openwebrx_plus.dsp.ai_denoise import AIDenoiser


def _snr_db(signal: np.ndarray, estimate: np.ndarray, clean: np.ndarray) -> float:
    """SNR of estimate vs clean reference (signal = clean, rest = error)."""
    err = estimate.astype(np.float64) - clean.astype(np.float64)
    sig_power = float(np.mean(clean.astype(np.float64) ** 2))
    err_power = float(np.mean(err**2))
    if err_power <= 0:
        return 999.0
    return 10 * np.log10(sig_power / err_power)


def main() -> int:
    rng = np.random.default_rng(42)
    rate = 8000
    seconds = 4
    t = np.arange(rate * seconds, dtype=np.float32) / rate
    # Voice-like test signal: 300 Hz fundamental + harmonics, amplitude-gated.
    clean = (
        np.sin(2 * np.pi * 300 * t)
        + 0.5 * np.sin(2 * np.pi * 600 * t)
        + 0.25 * np.sin(2 * np.pi * 900 * t)
    )
    gate = (np.sin(2 * np.pi * 0.7 * t) > -0.2).astype(np.float32)
    clean = (clean * gate * 6000).astype(np.float32)

    print(f"{'in SNR':>8} {'raw SNR':>8} {'denoised SNR':>13} {'gain':>7}")
    for in_snr_db in (-10, -5, 0, 5, 10):
        sig_power = float(np.mean(clean.astype(np.float64) ** 2))
        noise_power = sig_power / (10 ** (in_snr_db / 10))
        noise = rng.normal(0, np.sqrt(noise_power), clean.shape).astype(np.float32)
        noisy = clean + noise

        denoiser = AIDenoiser()
        out = denoiser.feed(noisy.astype("<i2"))
        tail = denoiser.drain()
        estimate_full = np.concatenate([out, tail]).astype(np.float32)
        # The streaming denoiser legitimately holds back a partial tail
        # frame; compare raw vs denoised on the common prefix only.
        m = min(estimate_full.shape[0], clean.shape[0])
        estimate = estimate_full[:m]
        raw_snr = _snr_db(noisy[:m], noisy[:m], clean[:m])
        den_snr = _snr_db(noisy[:m], estimate, clean[:m])
        print(f"{in_snr_db:>7}dB {raw_snr:>7.1f}dB {den_snr:>12.1f}dB {den_snr - raw_snr:>+6.1f}dB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
