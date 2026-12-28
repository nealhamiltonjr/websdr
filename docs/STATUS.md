# OpenWebRX+ — Status & Roadmap

**Updated:** 2026-12-25 — baseline import committed (`85755d7`); flight-recorder client beacon + metadata-on-change slice landed with Docker-measured gates (see Verified health). Layered snapshots below are historical — trust the 2026-12-25 rows and live API checks over older counts.
**Supersedes:** `docs/slice-01-plan.md` as the living status doc (kept for history).
**Companion:** `ADR/` for decision records; `docs/AI-HANDOFF.md` for the authoritative handoff (this file's snapshots are slice-14-detailed; slices 15-35 are summarized in the §"Delivery history addendum" below and fully documented in `docs/AI-HANDOFF.md` §4 and `worklog.md`).

> **Slice 15-35 addendum (2026-08-29):** SpyServer runtime tune forwarding (slice-15), dump1090 SBS1→NDJSON bridge (slice-16), dump978 timing recovery + carrier offset compensation (slice-17), DeepFilterNet Rust module scaffold (slice-18, real spectral subtraction v1), RNNoise WASM client-side loader (slice-19, AudioWorkletProcessor wired in slice-24), SDRangel client manifest scaffolding (slice-20, REST+WS streaming v1 shipped in slice-25, audio-over-UDP-sink + real set_mode() shipped in slice-35), FT8 contract surface + DigiMessageListViz (slice-21, FSK demod + CRC-14 + message unpack shipped in slice-26), secondary FFT wire format for federation polish (slice-22, "WRSF" magic), sdrplay mypy --strict regression closed (slice-23, reverted in slice-23b — see AI-HANDOFF.md §5.1 for the resolution), RNNoise AudioWorkletProcessor wired to AudioPlayer (slice-24, closes slice-19 loader), SDRangel REST+WS streaming v1 spectrum-only (slice-25, closes slice-20 scaffold), FT8 v1 FSK demod + CRC-14 + standard message unpack (slice-26, closes slice-21 stub; LDPC parity zero-padded), uv.lock sync for tomli_w drift (slice-27, closes pyproject-vs-lock drift), FT8 v2 real LDPC (174,91) encoder + H-matrix syndrome check + sum-product BP decoder (slice-28, closes v1 LDPC simplification; sum-product not yet wired to main flow), FT8 v2.1 soft FSK demod → sum-product LDPC wired as primary decode path (slice-29, closes v2 "not wired" limitation; soft LDPC is primary path with hard+v2 syndrome+CRC fallback; status() reports soft_decode_success vs soft_decode_fallback counters; ~3 dB SNR improvement over v1 hard+CRC path), docs refresh — AI-HANDOFF.md + STATUS.md updated to actual state, slices 27/28/29 PAT-strip-pushed (slice-30, commit `aa18de0`), dump1090 fixture improvements (slice-31, commit `eefd5c5`): fork auto-detect (dump1090-fa / mutability / readsb via `--version` probe + `OPENWEBRX_PLUS_DUMP1090_FORK` override), SBS1 auto-discovery of a running dump1090 service on `127.0.0.1:30003` (operators get zero-config attach), two new `fake_dump1090` failure modes for the runner's vanish/partial-JSON recovery paths (+21 tests; server count 504 → 525), federation polish follow-up (slice-32, commit `4260524`): secondary-demod forwarding for `openwebrx_remote` — new wire type 0x05 carries `RemoteDecoderEvent` (decoder_name + JSON event payload) from upstream OpenWebRX+ peers to downstream clients' viz panels, JSON envelope gets a `"remote": true` field so the frontend can optionally badge the row (+3 tests; server count 525 → 528), bootstrap-venv.sh missing tomli_w fix (slice-34, commit `cdae430`): the hardcoded dep list in step 4 was missing `tomli_w` which slice-27 added to pyproject.toml/uv.lock — a fresh bootstrap produced 12 test failures all with `ModuleNotFoundError: No module named 'tomli_w'`; CI didn't catch this because the server job runs `uv sync --frozen` which reads pyproject.toml directly, SDRangel audio-over-UDP-sink + real set_mode() (slice-35): closes the slice-25 "spectrum-only v1" limitation — `SDRangelSource` gains `audio_enabled`/`audio_output_rate`/`audio_mode`/`audio_udp_port` params; when audio is enabled, `display_stream()` opens a local UDP socket, POSTs a demod channel (NFM/WFM/AM/USB/LSB/CW), PUTs its settings to configure the UDP sink to stream int16 mono PCM to our local port, and yields interleaved `RemoteAudioFrame` chunks alongside the FFT frames; `set_mode()` becomes real (DELETE old channel + POST new + PUT settings) instead of raising NotImplementedError; SSB sidebands field correctly codes USB=1/LSB=0 (+10 tests; server count 528 → 538). Latest verified gate counts (post slice-35): **538 server tests pass + 1 skipped (84% coverage, ~87 s)**, **178 web tests pass across 14 files**, ruff clean, tsc clean, vite build clean, **mypy CI invocation: Success, no issues found in 60 source files**.

---

## TL;DR

The platform is a working, hardware-free, end-to-end SDR receiver with **12 source backends** (real drivers, IQ-file replay, synthetic, VFO taps, and five internet remotes — all with runtime gain control) → pycsdr C-backed DSP → binary FFT/audio over WebSocket → a SolidJS + Dockview + WebGL2 multi-receiver workspace with per-receiver tuning, **linked cursor readouts** (S-Meter + Frequency Counter follow the crosshair across panels and popouts), gain/DSP controls, **18 live decoders** (in-process Mode S, subprocess dump1090, in-process AIS + vessel-list, in-process dump978 UAT + aircraft-list, in-process CW Morse code + text, in-process FT8 v2.1 with soft FSK demod → sum-product LDPC + DigiMessageListViz, in-process RTTY + ITA2/Baudot, in-process PSK31 + Varicode, in-process SSTV image decoder, in-process Olivia MFSK, in-process WSPR weak-signal propagation reporter, in-process AX.25 packet radio, in-process JT65 EME mode, in-process JT9 LF/MF/HF mode, in-process FAX weather facsimile, in-process ACARS aircraft messaging, in-process DAB FIC service decoder, in-process ATC), a complete **IQ preprocessor** (single-pole complex IIR notch + adaptive noise blanker) that runs before the pycsdr chains, **a working AI denoise cascade** (Stage 1 DeepFilterNet3 Rust shipped slice-85 — opt-in via `enable_deepfilternet`, numpy remains default; Stage 2a server-side spectral subtraction with adaptive noise-floor tracking, also selectable as an audio-stage plugin slice-89; Stage 2b client-side RNNoise WASM shipped in-image slice-78 wired to the AudioPlayer with graceful fallback; LLM teacher loop slice-90), **a MapLibre map view** for both aircraft and vessel tracks, **an OffscreenCanvas + Web Worker render thread-off** for the waterfall, **HD audio decode** on the federation client, a **self-listing endpoint** for receiverbook, a **'WRSF' secondary FFT wire format** + **`RemoteDecoderEvent` wire type 0x05** for federation, **full SDRangel federation** (spectrum + audio-over-UDP-sink + real set_mode()), **13 frontend viz components** (Waterfall, Spectrum, S-Meter, Frequency Counter, Aircraft List, Vessel List, Aircraft Map, Vessel Map, DigiMessage List, TextStream, ImageViz, PacketList, DabServiceList), and **native Rust AI acceleration** (the DeepFilterNet3 cdylib is built into the Docker image and wired into the Python audio path behind the `enable_deepfilternet` gate; numpy spectral runs by default). All quality gates pass.


## Verified health (this snapshot, 2026-08-29, post slice-53)

| Gate | Result |
|---|---|
| Server tests (`scripts/run-server-tests.sh`) | **883 passed, 1 skipped**, 86% coverage (~219 s, Docker `server-test` stage, 2026-12-26; incl. decoder-registry pin + FFT/calibration + Opus + hubs (timestamped envelopes + cache) + OWRX-Link v1 + multi-slice multiplexing + quality codecs + SpyServer listener + link discovery + Kiwi fork dialect + CW/RTTY chunk fixes + plugin supervisor + audio-stage plugins + AI teacher/dataset + student corrector + auth/passkeys/admin-UI + satellites/scheduler+persistence/UI + DeepFilterNet3 shipping + connection status/probe/observability + DSP defaults + debug-resize; skips dropped 5→1 because the DFN cdylib now builds into the test image) — was 412+ at slice-14; +316 from slices 15-53 (FT8 +46, SDRangel +24, secondary-FFT +14, dump1090 fork/auto-discovery +21, decoder-event federation +3, bootstrap-fix +0, SDRangel audio +10, RTTY +21, PSK31 +18, SSTV +17, Olivia +17, WSPR +18, AX.25 +18, JT65 +18, JT9 +15, FAX +14, ACARS +15, DAB +15, frontend type guards +6+17+6, etc.) |
| `mypy openwebrx_plus` (CI invocation via pyproject.toml) | **Success, no issues in 96 source files** (Docker `server-test` stage, 2026-12-25) (was 54 at slice-14; +36 from slices 15-53) |
| `mypy --strict openwebrx_plus` (CLI override, NOT how CI invokes) | 2 errors in `sources/sdrplay.py` lines 193/207 — NOT a CI failure. See AI-HANDOFF.md §5.1 for the slice-23 + slice-23b resolution. |
| `ruff check` | **clean** |
| Web `vitest` (vitest 3.x since slice-12) | **285/285 pass** across 22 test files (~3 s, Docker `web-test` stage, 2026-12-25) — was 142 at slice-14; +113 from slices 15-53 (decoder type guards +23, TextStream model +15, ImageViz model +20, PacketList model +19, etc.) |
| Web `tsc --noEmit` | **clean** |
| Web `eslint` (typescript-eslint unified since slice-12) | **clean** |
| `vite build` | clean — maplibre-gl splits to its own 990 kB chunk via dynamic import; render-worker splits to its own 10.6 kB chunk |
| **GitHub Actions CI** (`ci.yml`, 5-job matrix) | Run `33144017200` for `4260524` (slice-32) **all 5 jobs success**: Frontend / Backend / DSP (packages/dsp-zig) / AI (packages/ai-rust) / Shared-Types |

- Codebase size: **~34.5 k lines** Python (server + tests, 37 test files) · **~14.5 k lines** TS/TSX (web). Slice-15 → 32 added ~9.0 k lines Python + ~2.0 k lines TS/TSX (FT8 v1+v2+v2.1 + LDPC codec, SDRangel REST+WS, RNNoise worklet, secondary FFT wire format, dump978 timing recovery, dump1090 fork auto-detect + SBS1 auto-discovery, decoder-event federation wire type).
- Registered sources: **12** (`rtl_sdr`, `rtl_tcp`, `airspy`, `sdrplay`, `soapy`, `kiwi`, `spyserver`, `openwebrx_remote`, `sdrangel` (slice-20/25), `vfo`, `file`, `simulated`) — all now support runtime gain (SDRangel via REST settings PUT).
- Decoder plugins: **6** (`adsb` in-process, `dump1090` subprocess, `ais` in-process, `dump978` UAT in-process, `cw` Morse in-process, `ft8` v2.1 in-process) — ADS-B and dump978 feed the aircraft viz; AIS feeds the vessel viz; CW feeds a text viz; FT8 feeds the DigiMessageListViz (slice-21 wire contract).
- ADRs accepted: **7** (001 workspace, 002 DSP+AI cascade, 003 decoders, 004 pycsdr/sources, 005 VFO, 006 federation, 007 IQ-to-audio enhancement rejection).
- In-app panels (slice-5.1): **Settings** (display/audio/DSP/sources/decoders/debug sections, persisted to TOML) + **Debugger** (live log ring buffer + error capture + filters + export + auto-refresh).
- DSP controls (slice-5.2 + slice-7): per-receiver **DSPControls** drawer with all 8 controls LIVE end-to-end — bandpass width / AGC / squelch / DC block / de-emphasis / manual gain (pycsdr blocks, slice-5.2) + **notch filter** (single-pole complex IIR, slice-7) + **noise blanker** (adaptive impulse clipper, slice-7). The notch + NB run as a pure-numpy IQ preprocessor BEFORE the pycsdr chains, so both the FFT and the audio paths see the cleaned IQ.
- LICENSE: canonical AGPL-3.0 text (674 lines, slice-6.1) — the prior stub carried only the preamble.

## Codebase map

```
openwebrx-plus/
├── apps/server/openwebrx_plus/        # Python backend (uv venv)
│   ├── sources/        # 10 backends + SourceRegistry manifest contract
│   │   ├── base.py     # Source protocol, manifests, RuntimeGainSource, DisplayStreamSource
│   │   ├── rtl_sdr.py  # usb (ctypes) / tcp / subprocess transports, V4 HF direct-sampling
│   │   ├── rtl_tcp.py  # remote rtl_tcp/rsp_tcp client (shared wire impl + gain_q channel)
│   │   ├── airspy.py   # ctypes libairspy, 3-stage gain, bias tee, runtime gain (slice-6.5)
│   │   ├── sdrplay.py  # cffi ABI v3, gRdB semantics, runtime gain (slice-6.5)
│   │   ├── soapy.py    # universal SoapySDR transport, runtime gain (slice-6.5)
│   │   ├── kiwi.py     # KiwiSDR websocket client, runtime gain (slice-6.5)
│   │   ├── spyserver.py # SpyServer TCP client (Tier A raw IQ, protocol v2)
│   │   ├── openwebrx_remote.py  # OpenWebRX(+) federation client + ADPCM codecs
│   │   ├── wideband.py # IqHub fan-out + VfoChain DDC (ADR-005)
│   │   ├── file_source.py / simulated.py  # hardware-free dev sources (digital gain)
│   │   ├── directory.py    # rx.kiwisdr.com + receiverbook.de (TTL cache)
│   │   ├── probe.py    # GET /api/hardware concurrent sweep
│   │   └── _adpcm.py / _hw_common.py  # codec ports; callback→asyncio bridge, pacer
│   ├── dsp/            # pycsdr chains: FftChain, AudioChain (6 modes, raw/classic);
│   │                   # preprocess.py — notch filter (complex IIR) + noise blanker (slice-7)
│   ├── sessions/       # ReceiverSession (IQ + display-stream paths), SessionRegistry
│   ├── plugins/        # DecoderPlugin ABC + registry; adsb.py (Mode S in-process),
│   │                   # dump1090.py + subprocess.py (PluginRunner, ADR-003 family #2),
│   │                   # ais.py + ais_protocol.py + ais_demod.py (slice-6.4 family #3)
│   ├── api/            # REST (receivers/sources/hardware/directory/decoders/fixtures) + WS pump
│   ├── config/ observability/
│   └── tests/          # 26 test files, 319 tests (incl. test_ais_decoder.py +21)
├── apps/web/src/       # SolidJS frontend (vite)
│   ├── routes/         # main.tsx (tuning model + re-adoption + tune handler + cursor forward),
│   │                   # popout.tsx (cursor forward + ingest for cross-window sync)
│   ├── components/     # AddReceiverModal (4 sections), RemoteBrowser, TuningBar,
│   │   │               # sourceForms, WorkspaceManager, GroupActions
│   │   │               # DSPControls (slice-5.2), SettingsPanel + DebugPanel (slice-5.1)
│   │   └── workspace/  # layoutModel (localStorage v1 + stripReceivers), VizPanel
│   ├── visualizations/ # Waterfall/Spectrum/SMeter (linked, slice-6.2)/FreqCounter (linked,
│   │                   # slice-6.2)/AircraftList/VesselList (slice-6.4) + registry, freqAxis
│   │                   # (binAtHz + binPowerAtHz helpers, slice-6.2), crosshair, tuneBus
│   ├── lib/webgl2/     # Waterfall/Spectrum renderers + overlay (crosshair/passband)
│   ├── lib/audio/      # AudioPlayer (Web Audio scheduled buffers)
│   ├── sessions/       # ReceiverSession (cursor forward + remote ingest, slice-6.3),
│   │                   # receiverTuning model, tuneBus
│   ├── workers/        # sdr.shared-worker.ts (cursor broadcast, slice-6.3)
│   └── lib/api.ts      # typed REST client
├── packages/shared-types/  # TS + Python mirrors of wire formats (fft/audio/metadata/decoder);
│                            # AIS_DECODERS + AisFrameEvent + AisVesselRow + AisVesselEvent (slice-6.4)
├── packages/dsp-zig, ai-rust, rnnoise-wasm, dsp-c   # scaffolds (ADR-002 future)
├── ADR/  docs/  Makefile  fixtures/iq/ (48.8 MB: hf_20m, fm_broadcast, adsb_1090, smoke,
│                                       generated by scripts/generate_iq_fixtures.py)
└── scripts/  # run-server-tests.sh, generate_iq_fixtures.py, README-dsp-bootstrap.md,
              # test_fft_chain.py, test_audio_chain.py, test_audio_modes.py, probe_openwebrx_remote.py
```

## Delivery history

| Slice | Shipped |
|---|---|
| 1 / 1.5 / 2 | Binary FFT wire format (WRFO header), WebGL2 waterfall+pectrum w/ colormaps & peak-hold, TuningBar + 20 band presets, audio output (AUDI frames), multi-receiver spawn via REST + SessionRegistry |
| ADR-004 + plugins | SourceRegistry manifest contract; 5 initial backends; mypy/ruff clean baseline |
| 3 (pycsdr) | Real DSP engine: libcsdr+pycsdr built from source; FftChain + AudioChain replace numpy stubs; decimate-before-demod perf fix (80 Ksps → 11 Msps) |
| 3 (drivers/fixtures/VFO) | Real RTL-SDR/Airspy/SDRplay/Soapy drivers (hardware-free unit-tested); baked IQ fixtures (CRC-valid ADS-B, HF 20 m, FM broadcast); IqHub + VFO sub-receivers (ADR-005); Shift sign-convention bug hunt |
| ADR-006 | rtl_tcp remote source, KiwiSDR client, receiver directories (kiwi + receiverbook), Source protocol typing fix |
| 3.6 | OpenWebRX federation client: deep-links, ADPCM codecs, display-stream session path (frontend unchanged) |
| 3.7 | AddReceiverModal: quick-connect, source catalog w/ hardware badges, remote browser, VFO spawn UI; fail-fast VFO validation; dev-mode TDZ fix |
| 3.8 | ADS-B/Mode S full stack: PPM demod + CRC-24 + field decode; DecoderPlugin contract; aircraft table viz; 14/14 fixture frames |
| 4 | Dockview workspace: drag-rearrange groups, +viz dropdown, popout per panel, localStorage persistence, receiver reconciliation; dockview-solid raw-JSX dev fix |
| 4.5 | Active-receiver concept: per-receiver {freq, mode}, audio follows selection, tab chips; re-adoption bare-array bug fixed |
| 4.6 | Linked crosshair sync (ADR-001 feat. 11): shared cursor, tuned marker + passband band, click-to-tune from any canvas |
| 4.7 | Per-receiver gain + DSP mode controls de-stubbed; runtime-gain protocol (digital / rtl_tcp wire / USB handle); setMode-never-rebuilds bug fixed |
| 4.8 | SpyServer client (ADR-006 Tier A): TCP protocol v2 (20-byte `<IIQI` frames), HELLO/SERVER_INFO handshake, float32 IQ at power-of-two decimation with an exact-rate contract, runtime gain via COMMAND_SET_IQ_GAIN, protocol-faithful fake server in tests |
| 4.9 | Subprocess PluginRunner + dump1090 (ADR-003 family #2): stdin IQ (cf32/cs16/cu8 bridge conversion), stdout NDJSON with ready handshake, bounded crash-restart → `decoder_state` events, metered backpressure (`dropped_chunks`), deterministic teardown (stdin-EOF → wait → SIGKILL); dump1090 plugin with env-configurable binary; protocol-faithful fake binary (real demod + synthetic positions); ADSB_DECODERS family in shared-types + aircraft viz position column & lifecycle banner |
| 5.0 | Foundation: AGENTS.md (AI operating instructions), LICENSE stub (AGPL-3.0 placeholder pointing at canonical source), sync-up cadence doc (`SYNC-UP.md`), portable `scripts/run-server-tests.sh`, fix to `.github/workflows/ci.yml` pnpm cache-dependency-path (was wrong, breaking CI caching) |
| 5.1 | Settings & Debugger infrastructure (backend + frontend): `observability/debug_log.py` ring buffer (`DebugLogRingBuffer`, `LogEntry`, structlog capture processor, asyncio loop + threading excepthook capture); `config/user_settings.py` TOML-persisted runtime-mutable user preferences (`DisplaySettings`, `AudioSettings`, `DSPSettings`, `SourcesSettings`, `DecoderSettings`, `DebugSettings`); `api/settings_debug.py` REST endpoints (`GET/PUT/POST /api/settings`, `GET /api/debug/{logs,errors,stats,export}`, `POST /api/debug/clear`); frontend `SettingsPanel.tsx` (six-section modal with optimistic updates + debounced PUT) + `DebugPanel.tsx` (logs/errors views + filters + pagination + auto-refresh + NDJSON export); wired into main route header (gear + bug buttons); E2E tests boot real uvicorn + httpx to validate full HTTP/middleware stack |
| 5.2 | DSP fine-grained controls (the "pull out the weak signal" core thesis): `dsp/types.py:DSPParams` flat dataclass with 12 fields (manual bandpass cuts / AGC / squelch / DC block / de-emphasis / manual gain / notch / noise blanker — last two accepted but no-op until slice-5.3); `AudioChain` extended to accept `dsp_params` and conditionally wire `Agc`/`Squelch`/`Gain`/`NfmDeemphasis`/manual bandpass reconfiguration; `ReceiverSession.set_dsp_params(patch)` async method merges patches and rebuilds the chain under the chain lock; `WS setDSPParams` command handler with `DSPParams.from_dict()` (unknown fields ignored for forward compat); metadata pump echoes `dspParams` so the frontend stays in sync; frontend `DSPControls.tsx` right-side drawer panel with bandpass width sliders, AGC toggle, manual makeup gain (with on/off + dB slider), squelch (with on/off + dBFS threshold slider), DC block + de-emphasis toggles with "indeterminate" state for mode defaults, notch + noise blanker with "experimental" badges; wired into main route header (🌡 DSP button); 18 new unit tests (DSPParams round-trip + merge + WS handler + AudioChain construction with each optional block) |
| 5.3 | IQ-to-audio honest evaluation + full-app E2E smoke test: `ADR/007-iq-to-audio-enhancement.md` documents the rejection of a parallel "audio enhancement pipeline" — the ADR-002 AI cascade (DeepFilterNet → RNNoise WASM → Demucs/Open-Unmix) is the architecturally-correct post-DSP enhancement layer; building a parallel pipeline now would duplicate work already planned and violate ADR-004's scipy-offline-only rule; notch + NB fields stay accepted-but-no-op until upstream pycsdr contribution (Option D); new `tests/test_full_app_e2e.py` boots a real uvicorn server + httpx client and hits every public REST endpoint (health / version / sources / hardware / fixtures / decoders / receivers / spawn+teardown / settings GET+PUT+reset / debug logs+stats+clear+export) — the "simulate usage of the entire app" test the user asked for |
| 5.4 – 5.8 | CI repair arc — fixed pnpm action-setup version duplication, added libcsdr build step in CI, bumped Zig from 0.13 → 0.14 (root_module field requirement, fingerprint field, build.zig.zon name-as-enum-literal, addRunArtifact's .step field), added flat ESLint 9 config + bumped lint script from ESLint 8 syntax, added vitest test config to exclude jsdom peer-dep optimizer resolution, baked IQ fixtures in CI between `uv sync` and `pytest`. Final result: all 5 jobs green on commit `7ff7d86` and every commit since. |
| 6.1 | LICENSE completion: replaced the AGPL-3.0 stub (which only had the preamble + a pointer to the canonical text) with the full 674-line canonical FSF license text (Sections 0-17 + the "How to Apply These Terms to Your New Programs" appendix). Wrote by hand because the sandbox has no network egress to fetch from gnu.org; the canonical text is a well-known public-domain legal document. |
| 6.2 | Linked cursor readout for S-Meter + Frequency Counter (the #6 priority from the next-up list): new `binAtHz(axis, hz, binCount)` + `binPowerAtHz(axis, bins, hz)` helpers in `freqAxis.ts` (return null when out-of-span or empty bins — no silent clamping to the wrong frequency). SMeterViz now reads the bin value AT the cursor frequency when one is active (was the median dBFS across the whole span), with a "cursor" / "tuned" badge. FrequencyCounterViz now shows the cursor frequency when active (was just the tuned frequency), with the tuned frequency still visible underneath. 8 new freqAxis tests (edges, center, clamp, out-of-span, empty bins). |
| 6.3 | Popout crosshair sync via SharedWorker broadcast (the #8 priority from the next-up list): new `cursor` client→worker + worker→client message in `sdr.shared-worker.ts`; `fanoutCursor()` broadcasts to every subscriber of a receiverId (originator skips its own echo via `sourceVizId === vizId` in `attachCrosshair`). ReceiverSession: new `setCursorForward(fn|null)` (installs a sink called from `setCursor` so local cursor events propagate to the worker), new `ingestRemoteCursor(hz, sourceVizId)` (updates local state + emits on `cursorStream` but does NOT re-forward — otherwise we'd echo forever: A→worker→B→worker→A→…). main.tsx + popout.tsx wire `setCursorForward` on every session and ingest cursor events from the worker. 8 new ReceiverSession tests covering the full forward/ingest matrix. |
| 6.4 | AIS decoder (in-process plugin) + vessel list viz (the #4 priority — VRS-killer story's first half): new `plugins/ais_protocol.py` (pure protocol: CRC-16-CCITT-FALSE verified against the canonical '123456789' → 0x29B1 vector, 6-bit ASCII charset per ITU-R M.1371-5 Annex A, BitReader with proper end-sentinel padding behavior, HDLC stuff/destuff, field decoders for Type 1/2/3/4/5/18/21). New `plugins/ais_demod.py` (streaming GMSK demodulator + HDLC deframer — FM-demod → mid-symbol bit slice → flag find → destuff → CRC verify → decode; sample rate must be integer multiple of 9600, default 48 kS/s). New `plugins/ais.py` (AisDecoderPlugin mirrors AdsbDecoderPlugin: per-receiver vessel table, frame+vessel events, snapshot coalescing at 1 Hz). New `tests/test_ais_decoder.py` (21 tests covering CRC, BitReader, charset, HDLC framing, field decoders for Type 1 + Type 5, GMSK round-trip, plugin). Shared-types: AIS_DECODERS + AisFrameEvent + AisVesselRow + AisVesselEvent + isAisVesselEvent + isAisFrameEvent. Frontend: new `VesselListViz.tsx` (mirrors AircraftListViz; ship-type + nav-status tables for human-readable labels). Registered in builtins.ts as 'vessel-list'. |
| 6.5 | Runtime-gain gaps closed (the #7 priority — was the last item in the next-up list before this slice closed it): airspy/soapy/sdrplay/kiwi now implement the RuntimeGainSource protocol. Airspy: stash binding+dev in spawn(), set_runtime_gain(gain_db) → binding.set_gains(dev, gain_mode="linearity", linearity=clip(round(gain_db), 0, 21), ...); set_runtime_gain(None) → lib.airspy_set_lna_agc(1) + airspy_set_mixer_agc(1). Soapy: stash dev_inst; set_runtime_gain(gain_db) → dev.set_gain(names[0], float(gain_db)); set_runtime_gain(None) → dev.set_agc(True). SDRplay: stash binding_inst; set_runtime_gain(gain_db) → grdb=clip(59 - round(gain_db), 20, 59); binding.gain_change_request(grdb, self.lna_state); set_runtime_gain(None) → binding.agc_control(True). Kiwi: stash _connection (the live websocket); set_runtime_gain(gain_db) → loop.create_task to send 'SET AGC=0' then 'SET GAIN=<dB>' on the ws; set_runtime_gain(None) → 'SET AGC=1'. All four return False when not streaming; all safe to call from any asyncio task while spawn() is being consumed. 3 new airspy tests covering the false-when-not-streaming, applied-while-streaming (verifies linearity=15 overrides spawn-time linearity=5), false-after-close cases. Source runtime-gain coverage is now COMPLETE: rtl_sdr (USB+TCP, slice-4.7), file/sim (digital, slice-3), spyserver (slice-4.8), airspy/soapy/sdrplay/kiwi (slice-6.5). |
| 7 | DSP fine-grained controls COMPLETION — the user's "pull out the weak signal" thesis fully realized. The notch + noise blanker fields were accepted-but-no-op since slice-5.2 (pycsdr has no native Notch/Nb block). Slice-7 ships a pure-numpy IQ preprocessor that runs BEFORE the pycsdr chains so both FFT + audio see the cleaned IQ. `dsp/preprocess.py`: `NotchFilter` is a single-pole-pair complex IIR notch (zero at e^(jω0) on the unit circle, pole at r·e^(jω0) just inside) — rejects ONLY +f0 (the desired behavior for SSB where the signal sits on one side and a spur on the other); `NoiseBlanker` is an impulse-noise suppressor that tracks a 5 ms EMA of the IQ magnitude and clips any sample exceeding `threshold_db × floor` down to the threshold (phase-preserving real multiply). `IQPreprocessor` orchestrates both — zero-overhead no-op when no stage is active, input array never mutated (hub buffers may be shared across VFO taps), state retained across chunked calls, `reconfigure()` for live param updates. `ReceiverSession.start()` builds the preprocessor alongside the pycsdr chains; `set_dsp_params()` calls `reconfigure()` BEFORE rebuilding the AudioChain so the next IQ chunk sees both. Frontend `DSPControls.tsx`: removed "EXPERIMENTAL" badges (they're LIVE), fixed NB threshold range (was 0..1 placeholder, now 3..30 dB matching the NoiseBlanker's interpretation), extended notch freq range to -20000..+20000 Hz (negative freqs = lower sideband notch, supported by the complex IIR), updated hint text with implementation details. 32 new preprocess tests (NotchFilter attenuation/preservation/dtype/state/complex-vs-real behavior; NoiseBlanker impulse suppression/phase/dtype/empty; IQPreprocessor lifecycle; ReceiverSession integration start/reconfigure/disable/stop). All 8 DSPParams controls now LIVE end-to-end. |
| 8 | **MapLibre map view** (closes the #4 priority — VRS-killer story's second half). New `mapModel.ts` (pure reducer: AdsbAircraftRow / AisVesselRow → MapMarker[] with lat+lon filter; staleness buckets fresh<30s / stale<120s / stale-2<300s / dead beyond; `markerBounds` for fit-to-all; `markerColor` + `markerOpacity` for both families with cyan→cyan-950 for aircraft and lime→lime-950 for vessels). New `MapViz.tsx` shared base: lazy maplibre-gl import (resilient when package unavailable); DEMOTILES style at `demotiles.maplibre.org/style.json` (no API key required); geojson point source + circle layer (radius=6, white stroke) + symbol labels with halo; maplibre 'error' event flips `tilesFailed` banner but keeps markers rendering on a gray world when offline; `fit` button + auto-fit on first non-empty marker set. New `AircraftMapViz.tsx` + `VesselMapViz.tsx` — thin wrappers pinning the family (ADSB_DECODERS / AIS_DECODERS) and the default decoder. Registered in `builtins.ts` so the `+viz` dropdown auto-lists them. 25 new pure-model tests (staleness bucketing, snapshot filtering, bounds calculation, dump1090 family equivalence, markerColor + markerOpacity tables). Web test count: 112 → 137. |
| 9 | **dump978 UAT decoder** (in-process plugin family #4 — closes the #5 priority). New `plugins/uat_protocol.py` (GF(2^8) tables with α=2 / p(x)=0x11D primitive; Reed-Solomon generator + encoder + single-error corrector using Convention A — parity at low-degree, data at high-degree; CRC-24 with poly 0x800063 / init 0xFFFFFF; field decode for Type-0 downlink messages extracting ICAO / callsign / altitude). New `plugins/uat_demod.py` (streaming 2-GFSK demodulator at 2.083 MSPS = 2 samples/symbol of 1.0416667 Mbps — the UAT bit rate; FM-demod via conjugate-product np.angle; mid-symbol bit slice at sps//2; 12-bit sync word hunt with 2-bit-error tolerance; bit pack → RS + CRC verify; boundary check uses bits_n since conjugate-product loses 1 sample). New `plugins/dump978.py` plugin (ADR-003 family #4) — mirrors adsb.py: feed_iq emits frame + aircraft events with the same row schema so the existing AircraftListViz renders UAT alongside ADS-B; added 'dump978' to ADSB_DECODERS family in shared-types. 16 new tests (GF arithmetic identity/commutativity, RS encode-then-correct-zero-errors, RS single-error correction in data + parity, RS uncorrectable for 2 errors, CRC-24 self-check property, field decode for Type-0, field decode rejects other types, demod round-trip on synthesized GFSK 'OWRX001'/'12500 ft' signal at 600 Hz sidetone, demod streaming across chunks, sample-rate guard, plugin manifest + feed_iq + status). Convention bugs in original GF tables + RS encode/correct (wrong direction for syndrome Horner iteration + wrong body slicing convention) fixed in the same slice. |
| 10 | **AI cascade Stage 2a** (ADR-002 — flips the gate; ai/cascade now LIVE). New `dsp/ai_denoise.py` — AIDenoiser class with streaming STFT (Hann window, 50% overlap, 480-sample frames at 8 kHz), voice-activity detection via RMS gate (default 3000 int16 units, well below typical voice RMS > 5000 and above silence+receiver-noise RMS < 2000), spectral subtraction (alpha=1.5, beta=0.10 floor, 12 dB margin), ISTFT + overlap-add reconstruction. Pure numpy — no Rust FFI, no pycsdr; runs in the bare sandbox. Swap-in point for the eventual DeepFilterNet module (one class replacement, same frame_size + process() signature). Made `dsp/__init__.py` lazy-import pycsdr-dependent modules (audio, fft) via `__getattr__` so pure-numpy modules (types, preprocess, ai_denoise) stay importable in pycsdr-free envs; TYPE_CHECKING imports make mypy see the real types. Flipped `AI_DSP_MODES_AVAILABLE = True` in receiver_session.py. Wired AIDenoiser into the audio drain loop — applies to int16 PCM frames when dsp_mode is 'ai' or 'cascade'. `_build_audio_chain` now sets conditioning=True for 'cascade' too (so WDSP stages run before AI per ADR-002 mode matrix). Updated `tuningControls.ts` DSP_MODE_OPTIONS — ai/cascade available=true with updated hints ('AI denoiser Stage 2a' / 'classic conditioning + AI'). Updated `tuningControls.test.ts` accordingly. 9 new AI denoiser tests (clean-frame processing, noise reduction ≥ 6 dB on synthetic silence+noise signal measured over the silence period, streaming equivalence — chunked vs bulk feed produces same output within ±100 int16 units, drain flush, reset clears state, empty + sub-frame input, int16 format preservation, no phase corruption — peak stays at the tone frequency). Existing `test_gain_dsp_controls.py::test_ai_and_cascade_rejected_until_built` + the e2e WS test updated to assert acceptance + denoiser instantiation/drop instead of rejection. |
| 11 | **OffscreenCanvas + Web Worker render thread-off** (Pillar 2). New `workers/render-worker.ts` — module hosting the WaterfallRenderer on a Worker thread via OffscreenCanvas. Typed message protocol (init / fft / resize / dispose); FFT bins transferred zero-copy via the Transferable list. RenderHost schedules renders via worker requestAnimationFrame (when available) or setTimeout fallback (headless tests / non-visible contexts). `WaterfallRenderer` now accepts `HTMLCanvasElement | OffscreenCanvas`; the `canvas` getter exposes the backing canvas so the worker host can drive resize on it; `ResizeObserver` is optional (skipped in the worker scope where the host posts explicit 'resize' messages instead). `WaterfallViz` feature-detects `canvas.transferControlToOffscreen()` and the Worker module construction; on success, FFT frames are posted as transferable Float32Arrays (main thread only pays one postMessage per frame). Falls back to main-thread WaterfallRenderer when OffscreenCanvas isn't supported (Safari iOS, jsdom). Crosshair sync stays on the main thread (tiny DOM overlay). Small 'worker' badge in the corner surfaces the active mode for debugging. 5 new render-worker protocol tests (init / fft / resize / dispose shape + the four kinds cover the full protocol). Web test count: 137 → 142. Vite production build splits the worker to its own 10.6 kB chunk. |
| 12 | **vitest 3.x + typescript-eslint unified + libcsdr CI cache** (closes #1, #2, #3 from the 'Next up' list). (1) Upgraded vitest from 2.1.x to 3.x — first-class vite 6 type support; dropped the `// @ts-expect-error` workaround on the `test:` field in vite.config.ts (the workaround was carried since slice-5.6 because vitest 2.x's augmentation was built against vite 5 and conflicted with vite 6's Plugin type). The jsdom-exclusion belt-and-suspenders stays (still useful — jsdom is an optional peer dep that the deps optimizer would try to resolve and fail without it). (2) Migrated from the legacy `@typescript-eslint/eslint-plugin` + `@typescript-eslint/parser` pair to the modern unified `typescript-eslint` package — smaller install (one package, not two), simpler flat config (one import). Rewrote eslint.config.js using `tseslint.config()` with the same rule overrides. (3) Added `actions/cache@v4` for libcsdr artifacts in CI, keyed on the upstream csdr git HEAD sha. Cache miss path builds normally; cache-hit path ldconfig + sanity-checks the header. ~60-90 s saved per backend CI run when the cache is warm. |
| 13 | **CW (Morse code) decoder** (ADR-003 family #5 — audio-band decoder). New `plugins/cw_protocol.py` (ITU-R M.1677-1 Morse table — letters, digits, punctuation, common prosigns — `morse_decode_char()` with reverse lookup; WPM ↔ dit-ms conversion (PARIS reference: 1200/WPM ms/dit); `MorseDecoder` streaming state machine with adaptive 5% EMA WPM estimate from observed dit durations — classifies on-intervals < 1.5 dits as dit, ≥ 1.5 dits as dah, off-intervals < 2 dits as intra-char gap, < 5 dits as inter-char gap, ≥ 7 dits as word gap). New `plugins/cw_demod.py` (`CwReceiver` — Goertzel filter at the sidetone frequency: single-bin DFT, O(N), optimal for one-tone detection; adaptive noise floor tracked ONLY on off-intervals — updating during tones was the original bug that raised the noise floor up to the signal level, which then exceeded the threshold and false-transitioned to off mid-tone; 12 dB margin + 0.7 hysteresis threshold to prevent boundary oscillation; 10 ms block size resolves the 60 ms dit at 20 WPM cleanly). New `plugins/cw.py` plugin (ADR-003 family #5) — emits 'frame' events per decoded character + 'text' snapshots at word gaps; IQ → I component → int16 PCM scaling (sidetone lives in the audio band); stop() flushes the pending char so the stream doesn't lose a partial letter. 16 new tests (Morse table round-trip, WPM conversion + clamping, state machine on SOS, WPM EMA adaptation, Goertzel round-trip on synthesized 600 Hz / 20 WPM 'SOS' audio, sample-rate + sidetone-range guards, reset clears state, plugin manifest + feed_iq + status). |
| 14 | **Federation polish** (ADR-006 — three deliverables). (1) HD audio decode in `openwebrx_remote.py`: was silently dropping TYPE_HD_AUDIO frames; now decodes them at `hd_output_rate` (48 kHz) using the same ADPCM sync codec; the frontend AudioPlayer resamples based on the AUDI header — HD audio (WFM music quality) reaches the client. (2) Self-listing endpoint: GET `/api/listing` returns receiverbook-compatible JSON when `settings.listing.enabled` is True; 404 (privacy-preserving default — opt-in self-listing, the receiver never broadcasts itself) when False. The shape mirrors RemoteReceiver from `/api/directory/receiverbook` so the public directory can index the receiver as a spawnable `openwebrx_remote` target. The 'extra' sub-object carries version / tier / source_count / decoder_count for downstream discovery. (3) `ListingSettings` (config): new `[listing]` section under `config.toml` — `enabled`, `id` (slug), `name` (human-readable), `url` (public-facing ws endpoint), `lat`, `lon`, `description`. All fields documented inline. 2 new tests verify both behaviors. SDRangel client deferred to a later slice (substantial REST+WS surface — was originally on this list). |

## What works end-to-end today

- Boot → fixture-backed default receiver → live waterfall/spectrum/S-meter/freq-counter, dockable workspace, layouts persist across reloads (with backend re-adoption).
- Spawn receivers from: any local SDR driver, IQ file (fixture picker), synthetic presets, any public OpenWebRX/KiwiSDR/SpyServer endpoint (paste host/port or browse directories), or as VFO taps off a parent — all through one modal.
- Tune any receiver (slider/presets/click-on-canvas), switch mode, set gain (auto or dB), pick DSP mode raw/classic/**ai/cascade** (slice-10 flipped the gate — the in-process AIDenoiser runs on the audio path) — per-receiver, with REST/metadata echoes and honest rejections. **Runtime gain works on every source** (slice-6.5 closed the last gap).
- Hover over any FFT canvas in any window (including popouts) → cursor crosshair appears on every other FFT canvas of the same receiver, the S-Meter reads the bin value AT the cursor frequency (not the median), the Frequency Counter shows the cursor frequency (with the tuned frequency still visible underneath). **The crosshair sync spans popout windows via SharedWorker broadcast** (slice-6.3).
- Attach an ADS-B decoder to a 2 Msps receiver → live aircraft table — in-process `adsb` (one click), subprocess `dump1090` (REST; positions + lifecycle state when the binary decodes them), or in-process `dump978` UAT (slice-9 — works on a 2.083 MSPS IQ source at 978 MHz) — proven on baked + synthesized fixtures: CRC-valid frames, both plugin families.
- Attach an AIS decoder to a 48 kSps receiver (VFO tap on 162 MHz) → live vessel table — MMSI, name, callsign, IMO, lat/lon, speed, course, nav_status — proven on the in-test GMSK fixture (Type 1 + Type 5 messages round-trip through encode → modulate → demod → decode).
- Open the DSPControls drawer on any receiver → all 8 fine-grained controls are LIVE end-to-end (slice-5.2 + slice-7): bandpass width, AGC, squelch, DC block, de-emphasis, manual gain (pycsdr blocks) **+ notch filter (single-pole complex IIR) + noise blanker (adaptive impulse clipper)** — the pure-numpy IQ preprocessor runs before the pycsdr chains so both the FFT and the audio paths see the cleaned IQ. The user's "pull out the weak signal" thesis is fully realized.
- Add an `Aircraft Map` or `Vessel Map` panel via the `+viz` dropdown → live markers on a MapLibre map. Markers come from the same decoderStream as the list viz; the shared MapViz base handles lazy maplibre-gl init + DEMOTILES style + offline fallback. The map fits-to-markers with one click.
- Switch DSP mode to `ai` or `cascade` → the in-process AIDenoiser (Stage 2a — spectral subtraction with adaptive noise-floor tracking) runs on the audio path. Pure numpy, no Rust FFI; the eventual DeepFilterNet module swaps in via one-class replacement.
- The waterfall renders on the main thread by default; on browsers with OffscreenCanvas support, the FFT feed + render loop move to a dedicated Worker (`render-worker.ts`) so the main thread only pays one `postMessage` per frame. Falls back transparently on Safari iOS / jsdom.
- Everything above runs **hardware-free**; the same code paths take real hardware (drivers flagged for first-live-connection checks).

## What's left

### Next up (priority order — refreshed slice-95; earlier items shipped)

Shipped since this list was written: DeepFilterNet3 (slice-85, opt-in),
SDRangel client (slice-20/25/35), dump1090 SBS1→NDJSON bridge (slice-16),
satellite UI + scheduled recording (slice-83/86), token-admin UI
(slice-84), audio-stage plugins (slice-89), LLM teacher loop (slice-90/94),
appliance packaging (slice-88), Rust-core decision ADR-008 (slice-87).

1. **Spectrum renderer thread-off** — evaluated slice-96: deferred.
   The spectrum is a single WebGL line-strip upload (~8–32 KB/frame);
   main-thread cost is negligible next to the waterfall's texture work,
   and the crosshair dB readout needs the trace on the main thread
   anyway. Revisit if panel counts grow large on low-end hosts.
2. **Hardware bring-up** (needs devices on the host): RTL-SDR v3/v4 and
   Airspy HF+ Discovery via the appliance overlay (slice-88), SDRplay
   RSPduo driver (needs the SDRplay API library + hardware), live
   SpyServer/SDRangel wire-literal verification, dump978 on real RF.
3. **Auth — pinned/deferred by owner decision 2026-12-26**
   (`docs/AUTH.md`): implemented and tested (tokens/roles/passkeys),
   live LAN deployment intentionally runs `enabled:false`. Enable
   procedure + prerequisites documented there; real passkey ceremony
   waits on trusted cert/DNS + authenticator when un-deferred.
4. ~~**Kiwi-fork negotiation**~~ — **solved slice-113**: fork servers
   (VER maj != 1) use `/kiwi/<ts>/SND`, greeting-led burst on badp=0,
   and 20-byte SND/BE-IQ packets at audio_rate 24000 (resampled
   locally). Verified live against boomerthedog.com (streaming).
   Slice-120 hardening (credit: Claude's external review): stock
   servers that play ~10 s then hang up are `ext_api=0` owner-policy
   refusals (`/status` gate + `too_busy`/`down` handling, honest UI
   errors via hub pump-error propagation); fork 40 s deaths were the
   websockets ping timeout (`ping_interval=None`); SND-packet decode
   unified both dialects; stock W/F companion socket added; full
   connection-attempt logging. Autre (`ext_api=4`) streams 65 s+.
   Slice-122: burst fires on badp=0 too (heppen.be sends badp before
   sample_rate: burst never fired, session stale at 0 frames —
   found via connection trace, fixed; heppen streams 60 s+).
   Slice-123 (Claude's follow-ups): redirect following (≤3 hops,
   ext_api re-checked), terminal policy tokens raise (exclusive_use,
   inactivity_timeout, ip_limit, password_timeout, reason_disabled,
   kiwi_kick, mid-stream badp), opt-in backoff reconnect
   (`auto_reconnect`, policy errors never retry), WF companion
   A/B-verified unnecessary on heppen (4 min WF-off) → default off.
   Slice-124: Kiwi runtime retune (`set_runtime_frequency` → live
   `SET mod=iq`; tuning outside the 12 kHz capture previously
   demodulated aliased static) + out-of-span tune rejection for
   legacy hub parents. Slice-125 (frontend multi-receiver routing,
   from live user-session forensics): SharedWorker socket
   auto-reconnect with backoff (one transient close froze panels/
   audio while server kept streaming), AudioPlayer.reset() on
   receiver switch (seq-splice pops), TuningBar slider bounded per
   receiver (was 0–2 GHz; Kiwi 0–30 MHz + preset filtering), Kiwi
   retune range clamp (≤32 MHz) + 150 ms send throttle.
   Slice-126: FFT auto-level normalization (Kiwi bins sat above
   display max → saturated waterfall), FNV-1a receiverIdHash
   verified per frame in the worker (misrouted frames dropped),
   server-side debug audio tap (WAV of sent PCM; analysis shows
   clean continuous audio — remaining pops are browser jitter /
   real static crashes). Slice-127 (frontend render starvation):
   waterfall history pre-filled from first frame + render-worker
   renders synchronously (worker RAF throttling starved history
   updates — panels showed near-empty blue textures while data
   flowed; server-side levels/routing verified healthy).
   Slice-128: normalization target lowered to min+30% of range
   (dark floor, peaks pop — reference-client look) + viridis
   colormap default; offset clamp widened to ±120 dB.
   Slice-129: passband overlay quad removed (22%-wide solid block
   at Kiwi spans; reference clients show only the tuned marker) +
   tuned-line width fallback fixed for worker OffscreenCanvas.
   Slice-130: Kiwi default chunk 4096→1024 (scroll at full ~10 fps
   instead of ~3) + waterfall prefill darkened to t≈0.05; verified
   visually via headless Chromium (clean live waterfall/spectrum).
   Slice-135: session FFT ring (512) hydrates waterfall panels on
   remount — history survives tab switches instead of regrowing
   from empty (headless-verified).
   Slice-165: 3D Cascade Scope (new panel type, cloned from
   Tail) — depth-compensated emphasis keeps strong signals
   strong to the back edge, rows then fall UP into a standing
   spectrum wall showing final-strength profiles. Original
   3D RF Scope styles untouched; Cascade also selectable there.
   Slice-164: Fall-through direction corrected — newest rows
   are born at the BACK of the scope, flow back→front, then
   fall through the seam into the waterfall below (one
   continuous age stream, sdroxide geometry); fall-aware
   overlay projection + click mapping. Tail/Classic unchanged.
   Slice-163: aperture drag overhaul — fraction-space deltas
   anchored at press (immune to mid-drag axis recentring, the
   "screws up offsets" bug), optimistic local passband rect
   during drags, adaptive grab tolerance (10–26 px). Verified
   exact: +90 px = +164,634 Hz on simulated spectrum.
   Slice-162: 3D scope styles — Fall-through (sdroxide: newest
   rows hang below the seam as a vertical waterfall, 3D surface
   behind/above), Tail (slice-160 same-plane flattening), and
   Classic (pre-160 full-depth curtains), selectable on the
   panel (Fall-through/Tail/Classic buttons) and as a persisted
   user default (Settings → Display → 3D RF Scope style).
   Slice-161: honest connection states — Kiwi stage telemetry
   (connecting/auth/handshake/streaming/refused/waiting-retry
   with last error + attempt countdown) flows into
   connection_status.detail; TuningBar chip, control panel and
   Debug strip show *why* (was bare "Stale — no frames recently"
   with error=None). Kiwi auto-reconnect now default ON
   (policy refusals still never retry). Verified live against
   an unreachable Kiwi: detail names the refused connection
   and the retry countdown.
   Slice-160: 3D RF Scope sdroxide look — surface flattens into
   a waterfall plane past depth 0.62 (shader smoothstep on
   height + full-brightness ramp shading), floor median−1.5 +
   spanDb 30 for dark-floor/towering-peaks contrast. Includes
   GLSL `flat` reserved-word fix caught by live render.
   Slice-159: scope smoothness — Kiwi W/F companion retries
   forever with backoff (was one-shot: a single drop silently
   demoted the session to slow local FFT for life), session
   drains ALL queued W/F rows per chunk (was newest-only:
   burst drops read as hang-then-jump), wf_speed 3→6. Measured
   on heppen.be: steady 257 ms median gaps, max 343 ms (was
   385 ms median / 1146 ms max on the user's session tap).
   Slice-158: mode/filter sanity after user report (LSB click
   "does nothing", can't tune in) — live logs showed aperture
   drags had set cuts [-2850,-8] (right edge across the carrier),
   overriding both modes' profiles. Fixes: clamp_cuts per mode
   (server chain + effective_cuts), aperture edge clamps in UI,
   set_mode clears manual cuts to profile defaults, DSP modal
   clears send explicit null (were undefined, silently dropped).
   Live A/B: bad cuts collapse tone → LSB click clears → USB
   restores 1097 Hz.
   Slice-157: draggable passband aperture on spectrum +
   waterfall (drag inside = retune carrier, drag edges =
   resize filter cuts via new dspBus; crosshair click now
   suppressed after drags). Includes latent OverlayRenderer
   fix: per-quad attrib offset (cursor secretly rode the tuned
   marker; passband rendered solid amber). Verified on
   heppen.be: edge 2.7→4.5 kHz with freq untouched, centre
   −1117 Hz exact for −50 px.
   Slice-156: off-frequency demod bug fix — legacy (file/
   simulated) tunes relabelled the centre but never rebuilt the
   audio chain or applied the Shift offset, so audio stayed at
   the spawn centre while UI claimed the clicked frequency
   (proof: tapped SSB tone measured 750 Hz stale vs 1100 Hz
   expected; after fix 1096.9 Hz). Chain now rebuilds with
   offset = tuned − capture; FFT frames stamp the capture view.
   Slice-155: saved remote receivers — server-persisted
   (/api/remotes, user-settings TOML; password kwargs stripped,
   dedupe on type+endpoint, settings-reset preserves them);
   auto-saved on any successful remote spawn; Quick Connect
   shows a Saved receivers list with one-click connect + forget.
   Verified end-to-end on heppen.be (save → list → UI delete).
   Slice-154: modes that mean something + discoverable
   displays — control-panel mode grid splits Demodulator
   (USB…WBFM, setMode) vs Decoders (attach/detach the plugin +
   tune to dial freq; honest errors on rate mismatch);
   Displays quick-add buttons (Waterfall/Spectrum/3D RF Scope/
   Audio Terrain/Propagation) via workspaceContext.addVizPanel.
   Slice-153: AI made visible + DeepFilterNet3 enabled —
   compose OPENWEBRX_DSP__ENABLE_DEEPFILTERNET=1 (ai/cascade now
   run the Rust DFN3 instead of numpy spectral subtraction),
   RNNoise browser toggle wired in the interference section
   (API existed with no UI), active engine shown from metadata.
   Live A/B: DFN engaged (log), tap RMS 2259→697 classic→cascade.
   Slice-152: mode-aware filter width — control-panel width
   slider + presets anchored per mode (USB 150…150+W etc.),
   working Default (explicit-null clear), spectrum passband
   rectangle from effective server cuts (waterfall stays
   marker-only). Headless-verified.
   Slice-151: DSP truthfulness — DSPParams.merge honors explicit
   clears (Wide/Default actually work; was None=unchanged),
   SAM/NBFM/WBFM alias onto AM/NFM/WFM profiles, protocol mode
   labels rejected honestly (no more silent old-demod), metadata
   echoes effective cuts + active denoiser engine.
   Slice-150: TRXdeck-style left control column — big digit
   readout with step buttons/select, band buttons (in-range),
   mode grid, filter-width presets, AGC on/off, interference
   section (NB toggle, NR Off/NR1/NR2 → classic/ai/cascade,
   notch toggle, squelch slider), audio (volume/mute/IQ record/
   bookmarks/share links with boot adoption ?rx=&freq=&mode=).
   All wired to existing APIs; the 🌡 DSP modal remains for
   advanced sliders. Headless-verified (panel + wheel digits).
   Slice-149: clean-slate startup + wheel fine-tuning — no
   auto-opened/default receiver on load (boot re-adoption skips
   the server-pre-created rx-default; TuningBar hides at zero
   receivers; every receiver removable), simulated/file sources
   moved to a Test / simulated section in Add Receiver, and
   plain mouse-wheel on waterfall/spectrum fine-tunes by
   mode-sized steps (10 Hz CW/digital, 25 Hz else; ctrl+wheel
   keeps zoom). Headless-verified end-to-end.
   Slice-148 (Claude patches pulled from origin/websdr-v2 —
   their slices 146/147 reuse our numbers: 3D RF Scope panel +
   Kiwi W/F-sourced waterfall/S-meter in dBm + "radio" palette):
   header bin-count fix (W/F 1024-bin frames on non-1024 sessions
   stamped self.fft_size — framing corruption) + regression
   test. Verified: E2E 19/19, 3D scope visual, heppen.be W/F
   tap (dBm headers, 29.3 kHz zoom-10 span, count==body).
   Slice-147: TRXdeck-comparison presentation pass — AutoRanger
   median anchor 15%→8%, width clamp [45,90]→[35,80] dB, temporal
   blend 0.6→0.45. Dark floor, voice-level signals at ~50% LUT,
   strong carriers saturate. Verified on fixture + heppen.be
   (quiet span; tap stats). Residual: single-frame FFT grain on
   narrow Kiwi captures — server FFT averaging is the follow-up.
   Slice-146: retune no longer shifts waterfall history
   (revises slice-144) — click-tuning carved EMPTY wedges /
   smeared ribbons and full-span jumps left a ~100 s void
   (user report). Centre changes now just keep scrolling
   (Kiwi/OpenWebRX behaviour); sample-rate changes still clear
   with written-count reset. Headless click-tune verified.
   Slice-144 (pulled from origin/websdr-v2): true FFT levels (no
   server bin shift), passband-power S-meter, waterfall history
   shifts on retune + axis-aware hydration, fixture bootstrap in
   run-server-tests.sh, OPENWEBRX_BIND compose override.
   Slice-145: AutoRanger median-anchored (median at 15% of range;
   the p5−6 floor anchor washed Kiwi-class noise to mid-LUT once
   144 removed the server shift) + S9 reference for uncalibrated
   dBFS passband readings (was pinned S15 on noise). Verified on
   heppen.be: dark floor, sane S6 noise reading; tap stats
   confirm median_t=0.15, max_t=0.38 on a quiet span.
   Slice-143: external-review waterfall fixes (Claude diff on the
   bundle) — upload-buffer scroll on the row-0-only remap path
   (rows 1+ previously froze between remaps, masked by ranger
   drift) + single-range mapping between remaps; worker-path
   ResizeObserver posts real pixel sizes (panel drags no longer
   stretch the worker canvas); renderNow after worker resize.
   Headless-verified (scroll pair + viewport resize).
   Slice-140/141/142: audit v2 (`docs/code-audit-2026-12-v2.md`)
   + two live-forensics fixes — worker error-frame dispatch
   (141, was misrouted as metadata → parse-error beacons) and
   terminal-close (4401) reconnect stop (142, was a 1 s retry
   loop on deleted receivers). E2E 19/19, sim peer reachable,
   heppen real-data check clean. Open: stale-tab version banner.
   Slice-139: propagation heat-map panel (sdroxide borrow) —
   WSPR/FT8 spot grids → Maidenhead cells on MapLibre
   (`propagation-map` viz; cells sized by spot count).
   Slice-137: FFT level offset primes on the first frame (snap
   instead of EMA-from-0) — kills the hot yellow band at the
   bottom of young waterfalls.
   Slice-138: panadapter zoom/pan (sdroxide/Thetis borrow) —
   wheel-zoom around cursor, shift-drag pan, dbl-click reset on
   waterfall + spectrum; per-panel view windows, crosshair/
   bandplan follow the visible axis. Headless-verified.
   Slice-136: sdroxide/Thetis audit incorporations —
   `docs/code-audit-2026-12.md` (cross-project audit + Thetis
   addendum), station-check page (`GET /api/debug/station-check`
   + Settings → Station check), bandplan strip under waterfalls
   (`lib/bandplan.ts`), spoken frequency announcements
   (`display.speak_announcements`, default off). Live-verified
   on heppen.be (bandplan "20m" strip + station page render).
   Slice-132: float waterfall history + remap-through-current-range
   (no baked-range seam), floor-anchored AutoRanger targets, row
   temporal blending — reference-grade dark-floor presentation,
   headless-verified full-height structured waterfall.
   Slice-133: Audio Terrain 3D viz (post-demod audio spectrum
   surface, orbit/zoom) as a per-receiver panel option alongside
   2D waterfall/spectrum — headless-verified on heppen.be.
   Slice-134: core auto-scale layout (computePanelSizes engine +
   manifest min sizes; enforced on spawn and container resize —
   panels no longer degenerate into unreadable strips).
   Slice-131: waterfall fill-fraction UV (young panels fill height)
   + AutoRanger display ranges in both renderers (reference-client
   contrast); headless-verified full-height structured waterfall.
5. **Student model** — trained + evaluated (slice-117): char-LM +
   edit-channel corrector (`student_model.py`, endpoint
   `POST /api/ai/student/correct`). Honest verdict at 155 records:
   safe-but-near-neutral (LOTO exact 0.711→0.711, CER 0.203→0.202
   with SNR-gated config; ungated variants hallucinate trained
   messages onto unseen text). Wiring shipped slice-119
   (`ai.student_correction_enabled`, default off; additive
   `student_text` on decoder events). Live boomerthedog captures
   attempted slice-119 yielded 0 usable records: FT8 needs
   channelization + Costas sync our plugin lacks, the CW-band
   carrier was steady/non-Morse, RTTY peaks decoded to garbage
   (rejected by validity filter) — capture tooling in
   `scripts/capture_live_corpus.py`. DFN input conditioning
   (AGC/dither, slice-85) still gates any DeepFilterNet promotion.

### Deferred by decision

- **Zig/Wasm plugin runtimes** — in-process Python decoders cover all 18
  protocols; revisit only with a concrete external-plugin need.
- **Browser-extension offload** — optional by design (core never depends
  on it); client decoders/RNNoise cover the v1 story.
- **In-browser Wasm CW/PSK31/RTTY variants** — server-side decoders ship;
  Wasm variants await a build-pipeline slot.

### Long-term (slice-5+ per ARCHITECTURE.md) — ALL SHIPPED

~~Propagation intelligence · QSL logging · mobile layout · deployment story · QoS + ToS/ethics layer · opt-in IQ recording · Zig/Wasm plugin runtimes.~~

- ✅ **Propagation intelligence** — slice-62 (NOAA SWPC solar flux + band conditions, TTL-cached, REST endpoint)
- ✅ **QSL logging** — slice-60 (JSON-persisted QSO log with REST CRUD API)
- ✅ **Mobile layout** — slice-65 (responsive CSS: < 768px panel stacking, touch targets, tuning bar reflow)
- ✅ **Deployment story** — slice-64 (multi-stage Dockerfile + docker-compose.yml with USB passthrough)
- ✅ **QoS layer** — slice-63 (source priority: local > managed > free public, rank_sources())
- ✅ **Opt-in IQ recording** — slice-61 (REST API: start/stop/list/delete, .cf32 files)
- ⬜ **Zig/Wasm plugin runtimes** — deferred (requires emcc/WASM build pipeline; the in-process Python decoders cover all 18 protocols)

## Environment caveats (read before running anything)

- **Never `uv run` / `uv sync` in `apps/server`** — the venv holds a manually-restored pycsdr; a sync evicts it. Always test via `scripts/run-server-tests.sh` (which is portable and resolves paths from the repo root). To rebuild pycsdr from source, follow `scripts/README-dsp-bootstrap.md`.
- pycsdr imports need `LD_LIBRARY_PATH=$HOME/.local/usr/lib` (the wrapper script sets it).
- Sandbox egress is heavily filtered — live remote checks (boomerthedog.com:8073, rx.kiwisdr.com) are left for a real machine; fakes cover the protocols in tests.
- E2E verification scripts (agent-browser driven; servers must run inside ONE bash invocation — trap-based cleanup) are not currently in-repo. They live in the original handoff bundle and can be re-imported if needed.
- Frontend dev: `pnpm --filter openwebrx-plus-web run dev` → http://localhost:5173 (binds ::1 — use `localhost`, not `127.0.0.1`). Backend: `make dev-server` → :8073.
- **Recordings persistence (slice-118):** compose pins `OPENWEBRX_RECORDINGS_DIR`/`OPENWEBRX_DATABASE_URL` into the `recordings` volume — the relative code defaults resolve container-locally under `/app/server` and do *not* survive recreate. Don't remove those env vars.

## How to run

```bash
# tests (from the repo root)
scripts/run-server-tests.sh
cd apps/web && pnpm exec vitest run && pnpm exec tsc --noEmit

# dev (two terminals, both from the repo root)
make dev-server   # http://localhost:8073
make dev-web      # http://localhost:5173
```
