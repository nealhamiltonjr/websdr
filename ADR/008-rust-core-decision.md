# ADR-008: Rust core rewrite — deferred; stay on Python orchestration + pycsdr

**Status:** Accepted (2026-12-25, slice-87) — revisit when a trigger below fires

## Context

A recurring question from the original plan: should the server core
(session management, source hubs, DSP chains, streaming) be rewritten
in Rust for performance? The current stack is Python orchestration
with C++ hot paths (libcsdr/pycsdr via ctypes-style bindings) and an
optional Rust cdylib for the AI denoiser (slice-85). This ADR records
the decision with measurements taken on the current code rather than
assumptions.

## Evidence (2026-12-25, 4-core sandbox host, Docker server-test image)

`scripts/benchmark_receivers.py` (realtime-paced sources — measures
per-receiver cost at wall-clock rates, not throughput):

| Configuration | Receivers | Total CPU | Marginal / receiver |
| --- | --- | --- | --- |
| File source, 250 kSPS (baked HF fixture) | 8 | 0.15 core | **≈0.018 core** |
| Simulated source, 2.4 MSPS (incl. Python IQ generator) | 4 | 1.17 cores | 0.038 core (2→4 step; includes generator cost, not hardware-representative) |

Extrapolating the clean file-source number linearly with sample rate:
a 2.4 MSPS receiver ≈ 0.17 core marginal. A NUC-class host (4–8
modern cores) therefore carries many simultaneous receivers; even a
Raspberry Pi 4/5 (slower per-core, ~2–3×) is comfortable for
HF-rate receivers and a single wideband RTL-SDR. Peak RSS at 8
file receivers was ~206 MB including the default session.

Why Python isn't the bottleneck: the per-sample work (FFT, demod,
filtering) runs in C++ (pycsdr/libcsdr); Python moves packet-sized
chunks (FFT frames, audio frames) on a ~10–60 ms cadence. Interpreter
overhead is amortised over thousands of samples. The one piece of
genuinely hot *new* code — DeepFilterNet3 inference — already runs
in Rust behind a narrow C ABI (slice-85).

## Decision

**Do not rewrite the core in Rust.** Keep Python orchestration +
pycsdr hot paths; add Rust only at measured-hot boundaries (as with
the AI denoiser). The rewrite would put 12 source backends, 18
decoders, the plugin SDK, auth, federation, and the wire formats at
risk for no measured performance gain at target scales.

## Revisit triggers

Re-open this ADR when any of these is measured on target hardware:

1. Marginal cost per receiver exceeds ~0.5 core at realistic rates
   (e.g. wideband ≥10 MSPS sources, or many simultaneous wide sums).
2. Streaming latency/jitter budgets (Opus jitter profiles, slice-74)
   cannot be met due to scheduler behaviour in the Python loop.
3. A single-receiver DSP chain saturates one core at its native
   sample rate (pycsdr block limits, not orchestration).
4. The plugin/decoder ecosystem needs hard isolation that the
   in-process supervisor (slice-76) cannot provide.

## Consequences

- Performance work focuses on chunk sizes, hub fan-out copies, and
  per-block C++ efficiency — profiled with the benchmark harness on
  the deployment host (NUC now, Pi at appliance time).
- The Rust toolchain stays in the Docker builder only for the AI
  cdylib; runtime images carry no Rust runtime deps (pure-Rust tract
  links libc/libm/libgcc_s only).
- Future "Rust core" proposals must bring benchmark evidence against
  `scripts/benchmark_receivers.py` on the target machine, per the
  triggers above.
