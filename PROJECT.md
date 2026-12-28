# Project — WebSDR (OpenWebRX+ Modernized)

Created 2026-12-25 in the projects sandbox: `/mnt/sandbox1/websdr-main/`

## Provenance

- Source archive: `incoming/websdr-main.take2.zip`
- SHA-256: `87649cc8ac6e5df67ff0f10cf3044ea62b8612935bf05bba059b21211a6299f8`
- Contents: 348 entries (300 files, ~3.1 MB uncompressed) under `websdr-main/`
- Safety audit before extraction: no path-traversal entries, no symlinks.
- The archive copy in `incoming/` is byte-identical to the uploaded original.

## What this is

A pre-alpha, browser-native amateur-radio SDR platform (modernized OpenWebRX+):

- `apps/web` — TypeScript / SolidJS / Vite frontend (port 5173 in dev)
- `apps/server` — Python backend orchestration (WebSocket protocol, port 8073)
- `packages/` — Zig DSP wrappers, vendored C DSP (csdr/pycsdr), Rust AI (DeepFilterNet), RNNoise WASM, shared schemas
- `ADR/` — architecture decision records; `docs/` — handoff/status

Inspirations (ideas/UX only — no code or assets copied): **OnAir SDR**
(on-air.dev — 410-mode catalog, spectrum labels/identification, per-mode
test signals, measurement tools) for breadth and presentation, and
**DigiPi** (KM6LYW — integrated browser ham-digital suite: FT8/JS8Call,
FLDigi family, APRS/packet) for digital-mode completeness. See
`README.md`, `ARCHITECTURE.md`, and `AGENTS.md` in this directory.
Note the AGENTS.md rules (e.g. never `uv sync` in `apps/server` — it evicts
the manually restored pycsdr venv; test via `scripts/run-server-tests.sh`).

## Ground rules

- **Never run or install anything on the actual host.** Build/run inside
  Docker (this repo ships a multi-stage `Dockerfile` and
  `docker-compose.yml` exposing `8073:8073`, file source by default;
  RTL-SDR USB passthrough is commented in the compose file).
- If a clean environment is needed, use a fresh Linux container on Proxmox
  instead of the host.
- This directory lives in the projects sandbox (`/mnt/sandbox1`), alongside
  the other sandbox projects. As of 2026-12-25, `docker compose build` and
  `docker compose up` have been run **inside Docker only** (see Status
  below; at the user's request the stack is currently left running at
  `http://192.168.1.13:8073`). No VM was needed — this sandbox already
  provides Docker — and nothing has been installed or executed on the host
  (no host venvs, packages, or dev servers, and no `uv sync`/`uv run` in
  `apps/server`).

## Status

- [x] ZIP received in `incoming/`, audited, extracted to project root
- [x] Git repo initialized (no commits yet — initial import untracked)
- [x] Docker build smoke test (`docker compose build`) — **PASS** 2026-12-25
  (`websdr-main-openwebrx-plus:latest`, 542 MB after the runtime-deps fix
  below; nothing executed on the host). Minimal `Dockerfile`-only fixes:
  invalid optional Rust `COPY` → BuildKit bind-mount + `cp … || true`;
  runtime pinned to `python:3.12-slim-bookworm` and builder switched to the
  same image (bookworm has no `python3.12` apt packages; floating
  `python:3.12-slim` is now trixie); runtime FFTW package
  `libfftw3-3` → `libfftw3-double3`/`libfftw3-single3`; workspace
  `package.json` files copied before `pnpm install` (else `vite: not found`);
  libcsdr CMake `sed` patch split into two single-line inserts (Dockerfile
  line continuations collapsed it to one line); `setuptools`/`wheel`
  installed into the pycsdr venv for `--no-build-isolation`; declared
  runtime deps installed explicitly (excluding prebuilt pycsdr) after the
  `--no-deps -e .` server install; frontend copied to `/app/server/static/`
  (where `rest.py` looks for it) and built with `vite build --base=/app/`
  (where the server mounts it, so asset URLs resolve).
  Key log lines: `✓ built in 5.30s` (frontend), `Linking CXX shared library
  libcsdr.so`, `Successfully installed pycsdr-0.19.0.dev0`,
  `Image websdr-main-openwebrx-plus Built`, exit 0.
- [x] Runtime smoke test (`docker compose up -d`, file source, port 8073)
  — **PASS** 2026-12-25, then `docker compose down`. No new VM needed:
  this sandbox already has Docker 29.7.2 / Compose 5.7.0. Evidence:
  `Application startup complete`, `Uvicorn running on http://0.0.0.0:8073`;
  `GET /api/health` → 200 `{"status":"ok"}`, `GET /api/version` → 200,
  `GET /` → 200 UI (`<title>OpenWebRX+</title>`) with JS/CSS/worker assets
  under `/app/assets/` all 200; in-container import check
  `import pycsdr, fastapi, numpy, websockets` OK. Honest caveats: startup
  warns `default IQ fixture missing — falling back to simulated source`
  (generate fixtures inside the container for a real file source),
  `/favicon.svg` 404s (cosmetic), and browser JS execution was not tested
  (HTTP-level checks only). Restart any time with `docker compose up -d`
  (image and named volumes are kept).
- [x] Host port settled and stack fired up at user request 2026-12-25:
  checked listening ports first (in use: 22, 1025, 3000, 3100, 8025, 8080,
  9000, plus loopback-only 39867 — 8073 free, no clash and nothing else
  disturbed), then `docker compose up -d`. Verified specifically on the
  LAN address: `GET http://192.168.1.13:8073/api/health` → 200,
  `/api/version` → 200, `/` → 200 UI at `/app/`. Container left running
  (`restart: unless-stopped`); stop with `docker compose down`.
- [x] Black-screen fix 2026-12-25: user saw only a black page at
  `http://192.168.1.13:8073/`. Cause: the frontend is served under `/app/`
  but the Solid router had no `base`, so route `/` never matched location
  `/app/` and rendered nothing. Fix: `Router base` from
  `import.meta.env.BASE_URL` in `apps/web/src/main.tsx` (per Solid Router
  docs), popout URL in `GroupActions.tsx` and the RNNoise probe path made
  `BASE_URL`-relative, favicon link in `index.html` → `%BASE_URL%favicon.svg`
  (still 404s — no `favicon.svg` is shipped in `apps/web/public/`).
  Rebuilt + recreated the container; `/api/health`, `/`, JS/CSS under
  `/app/assets/` all 200 and the bundle contains the `/app` base. Browser
  re-test pending a hard reload by the user (the OpenChamber browser panel
  is display-only here, `drivable: false`, so console errors cannot be
  read by the agent). Next suspect if it still fails via the LAN IP:
  `http://192.168.1.13:8073` is not a secure context, so `SharedWorker`
  may be blocked there while `http://localhost:8073` (same machine) is
  treated as trustworthy — compare the two and paste DevTools console
  errors if both fail.
- [x] Phase 0 baseline + first build slice 2026-12-25 (plan:
  `/root/.opencode/plan/websdr-application-plan.md`): baseline imported
  and committed (`85755d7`, 301 files; `incoming/` gitignored). Added
  Docker test stages (`docker build --target server-test` / `web-test` —
  full gates now run container-only, host untouched). Measured:
  server **768 passed, 5 skipped** (85% cov), web **278 passed** + tsc,
  ruff/mypy/eslint clean. Fixes landed with tests: flight-recorder client
  beacon (`POST /api/debug/client-events`, browser + SharedWorker;
  `GET /api/debug/logs?logger=client`), **prod bug: `configure_logging`
  was never called so the debug buffer captured 0 entries — now wired in
  `__main__`** (live `total_captured` > 0), metadata-on-change in the WS
  pump (live 4 s check: 30 FFT + 1212 audio frames, only 4 metadata msgs),
  mypy `Any`-return fix, and compose `target: runtime` (new test stages
  must not become the default compose build). Stack redeployed and left
  running at `http://192.168.1.13:8073`. Next: decoder registration
  wiring, fixture generation in the runtime default, remote-receiver
  live/fake verification, benchmark harness.
- [x] Remote-receiver live verification 2026-12-25: boomerthedog.com:8073
  is a **ZynqSDR/Web-888 Kiwi-fork**, not vanilla OpenWebRX — correctly
  rejected by `openwebrx_remote` (server drops the TCP connection).
  Kiwi client rewritten to the real protocol after live bring-up
  (`GET /VER` stamp → `/kiwi/<ts>/SND` → `SET auth t=kiwi p=#` → wait
  `badp=0` → `SET mod=IQ` → `SET AR OK` on `MSG audio_rate` → keepalives;
  runtime gain now `SET agc=0 manGain=..`); fake server updated to codify
  the real flow (10/10 kiwi tests pass). Live: boomerthedog now accepts
  auth on both sockets (`badp=0`) but closes SND at `audio_init` — a
  fork-specific negotiation detail still to isolate with a real-browser
  capture (known limitation, not hidden). Directories: rx.kiwisdr.com
  is unreachable from this sandbox's egress; receiverbook's API was
  removed upstream (our endpoint returns an honest 404 detail).
- [x] Decoder registration + runtime fixture 2026-12-25 (slice-69):
  all 12 previously-unwired decoders now register (live `/api/decoders`
  lists 18; registry-completeness test pins the set), and the runtime
  image bakes the default HF fixture (stock boot = real file-source
  receiver at 250 kSPS, no simulated fallback). Simulated-user E2E
  against the live stack: spawn 8 kSPS receiver → attach SSTV + RTTY
  (201s, status sane) → detach/delete clean. Gates: server 770 passed
  / 5 skipped, ruff/mypy clean (Docker). Boomerthedog fork investigation
  parked per user direction (kiwi vanilla fix from slice-68 kept).
- [x] Streaming Protocol v2 2026-12-25 (slice-70): WRFO/WRSF headers are
  now 56 B with `u64` center/sample rates (float32 quantized tuning above
  ~16 MHz — fatal for GHz work), per-channel `seq` + `sampleIndex`, and
  int16 centi-dB bins (half the v1 body); AUDI headers are 32 B with
  seq/sampleIndex. Server counters advance per drained frame (fps-throttled
  FFT drops are visible as seq gaps); browser parses dequantize and the
  AudioPlayer reports seq gaps to the flight recorder and resyncs.
  Live-verified: FFT frames 2104 B, audio seq gaps 0 over 4 s. Gates:
  server 770 passed, web 278 passed, ruff/mypy clean (Docker). Still
  ahead in Phase 2: Opus, adaptive jitter buffer, congestion profiles,
  calibration/precision settings plumbing (theme/averaging currently
  persisted but unapplied).
- [x] Settings plumbing honesty 2026-12-25 (slice-71): persisted display
  settings now take effect — theme (dark/light/system) applied at boot
  and live via `data-theme` token overrides (light palette in
  globals.css; SettingsPanel re-tokenized slate→base so it follows),
  spectrum averaging (none/linear-4/EMA) and peak-hold/decay wired
  through a shared user-settings store into SpectrumViz (per-panel
  config still overrides). New pure modules + tests: lib/theme.ts,
  lib/averaging.ts, lib/userSettingsStore.ts. Live check: PUT theme=
  light + averaging=exponential persists and resets cleanly; bundle
  carries the theme logic. Gates: web 285 passed + tsc + eslint (Docker).
  Still dead/unplumbed by design for later slices: freq_display_unit,
  show_passband_overlay, waterfall_colormap (per-viz config exists).
- [x] Benchmark harness 2026-12-25 (slice-72): `scripts/benchmark_receivers.py`
  (run inside Docker; realtime-paced sources). On this 4-core sandbox
  host with the file fixture at 250 kSPS: ~0.02 core/receiver marginal
  (~0.08 core total for 4), RSS 76→122 MB for 1→4 receivers (incl.
  default session). Simulated 2.4 MSPS is generator-bound (~1.2 cores
  ceiling, Python synth) — not a chain-cost measure. Unpaced replay
  saturates all 4 cores with one receiver (throughput, not realtime
  cost). Pi/NUC numbers still needed on real hardware — no core rewrite
  decisions from sandbox numbers alone.
- [x] FFT configurability + calibration profiles 2026-12-25 (slice-73):
  per-receiver fft_size (256–65536 pow2) + fft_fps at create (REST +
  registry) and live via WS `setFFTParams` (chain rebuild under lock,
  seq/sample counters keep running); DSPControls Spectrum section.
  Calibration: per-source-type profiles persisted to TOML
  (`GET/PUT /api/calibration`), echoed in metadata/ReceiverInfo;
  S-meter shows dBm only for measured profiles, honest dBFS otherwise.
  Live-verified: spawn fft 4096 → setFFTParams 2048 → 4152-byte frames,
  calibration metadata reference=dBm. Gates: server 776 passed, web
  285 passed, ruff/mypy clean (Docker). Still ahead: Opus/jitter-buffer
  adaptation, hub/slice generalization, plugin supervisor/SDK, auth.
- [x] Opus audio + adaptive jitter/congestion profiles 2026-12-25
  (slice-74): session-level audio codec (PCM/Opus, WS `setAudioCodec`,
  DSPControls select) — libopus ctypes encoder, buffered into 20 ms
  packets (AudioChain chunks are arbitrary sizes; raw encode failed
  live and was fixed same-slice), one encode fanned out to all
  listeners, protocol v3 audio headers; browser decodes via WebCodecs
  with automatic PCM fallback request. Adaptive jitter lead in
  AudioPlayer by persisted connection_profile (lan 40 ms / internet
  120 ms / lowbandwidth 200 ms base, EMA-adaptive to 2×), gap detection
  via v2 seq, stats (gaps/underruns/jitter) to the flight recorder.
  Live-verified: 249 Opus packets/5 s at ~94 B avg, 0 failures.
  Gates: server 779 passed, web 288 passed, ruff/mypy clean (Docker).
  Still ahead: hub/slice generalization, plugin supervisor/SDK, auth.
- [x] Hubs/slices API + tap quota 2026-12-25 (slice-75): `GET /api/hubs`
  lists captures with subscriber/dropped counters and their VFO taps;
  per-hub tap admission quota (6, aligned under the hub subscriber
  budget of 8) enforced at spawn with a clear 400. Live-verified:
  parent at 2.4 MSPS + tap at 7.074 MHz/12 kSPS shows subscriber_count
  2 in the hubs listing. Gates: server 781 passed, ruff/mypy clean
  (Docker). Still ahead: plugin supervisor/SDK v1, QR+passkey auth,
  real AI model shipping, satellite slice, Rust-core spike.
- [x] Plugin supervisor/SDK v1 2026-12-25 (slice-76): unified
  `GET /api/plugins` catalog (decoder+source manifests with
  `api_version`, supervisor status); in-process decoder supervision
  (attach accounting, 50 ms slow-feed counting, crash counting) wired
  into ReceiverSession feed loops — subprocess plugins keep their
  existing restart-backoff supervision; decoder entry-point discovery
  (`openwebrx_plus.plugins`, mirrors sources) with graceful skip of
  broken plugins; `docs/PLUGIN_SDK.md` (manifest, lifecycle, fakes-
  first testing, registry-pin rule). Live-verified catalog on
  192.168.1.13:8073. Gates: server 785 passed, ruff/mypy clean.
  Still ahead: QR+passkey auth (needs HTTPS), real AI model shipping,
  satellite slice, Rust-core spike, appliance packaging.
- [x] Auth v1 (LAN HTTP) 2026-12-25 (slice-77): invite/token enrollment
  + roles (listener/operator/admin). Tokens hashed at rest (TOML),
  one-time expiring invites (QR-ready `enroll_url` with `?invite=`),
  cookie login, middleware enforcement (reads=listener, mutations=
  operator, token/invite admin), WS handshake check (4401). Disabled
  until first token exists (trusted-LAN bootstrap); passkeys deferred
  until HTTPS (secure-context requirement) — invite/role model carries
  over. Browser LoginGate handles token login + invite enrollment.
  Gates: server 792 passed, web 288 passed, ruff/mypy clean (Docker).
  Live: stack boots open (auth disabled, no tokens yet in the volume).
- [x] RNNoise shipped + denoise evaluation 2026-12-25 (slice-78): Docker
  frontend build fetches the prebuilt `@shiguredo/rnnoise-wasm` dist
  (pinned, Apache-2.0) into `public/pkg/`, smoke-tests it in Node at
  build time; loader + AudioWorklet adapted to its `Rnnoise.load()`
  API (i16-scale in-place processFrame, adapter scales in/out).
  Measured Stage-2a baseline (`scripts/eval_denoise.py`): spectral
  subtraction helps only at ≥+5 dB input SNR (+3.8 dB at +5, ~0/negative
  below) — honest labels kept; real DeepFilterNet remains future work
  and must beat this baseline + RNNoise on the same corpus. Gates: web
  288 passed + tsc/eslint, build smoke ok, live pkg 200 (4.8 MB).
- [x] Satellite pass prediction 2026-12-25 (slice-79): SGP4 service +
  `POST /api/satellites/passes` (TLE + observer → AOS/LOS/TCA, azimuths,
  max elevation, Doppler at a downlink frequency; optional start_utc).
  Live-verified against the classic ISS example TLE (53.9° max pass,
  ±3.1 kHz Doppler at 137.62 MHz — physically sane). Gates: server 795
  passed, ruff/mypy clean (Docker). Still ahead: satellite UI/scheduled
  recording/Doppler tuning, Rust-core spike, appliance packaging.
- [x] Dead-settings audit pass 2026-12-25 (slice-80): remaining
  persisted-but-unapplied settings wired — waterfall colormap (mount),
  passband overlay toggle (live via crosshair), freq display unit
  (TuningBar), master volume (live), and user DSP defaults now overlay
  onto new sessions (dsp_mode via REST when unspecified, AGC/squelch/
  notch/noise-blanker at registry create; NB threshold semantics fixed
  0..1 → dB). Live-verified overlay via WS metadata. Still documented
  dead: SourcesSettings defaults (source_type/rate/center) intentionally
  not auto-applied (would change spawn semantics), preferred_output_device
  / force_mono (AudioContext setSinkId work, deferred). Gates: server
  796 passed, web 291 passed, ruff/mypy/eslint clean (Docker).
- [x] Comprehensive audit + E2E loop 2026-12-25 (slice-81):
  `scripts/e2e_simulated_user.py` (14 steps: health/catalogs/spawn/
  VFO/FT8-attach/live FFT-resize/live Opus/satellite/settings/cleanup)
  passes 14/14 live, twice consecutively after redeploy. Audit fixes:
  debug ring capacities from persisted settings now actually applied
  at startup (`DebugLogRingBuffer.resize`, +test); stale TODO removed.
  Public-server E2E: hasenberg01.openwebrx.ch (vanilla OpenWebRX,
  HTTPS) streams FFT+audio through our remote backend; Kiwi-fork
  servers (boomerthedog ZynqSDR, owdjim) accept our corrected vanilla
  auth then close at audio_init — documented known limitation.
  Final gates: server 797 passed/5 skipped, web 291 passed, ruff/
  mypy/eslint/tsc clean (all Docker). Remaining roadmap: passkeys
  after HTTPS, DeepFilterNet real-model shipping, satellite UI +
  scheduled recording, Rust-core spike, Pi/NUC appliance packaging.
- [x] HTTPS + passkeys 2026-12-25 (slice-82): Settings
  tls_cert_file/tls_key_file (uvicorn TLS when both set; partial config
  warns + serves HTTP), rp_id/rp_name settings (rp_id defaults to
  request host). WebAuthn via the maintained `webauthn` library:
  register options/verify (bound to the logged-in token identity,
  exclude-existing, sign-count tracking) and usernameless authenticate
  options/verify (mints a fresh token + cookie, bound role carried
  over, revoked identities refused). LoginGate gained a passkey button.
  Live: authenticate/options returns real options (rpId from host).
  Real authenticator E2E still needs HTTPS + a device — library-seam
  fake tests pin our endpoint logic/storage/cookie flow. Gates:
  server 800 passed, web 291 passed, ruff/mypy clean (Docker).
- [x] Satellite scheduled recording 2026-12-25 (slice-83): scheduler
  service + `/api/satellites/jobs` CRUD — at AOS−pre-roll it starts IQ
  recording on the job's receiver, Doppler-tunes it through the pass,
  stops at LOS+post-roll (background loop from app startup). Audit
  catch fixed first: `IqRecorder.write()` had no call sites (recordings
  were empty files) — sessions now write raw hub IQ via a process
  recorder singleton, regression-tested live. Gates: server 803
  passed, ruff/mypy clean (Docker). Still ahead: satellite UI,
  DeepFilterNet shipping, Rust spike, appliance packaging.
- [x] Token-admin UI 2026-12-25 (slice-84): Settings → Access section
  (shared authClient with LoginGate): token list/create (shown once)/
  revoke, invite creation with enroll URL, passkey list + enrollment
  for the signed-in identity; admin endpoints for passkey listing.
  Live stack deliberately left with auth disabled (no tokens minted
  during testing) — creating the first token from the Access panel
  or API turns enforcement on. Gates: server 804 passed, web 291
  passed, ruff/mypy/eslint clean (Docker).
- [x] DeepFilterNet3 shipping 2026-12-25 (slice-85): real neural
  Stage-2a in the Rust cdylib via `deep-filter-rt` 0.2.0 (pure-Rust
  tract, embedded DFN3 weights, MIT OR Apache-2.0 — NOTICE.md added),
  built+tested in the Docker builder and copied to
  `/app/packages/ai-rust/target/release/` (Python search path fixed —
  it previously resolved to `/packages/...` in the runtime layout).
  Windowed-sinc 8↔48 kHz resampling (verified near-perfect vs ideal);
  whole-frame output contract fixes a latent slice-18 bug (half-frame
  hop would have played audio at half speed behind a delay-carrying
  model). FFI entry points are catch_unwind-guarded (model panic →
  per-frame passthrough, never silence/process death). Measured
  (`scripts/eval_denoise.py`, lag-aligned): DFN3 beats numpy at input
  SNR ≤0 dB (+9.1/+6.3/+2.1 dB at −10/−5/0) and on voice-like signals
  at ≤0 dB, but loses at ≥+5 dB (speech-trained model attenuates
  bandlimited stationary signals; 12 dB attenuation floor +
  −20 dB threshold keep them audible). Promotion therefore stays
  opt-in via `DSPSettings.enable_deepfilternet` (default off; numpy
  remains AI-mode default). Gates: server 810 passed/1 skipped
  (cdylib now in test image), Rust 17/17 in builder, ruff/mypy clean,
  E2E 14/14 live. Still ahead: satellite UI, Rust-core spike,
  appliance packaging, DFN input conditioning (AGC/dither research).
- [x] Satellite UI 2026-12-25 (slice-86): Settings → Satellites section
  — observer fix (localStorage-persisted), TLE paste (name-line tolerant,
  mirroring server ≥69-char validation), 24 h pass prediction table
  (AOS/LOS/max-elevation/azimuths/Doppler@TCA), and scheduled-recording
  job management (receiver select, pre/post-roll, job list with next
  pass + state, delete) over the slice-79/83 APIs. Pure model layer
  (`lib/satelliteModel.ts`) + 10 unit tests. Gates: web 301 passed +
  tsc + eslint + vite build clean (Docker); live bundle carries the
  panel, passes/jobs APIs verified. Still ahead: Rust-core spike
  decision, appliance packaging, hardware bring-up.
- [x] Rust-core decision 2026-12-25 (slice-87, ADR-008): no rewrite —
  benchmark refreshed on current stack (file source marginal
  ≈0.018 core/receiver @250 kSPS; 8 receivers = 0.15 core total,
  206 MB RSS; 2.4 MSPS simulated ≈0.038 core marginal 2→4 incl.
  generator cost). Python orchestration + C++ pycsdr hot paths are
  not the bottleneck; Rust stays at measured-hot boundaries (AI
  denoiser). Revisit triggers recorded in ADR-008.
- [x] Appliance packaging 2026-12-25 (slice-88): `docker-compose.appliance.yml`
  overlay (USB passthrough, rtl_sdr default, mem/CPU caps, log
  rotation), udev rules (RTL-SDR/Airspy/SDRplay), systemd auto-start
  unit, and `docs/APPLIANCE.md` (Pi/NUC build+run, multi-arch buildx,
  first-token/auth + HTTPS notes, update/backup/hardware guidance,
  ADR-008 resource numbers). Base compose `version:` line removed
  (obsolete-key warnings). Validated with `docker compose config`
  (base + overlay) and a live redeploy.
- [x] Audio-stage plugin kind 2026-12-25 (slice-89): second plugin
  family after decoders — `AudioStagePlugin` ABC (int16 PCM in/out,
  drain/reset), registry + `openwebrx_plus.audio_stages` entry-point
  discovery, builtin `spectral-subtraction` stage, supervisor
  accounting (attach/calls/slow/errors), crash isolation via
  `SupervisedStageAdapter` (passthrough on exception). Session AI
  modes select via `DSPSettings.audio_stage` (env
  `OPENWEBRX_DSP__AUDIO_STAGE`) ahead of the DFN/numpy built-in
  selection; unknown names fall back logged. `GET /api/plugins`
  lists stages; PLUGIN_SDK documents the contract. Gates: server
  817 passed, ruff/mypy clean, E2E 14/14 live.
- [x] LLM teacher loop (teacher half) 2026-12-25 (slice-90):
  OpenAI-compatible teacher service (`ai_teacher.py`) + Settings →
  AI Teacher panel. Operator submits text + context (receiver/mode/
  freq/decoder); service calls the configured chat endpoint
  (llama.cpp/Ollama/cloud; key read from env var named in settings,
  never stored) and appends the exchange to a local JSONL labeled
  dataset — the corpus for a future local student model. Honest
  503s when disabled/unconfigured/down (fake-provider wire tests pin
  the contract; listener tokens get 403 on analyze via existing
  role middleware). Gates: server 823 passed, web 301 passed,
  ruff/mypy/eslint/tsc clean (Docker). Still ahead: student-model
  training on the accumulated dataset, hardware bring-up.
- [x] E2E harness extension + dead-code audit 2026-12-25 (slice-91):
  simulated-user E2E grows 14→17 steps (audio-stage catalog,
  satellite-job CRUD, AI-teacher status) and passes twice with a
  clean flight recorder (0 errors). Vulture audit (80% confidence)
  found dead Goertzel tuple params in 7 demod files + an unused
  `is_dit` parameter in CW — removed (coeff is now a single float);
  two test files updated to the leaner helper signature. Re-audit
  clean. Gates: server 823 passed, ruff/mypy clean (Docker).
- [x] HTTPS live verification 2026-12-25 (slice-92): runtime image run
  with a self-signed cert via OPENWEBRX_TLS_CERT_FILE/KEY_FILE on a
  scratch port — uvicorn serves HTTPS, /api/health + /app/ 200 over
  TLS, passkey authenticate/options returns real rpId+challenge over
  HTTPS, plain HTTP on the TLS port is refused. The remaining
  passkey gap is only the authenticator ceremony itself (needs a
  platform/security-key device against a trusted cert + DNS name).
- [x] Visualization plugin kind hardened 2026-12-25 (slice-93):
  frontend viz registry gains `unregisterViz` + serializable
  `listVizMetadata()` (catalog without components), exported via
  builtins; `visualizations/registry.test.ts` pins the 13 builtin
  modules/types at source level (components are browser-bound and
  cannot execute in the node test env) and exercises register/
  unregister/metadata live. PLUGIN_SDK documents the frontend viz
  plugin contract (`registerViz`, unimported = dead). Gates: web
  304 passed + tsc/eslint clean, vite build clean, E2E 17/17 live.
- [x] Student-dataset pipeline 2026-12-25 (slice-94): teacher
  dataset analytics (`dataset_stats` in status + panel by-decoder
  line), pure `load_dataset_records`/`dedupe_records` helpers, and
  `scripts/build_teacher_dataset.py` offline export (dedupe → sorted
  train.jsonl + before/after stats; verified live on synthetic
  JSONL in Docker). Gates: server 825 passed, web 304 passed,
  ruff/mypy/eslint clean (Docker).
- [x] Auto-scale layout core 2026-12-26 (slice-134): pure sizing
  engine (preferred/min water-filling) + manifest min sizes,
  applied on spawn and container resize — panels auto-fit windows
  instead of manual splitter management. Headless-verified.
- [x] Audio Terrain 3D viz 2026-12-26 (slice-133): per-receiver
  panel option (2D, 3D, or both) — post-demod audio spectrum
  surface, orbit/zoom camera, pure-FFT history core. Headless-
  verified on heppen.be (spawn → +viz → orbit screenshot).
- [x] Waterfall clarity pass 2026-12-26 (slice-132): float history
  + remap-through-range (seam eliminated), floor-anchored
  AutoRanger, row blending. Headless-verified vs reference look.
- [x] 3D Cascade Scope 2026-12-28 (slice-165): Tail clone with
  depth emphasis + fall-up spectrum wall; separate panel type.
- [x] Fall-through flow direction fix 2026-12-28 (slice-164):
  back→front→fall continuous age stream + fall projection.
- [x] Aperture drag overhaul 2026-12-28 (slice-163):
  axis-anchored deltas, optimistic rect, adaptive grab zones.
- [x] 3D scope styles (fall/tail/classic) 2026-12-28
  (slice-162): sdroxide fall-through geometry + on-panel switch.
- [x] Honest connection states 2026-12-28 (slice-161): stage
  telemetry + retry countdown in status API/UI; Kiwi
  auto-reconnect default on.
- [x] 3D scope waterfall transition 2026-12-27 (slice-160):
  surface flattens to a waterfall plane at the back, stronger
  height contrast.
- [x] Scope smoothness (W/F retry + drain-all) 2026-12-27
  (slice-159): companion reconnects with backoff; burst rows
  no longer dropped.
- [x] Mode/filter sanity clamps 2026-12-27 (slice-158):
  cross-carrier cuts clamped per mode, mode-switch clears
  manual cuts, DSP modal clears send null.
- [x] Draggable passband aperture 2026-12-27 (slice-157):
  drag to tune, drag edges to resize filter; overlay quad
  offset bug fixed.
- [x] Off-frequency demod fix 2026-12-27 (slice-156): legacy
  tunes rebuild the chain with tuned−capture Shift offset
  (measured 750→1097 Hz on a known SSB tone).
- [x] Saved remote receivers 2026-12-27 (slice-155): persisted
  server-side, one-click reconnect from Quick Connect.
- [x] Decoder-mode buttons + Displays quick-add 2026-12-27
  (slice-154): attach+tune dials, 3D scope one click away.
- [x] AI visibility + DeepFilterNet3 on 2026-12-27 (slice-153):
  compose promotion, RNNoise toggle, engine status from metadata.
- [x] Mode-aware filter width 2026-12-27 (slice-152): anchored
  slider/presets, working Default, spectrum passband rect.
- [x] DSP truthfulness fixes 2026-12-27 (slice-151): merge
  explicit-clear, mode aliases + honest rejection, metadata
  cuts/denoiser echoes.
- [x] Left control panel (TRXdeck layout) 2026-12-27
  (slice-150): readout/steps/bands/modes/filter/AGC/
  interference/audio/bookmarks/share — all wired live.
- [x] Clean-slate startup + wheel tuning 2026-12-27
  (slice-149): no default receiver auto-open, Test section in
  Add Receiver, wheel fine-tunes scopes (ctrl+wheel zooms).
- [x] Claude patches pulled + header fix 2026-12-27 (extern.
  slices 146/147 + our 148): 3D RF Scope, Kiwi W/F scopes in
  dBm, radio palette, FFT header bin-count correctness.
- [x] TRXdeck presentation pass 2026-12-26 (slice-147): ranger
  median@8%, width [35,80] dB, stronger temporal smoothing.
- [x] Retune history fix 2026-12-26 (slice-146): click-tuning no
  longer washes waterfall history away (no shift; rate-change
  clear + stretch reset).
- [x] Pull slice-144 from origin/websdr-v2 + ranger/S-meter
  recalibration 2026-12-26 (slice-145): median-anchored
  AutoRanger, dBFS S9 reference.
- [x] External-review waterfall fixes 2026-12-26 (slice-143):
  upload-buffer scroll, worker resize observer, resize redraw.
- [x] Audit v2 + live-forensics fixes 2026-12-26 (slices
  140–142): error-frame dispatch, terminal-close reconnect stop.
- [x] Propagation heat-map 2026-12-26 (slice-139): WSPR/FT8 spot
  grids on MapLibre (`propagation-map` panel).
- [x] Panadapter zoom/pan 2026-12-26 (slice-138): wheel-zoom at
  cursor, shift-drag pan, dbl-click reset (waterfall+spectrum).
- [x] FFT level prime 2026-12-26 (slice-137): first-frame snap,
  no hot band on young waterfalls.
- [x] Cross-project audit + sdroxide/Thetis borrows 2026-12-26
  (slice-136): `docs/code-audit-2026-12.md`, station-check page,
  bandplan strip, spoken announcements.
- [x] Waterfall history hydration 2026-12-26 (slice-135): session
  FFT ring (512) replays into remounted waterfall panels (tab
  switches no longer reset history to a growing strip).
- [x] Waterfall fill + auto-range 2026-12-26 (slice-131): u_fill UV
  stretch (young panels full-height immediately) + AutoRanger
  display windows in waterfall+spectrum (reference contrast).
  Headless-Chromium verified on heppen.be.
- [x] Waterfall scroll rate + dark prefill 2026-12-26 (slice-130):
  Kiwi chunk 1024 (~10 fps scroll, was ~3), prefill t≈0.05.
  Headless-Chromium verified clean live waterfall/spectrum.
- [x] Passband overlay removed 2026-12-26 (slice-129): solid orange
  block at narrow spans gone (thin tuned marker only, like reference
  clients); tuned-line width fallback fixed for worker canvases.
- [x] Reference-look presentation pass 2026-12-26 (slice-128):
  FFT normalization target min+30% (dark floor, signals pop),
  viridis default colormap, ±120 dB offset clamp.
- [x] Waterfall render starvation fix 2026-12-26 (slice-127):
  history texture pre-filled from first frame (was ~100 s of blue
  zero-rows) + render-worker renders synchronously instead of
  RAF-hopping (worker RAF throttled → near-empty history while
  frames flowed). Server data/routing verified healthy via WS tap.
- [x] FFT auto-level + hash enforcement + audio tap 2026-12-26
  (slice-126): session EMA normalization puts every source's bins
  mid-display-range (Kiwi median −16.7 → −51.7 dB); FNV-1a
  receiverIdHash verified per frame in the SharedWorker (misrouted
  frames dropped+beaconed); server audio tap endpoint records sent
  PCM to WAV (analysis: continuous, no frame-boundary clicks —
  pops are browser jitter / real static).
- [x] Frontend multi-receiver routing fixes 2026-12-26 (slice-125):
  SharedWorker auto-reconnect (was: one socket death froze panels/
  audio forever), AudioPlayer reset on receiver switch (seq-splice
  pops), TuningBar slider bounded per receiver (was 0–2 GHz!),
  Kiwi retune ≤32 MHz clamp + 150 ms throttle. Diagnosed from the
  user's live session traces (browser client-event log + server log).
- [x] Kiwi runtime tuning fixed 2026-12-26 (slice-124): live
  `SET mod=iq` retune on setFrequency (was label-only legacy path →
  aliased static outside the 12 kHz capture); out-of-span tunes on
  legacy hub parents now rejected honestly. Live heppen retune
  14.15→7.074→7.100 MHz verified streaming; IQ boundary analysis
  clean (pops were the mistuned demod).
- [x] Kiwi policy tokens/redirect/reconnect (Claude review) 2026-12-26
  (slice-123): `too_busy`/`down`/`exclusive_use`/`inactivity_timeout`/
  `ip_limit`/`password_timeout`/`reason_disabled`/`kiwi_kick`/
  mid-stream `badp` raise policy errors (never retried); `redirect`
  followed ≤3 hops with per-hop ext_api check; opt-in backoff
  reconnect (`auto_reconnect`); WF companion A/B-verified unnecessary
  on heppen (4 min WF-off streaming) → default off, opt-in retained.
- [x] Kiwi badp-before-sample_rate burst fix 2026-12-26 (slice-122):
  heppen.be trace showed burst never firing (badp=0 precedes
  sample_rate there) → stale session, 0 frames. Burst now fires on
  either trigger; heppen verified streaming 60 s+. Debug bundle:
  /tmp/opencode/heppen-bundle.zip.
- [x] Kiwi connection robustness 2026-12-26 (slice-120, diagnosis
  credit Claude): `ping_interval=None` (fork 40 s ping-timeout),
  1 Hz keepalive, stock W/F companion socket, unified SND-packet
  decode (stock frames were being misparsed), `/status` ext_api=0
  gate + `too_busy`/`down` honest errors, `_ar_replied_rate` reset,
  hub pump-error propagation to UI, comprehensive connection
  logging. Live: autre streams 65 s+, g3sdr shows the ext_api
  refusal verbatim, boomerthedog streams 70 s+.
- [x] Student wiring + live-capture attempts 2026-12-26 (slice-119):
  corrector wired into decoder events (flag-gated, additive
  `student_text`); boomerthedog live captures (FT8/CW/RTTY segments)
  yielded 0 usable records — FT8 plugin needs channelization+Costas
  sync, CW carrier steady, RTTY decodes rejected as garbage.
  Capture/label tooling shipped for future attempts.
- [x] Recordings persistence fix 2026-12-26 (slice-118): compose
  env pins recordings_dir/database_url into the recordings volume
  (relative defaults resolved container-locally and were wiped on
  recreate — dataset/jobs/model now survive, verified twice).
- [x] Student corrector trained + evaluated 2026-12-26 (slice-117):
  char-LM + edit-channel model (`student_model.py`) over the teacher
  corpus, `POST /api/ai/student/correct` endpoint. Three LOTO-CV
  sweeps: ungated LM hallucinates trained messages onto unseen text
  (exact 0.36–0.53 vs 0.711 baseline); shipped config (penalty 3,
  bigram LM, lim 3, callsign augmentation, SNR<0 gate) ties exact
  0.711, CER 0.203→0.202 — safe, near-neutral at 155 records.
  Bigger/live corpus is the lever for real gains.
- [x] Teacher corpus + demod chunk fixes 2026-12-26 (slices 115/116):
  fixed CW/RTTY demodulators corrupting under production chunked
  feeds (RTTY partial-window discard; CW first-batch-median floor
  poisoning). Generated `datasets/teacher-corpus.jsonl` (155
  synthetic CW/RTTY records, ground-truth teachers, SNR sweep) via
  `scripts/generate_teacher_dataset.py`; export pipeline verified
  and corpus loaded into the live dataset (status shows 155
  examples). Student training unblocked pending a trainer.
- [x] Kiwi fork dialect (ZynqSDR/Web-888) 2026-12-26 (slice-113):
  `/VER` maj!=1 → `/kiwi/<ts>/SND` path, SERVER DE greeting-led burst
  on badp=0, 20-byte SND packets with BE int16 IQ at server
  audio_rate resampled to iq_sample_rate via streaming FIR resampler.
  Wire-probed from boomerthedog's own served JS + live traces;
  product client now streams from boomerthedog.com (was
  ConnectionClosedError/0 frames). Stock maj==1 path unchanged.
- [x] Discover button in owrx_link form 2026-12-25 (slice-112):
  probes the typed host via /api/link/discover, fills port + slice
  rate from the peer summary, honest amber/green result line.
- [x] OWRX-Link UDP discovery (M6) 2026-12-25 (slice-111): peers
  answer `OWDX1` probes on link-port+1 with JSON summary (capture
  rate/centre, link+SpyServer ports, client counts);
  `GET /api/link/discover?host=` probes without raising (honest
  reachable=false). DebugPanel link strip shows the discovery port.
  Verified container-to-container (main discovered peer) plus
  hostname-resolution unit test. Remaining polish: QR pairing UX.
- [x] SpyServer-compatible listener (M5) + link limits (M6-lite)
  2026-12-25 (slice-110): our server now also speaks stock SpyServer
  protocol (Hello/DeviceInfo/ClientSync/SetSetting/Ping, IQ formats
  u8/i16/i24/f32, per-client decimation/subband chains) so SDR#,
  SDRconnect-style clients, and our own SpyServerSource can connect
  to the same capture. Link server gained max-clients/max-slices
  enforcement (badp=5 lesson). Verified peer↔main loopback in both
  directions (link slices + SpyServer protocol). Remaining M6:
  mDNS discovery + QR pairing UX (documented in design).
- [x] OWRX-Link quality/codecs + resume (M4) 2026-12-25
  (slice-109): per-client `quality=floor:N|bits:N` quantization
  (noise-relative step) and `coding=raw|samples|transform|auto`
  (Rice samples codec + block-DFT transform codec, both tested
  round-trip) on the link; passthrough-slice resume from the hub
  cache ring with Dropped gap signaling. Live loopback at
  floor:12/auto ran ~0.65 Mbit/s vs 8 Mbit/s raw. Next per design:
  M5 SpyServer-compatible listener, M6 pairing/discovery polish.
- [x] OWRX-Link multi-DDC slices (M3) 2026-12-25 (slice-108): one
  link connection multiplexes many slices — server subscribes each
  slice to its own DDC chain (VfoChain) with per-slice State/epochs
  and Dropped accounting; client shares a single TCP connection
  across receivers to the same peer (refcounted manager, auto slice
  ids, runtime retune = resubscribe). Verified live two-container:
  wide 250k + narrow 125k receivers streaming simultaneously over
  1 peer connection (slices [0,1], 0 drops). Frontend catalog form
  for owrx_link added. Next: M4 quality/Rice codec.
- [x] OWRX-Link v1 + connections observability 2026-12-25
  (slice-106/107): our own server-to-server link protocol
  implemented — binary framing (Hello/Info/State/Set/Iq/Dropped/
  Status/Notice/Ping), 48-byte IQ block headers (index/time_ns/epoch/
  step/noise-floor/clipped/lost), raw-int16 codec v1, floor control
  (first client controls), per-client bounded queues with Dropped
  gap signaling, 1 s Status telemetry, optional token auth.
  `LinkServer` serves the default capture when `link.enabled`
  (OPENWEBRX_LINK__ENABLED=1, port 5556); `owrx_link` source backend
  consumes it as ordinary IQ (local chains unchanged). Verified
  two-container loopback (peer instance → main spawn:
  connection=streaming, 1281 FFT frames; peer /api/connections shows
  the 1 client). Observability: GET /api/connections aggregates
  per-receiver health + link clients; DebugPanel gained a
  Connections strip; render-worker errors now forward to the flight
  recorder. Gates: server 844, web 312, E2E 19/19. Next per design:
  M3 multi-DDC slices, M4 quality/Rice codec, M5 SpyServer listener.
- [x] Hub hardening M1 (slice-105): IqHub chunks now carry HubChunk
  envelopes {samples, index, time_ns, replay} — subscribers detect
  gaps by index discontinuity; late-join cache ring (default 2 s)
  seeds VFO taps via stream(replay=True); per-subscriber
  queued/dropped stats exposed on GET /api/hubs. Session loops
  unwrap envelopes (last-frame time from capture timestamps).
- [x] Streaming-core audit + OWRX-Link design + local sims
  2026-12-25 (slice-104): comprehensive audit of capture/hub/session/
  wire/frontend streaming (`docs/streaming-core-audit.md`, findings
  F1–F9); researched SpyServer/OpenSpyServer (OpenShannon protocol +
  sim device)/SDRconnect WS API and designed our own link protocol
  (`docs/owrx-link-design.md`: multiplexed slices, epoch/State,
  quality quantization, cache/resume, floor control, processing
  placement). Major find: our SpyServer client used invented literals
  (16-byte headers, wrong cmd numbering) and could not interop with
  any real server — rewritten to the captured wire format and
  verified against a real OpenSpyServer 0.2.11 simulator (768k +
  decimated 192k streaming). Local sim harness: `docker-compose.sim.yml`
  (fake KiwiSDR with connection stats + OpenSpyServer sim profile) —
  container-to-container Kiwi test showed exactly 1 upstream
  connection; no public servers needed for development.
- [x] Duplicate-endpoint guard 2026-12-25 (slice-103): user screenshot
  showed three errored Kiwi receivers accumulated (two dead
  boomerthedog forks + one autre that streamed 101 FFT frames then
  got displaced — servers allow ONE connection per IP, badp=5).
  Quick-connect now checks existing receivers by endpoint+type
  before spawning and offers "Open existing receiver" instead of
  cannibalising the live session (spawn-anyway override remains).
  Pure helpers remoteEndpointOf/findDuplicateReceiver in lib/api
  (+ tests). Note: container restart for this deploy cleared the
  stale errored sessions from the live stack.
- [x] Kiwi handshake fixed (official-client sequence) 2026-12-25
  (slice-102): researched jks-prv/kiwiclient (KiwiSDR author's Python
  client) — its SND setup differs from ours in load-bearing ways:
  auth immediately on open (no greeting/WHO), and on the first
  `MSG sample_rate` it fires squelch/gen/ident_user/mod=iq/agc/
  keepalive, with `SET AR OK in=<audio_rate> out=44100`. Adopting
  that sequence (out kept at our IQ rate 12000, verified equivalent)
  makes all three v1.902 servers stream real IQ from this sandbox:
  wrhnet.co.uk:8073, sdr.autreradioautreculture.com:8073 and
  g3sdr.com:8079 (product probe + REST spawn: state=streaming,
  fft/audio frames flowing). badp=5 decode from the same source:
  "No multiple connections from the same IP address" (rate limit we
  tripped while probing; fails fast with the code since slice-101).
- [x] Debugger UX + worker window-crash fix 2026-12-25 (slice-101):
  user screenshot showed repeated "window is not defined" floods —
  OverlayRenderer.draw (runs inside the render worker) referenced
  bare `window.devicePixelRatio`, throwing every frame and freezing
  worker waterfalls; guarded in overlay.ts + SpectrumRenderer.
  DebugPanel: fullscreen toggle, 92vh/max-w-6xl default, wrapped
  message text, compact timestamps, click-to-expand row detail
  (full message + pretty fields). Kiwi auth refusal now fails fast
  with the badp code (observed badp=5 rate-limit after heavy probing
  of the two user servers — stopped probing them; sandbox shares the
  user's LAN egress, so remaining drop cause is server-side
  per-IP/channel policy vs repeated-probe history, unverifiable
  further from here). Gates: server 834, web 310, E2E 18/18.
- [x] Kiwi live diagnosis vs two user servers 2026-12-25 (slice-100):
  protocol fixes from the real v1.902 client JS — connect path is
  `/ws/kiwi/<ts>/SND` (we omitted `/ws/`) and the client must greet
  with `SERVER DE CLIENT openwebrx.js SND` first; fake-server test
  updated to pin both. Wire-level diagnosis against
  sdr.autreradioautreculture.com:8073, g3sdr.com:8074/8079,
  wrhnet.co.uk:8073 (+ a badp=1 control): auth succeeds (badp=0),
  config dumps, then every v1.902 server closes SND ~160 ms after
  `MSG audio_init` regardless of sequence variations tried (dbug/
  browser/agc/ident/AR OK values/WF-first/EXT-first/USB mode/headers;
  even with no SET mod at all). g3sdr:8074's own config says its
  antenna is offline for maintenance (use :8079). Remaining cause is
  most likely per-IP policy against this sandbox's shared egress
  (140.82.141.167) — unverifiable further from here (no drivable
  browser in this env); from a residential IP the now-faithful client
  is expected to stream like the browser client. UI surfaces the
  failure as connection=error (slice-99).
- [x] Connection visibility + receiver probe 2026-12-25 (slice-99):
  user report — pasted a KiwiSDR URL into the OpenWebRX(+) tab; pane
  spawned silently dead (no frames, no sound) with no way to tell.
  Server: per-receiver `connection` status (streaming/stale/error/
  idle + error text + frame counters) on GET /api/receivers, source
  endpoint included; clean stream-close now records an error instead
  of misleading idle. Probe endpoint GET /api/sources/probe
  classifies kiwi vs openwebrx from homepage markers. Frontend:
  TuningBar shows status dot + label + source identity + error,
  receiver tabs carry dots (3 s poll), Quick-connect probes first
  and auto-corrects the tab with a notice. Verified live: probe
  identifies sdr.autreradioautreculture.com as kiwi; that Kiwi (v2)
  still closes our v1 client within ~1 s — now surfaced as
  error state instead of silent empty panels. Gates: server 833,
  web 309, E2E 18/18.
- [x] Worker-waterfall crosshair crash fix 2026-12-25 (slice-98):
  user-reported "n.setOverlays is not a function" on Quick-connect
  spawn — WaterfallViz's worker-mode stub renderer lacked
  setOverlays and attachCrosshair called it at mount. Fix: overlays
  forwarded to the render worker (`overlays` message), main-thread
  axis tracked from FFT frames (mouse/click restored in worker
  mode), CrosshairRenderer.setOverlays made optional + guarded.
  Regression tests (crosshair attach with stub renderer, worker
  protocol). Verified live: exact user URL
  (sdr.autreradioautreculture.com:8073) spawns 201 server-side.
- [x] Handoff docs truth-up 2026-12-25 (slice-97): AI-HANDOFF +
  STATUS claims refreshed to current reality (DFN3 shipped opt-in
  slice-85, RNNoise WASM shipped slice-78, 18 decoders, 13 viz,
  SDRangel fake/driver shipped slice-25/35, snapshot counts
  828/304). Docs-only.
- [x] Satellite job persistence 2026-12-25 (slice-96): scheduler jobs
  now persist to `<recordings_dir>/satellite-jobs.json` (atomic
  tmp+replace; saved on create/delete and start/stop transitions;
  corrupt records skipped on load) and reload at startup — verified
  across a real container restart. Also removed the now-dead
  `AITeacherService.example_count`. Spectrum thread-off evaluated
  and deferred with rationale in STATUS (line-strip upload is
  negligible; crosshair needs the trace main-thread). Gates: server
  828 passed, ruff/mypy clean (Docker).
- [x] SDR passthrough decision 2026-12-25 (slice-95): base compose
  stays hardware-free by default (file fixture → simulated fallback,
  safe first-run everywhere); the appliance overlay (slice-88) is the
  hardware path — `rtl_sdr` default + `/dev/bus/usb` passthrough +
  udev rules. No change to the base file's commented devices stanza
  needed beyond the overlay.
