#!/usr/bin/env python3
"""Denoiser evaluation harness (slice-78; Rust DFN3 column slice-85).

Measures the shipped Stage-2a denoisers against a synthetic
weak-signal corpus: a tone/voice-like signal buried in broadband
noise at several input SNRs. Reports input SNR vs output SNR for

  * ``numpy`` — the pure-python spectral-subtraction AIDenoiser
    (``dsp/ai_denoise.py``), and
  * ``rust``  — the DeepFilterNet3-backed RustAIDenoiser
    (``dsp/ai_denoise_rust.py``, needs the cdylib built; built into
    the Docker runtime/server-test images since slice-85).

Denoised SNR is measured at the best-fit lag (0..720 samples): the
DFN path carries ~34 ms of algorithmic delay (272 samples at 8 kHz)
which is latency, not distortion, and must not be scored as error.
The reported ``corr`` is the clean/estimate correlation at that lag
(signal retention: how much of the estimate is actually the signal,
as opposed to attenuated-to-quiet).

Run inside Docker:

    docker run --rm -v "$PWD/scripts:/bench:ro" websdr-server-test \
        python3 /bench/eval_denoise.py [--impl numpy|rust|all]
"""

from __future__ import annotations

import argparse
import sys

import numpy as np

from openwebrx_plus.dsp.ai_denoise import AIDenoiser


def _snr_db(estimate: np.ndarray, clean: np.ndarray) -> float:
    """SNR of estimate vs clean reference (signal = clean, rest = error)."""
    err = estimate.astype(np.float64) - clean.astype(np.float64)
    sig_power = float(np.mean(clean.astype(np.float64) ** 2))
    err_power = float(np.mean(err**2))
    if err_power <= 0:
        return 999.0
    return float(10 * np.log10(sig_power / err_power))


def _aligned_metrics(clean: np.ndarray, estimate: np.ndarray) -> tuple[float, int, float]:
    """Best-lag (SNR dB, lag samples, correlation) over a mid segment."""
    seg_lo, seg_len = 4000, 20000
    if clean.shape[0] < seg_lo + seg_len or estimate.shape[0] < seg_lo + seg_len + 720:
        seg_lo, seg_len = 0, min(clean.shape[0], estimate.shape[0] - 1)
    ref = clean[seg_lo : seg_lo + seg_len].astype(np.float64)
    ref_power = float(np.mean(ref**2))
    best: tuple[float, int, float] = (-1e9, 0, 0.0)
    for lag in range(0, 721):
        seg = estimate[seg_lo + lag : seg_lo + lag + seg_len].astype(np.float64)
        if seg.shape[0] < seg_len:
            break
        err_power = float(np.mean((seg - ref) ** 2))
        snr = 999.0 if err_power <= 0 else float(10 * np.log10(ref_power / err_power))
        denom = float(np.sqrt(np.mean(seg**2) * np.mean(ref**2)))
        corr = float(np.mean(seg * ref) / denom) if denom > 0 else 0.0
        if snr > best[0]:
            best = (snr, lag, corr)
    return best


def _run_numpy(noisy_i16: np.ndarray) -> np.ndarray:
    denoiser = AIDenoiser()
    out = denoiser.feed(noisy_i16)
    tail = denoiser.drain()
    return np.concatenate([out, tail]).astype(np.float32)


def _run_rust(noisy_i16: np.ndarray) -> np.ndarray | None:
    from openwebrx_plus.dsp.ai_denoise_rust import RustAIDenoiser, is_available

    if not is_available():
        return None
    denoiser = RustAIDenoiser(frame_size=480)
    out = denoiser.feed(noisy_i16)
    tail = denoiser.drain()
    return np.concatenate([out, tail]).astype(np.float32)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--impl", choices=("numpy", "rust", "all"), default="all")
    args = parser.parse_args()

    impls: list[str] = []
    if args.impl in ("numpy", "all"):
        impls.append("numpy")
    rust_wanted = args.impl in ("rust", "all")
    if rust_wanted:
        from openwebrx_plus.dsp.ai_denoise_rust import is_available

        if is_available():
            impls.append("rust")
        elif args.impl == "rust":
            print(
                "rust denoiser requested but the libowrx_ai cdylib is not "
                "available (build packages/ai-rust or use the Docker image)",
                file=sys.stderr,
            )
            return 2
        else:
            print("(rust cdylib not available — numpy column only)", file=sys.stderr)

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

    header = f"{'in SNR':>8} {'raw SNR':>8}"
    for impl in impls:
        header += f" | {impl} SNR {'gain':>7}"
        if impl == "rust":
            header += f" {'lag':>5} {'corr':>6}"
    print(header)
    for in_snr_db in (-10, -5, 0, 5, 10):
        sig_power = float(np.mean(clean.astype(np.float64) ** 2))
        noise_power = sig_power / (10 ** (in_snr_db / 10))
        noise = rng.normal(0, np.sqrt(noise_power), clean.shape).astype(np.float32)
        noisy = clean + noise
        noisy_i16 = noisy.astype("<i2")

        m = clean.shape[0]
        raw_snr = _snr_db(noisy[:m], clean[:m])
        row = f"{in_snr_db:>7}dB {raw_snr:>7.1f}dB"
        for impl in impls:
            estimate = _run_numpy(noisy_i16) if impl == "numpy" else _run_rust(noisy_i16)
            assert estimate is not None  # availability checked above
            den_snr, lag, corr = _aligned_metrics(clean, estimate)
            row += f" | {den_snr:>7.1f}dB {den_snr - raw_snr:>+6.1f}dB"
            if impl == "rust":
                row += f" {lag:>5} {corr:>6.2f}"
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
