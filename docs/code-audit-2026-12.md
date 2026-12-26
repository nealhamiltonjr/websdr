# Comprehensive code audit — OpenWebRX+ vs sdroxide (2026-12-26)

External-review-driven audit comparing this codebase (AGPL-3.0,
~45.6k LOC Python/TS non-test, 883 server + 340 web tests) with
[sdroxide](https://github.com/dividebysandwich/sdroxide) (GPL-3.0,
659k lines of Rust across 67 crates, cloned to
`/tmp/opencode/research/sdroxide` for this audit). Method: source
surveys, pattern greps (unwrap/except/TODO/subprocess), CI/test
inventories, license checks, and the live-probe evidence accumulated
in slices 113–135. Findings are labelled by severity; “borrow” items
are ordered by value/effort.

## 1. sdroxide in one page

- **Shape:** PowerSDR/Thetis-style transceiver. One binary, three run
  modes: native egui desktop, server serving the same UI to browsers
  as WebAssembly (`--server`, WS on :4950, `/radios` roster), and
  native-remote client against a server.
- **Layers:** `sdroxide-types` (domain types incl. wire structs) →
  `sdroxide-proto` (postcard+version-byte WS protocol, wasm-safe) →
  `sdroxide-dsp` (48 kHz frame DSP: demod, AGC, NB, diversity,
  EQ, 5 NR engines) → `sdroxide-radio` (device abstraction) →
  `sdroxide-ui` (egui, wgpu panadapter) → `sdroxide-server/web`.
- **Devices:** native Rust drivers (RTL-SDR, RX-888, Pluto, Airspy,
  HydraSDR, SDRplay, Perseus, ELAD, Lime, HackRF, Fobos) + SoapySDR,
  OpenHPSDR P1/P2, Flex SmartSDR, Icom LAN, TCI, CAT.
- **Modes (~40+ built in):** FT8/FT4/FT2, JS8, PSK31 family, RTTY,
  Olivia/Contestia/THOR/DominoEX/MT63/MFSK/FSQ, WSPR (TX+RX),
  PI4, MSK144, JT65/JT9/FST4/Q65, FSK441, Hellschreiber, SSTV, RIFP,
  WEFAX, ADS-B, VDL2, ACARS, HFDL, DRM, NRSC5; TX chains (PTT, drive/
  ALC, CW keyer, RF-paint) since it is a transceiver.
- **Operator systems:** persistent logbook + awards (DXCC/WAS/WAZ/
  grid), LoTW/eQSL/ClubLog upload, DX-cluster/POTA/SOTA/PSKReporter
  spotting, Winlink (B2F + Mercury/Data2G ARQ), CW skimmer + DeepCW
  neural decoder, propagation heat-map globe, scanner (FFT range
  sweep), spoken announcements (local neural TTS), MIDI control,
  T/R relay sequencing, station-check page + welcome tour.
- **Tests:** 6,675 `#[test]`s (dsp 579, radio 541, ui 1108 inline);
  release/reproducible-build CI workflows.
- **Risk smells:** 3,318 `unwrap()` + 2,249 `expect()` (concentrated
  in UI/app code; dsp+radio core = 166), 480 `unsafe{}` blocks
  (mostly FFI/HID/GPU per file survey), 369 panic!/todo!/unimplemented!
  sites. No clippy-deny config found. Test coverage is nonetheless
  deep where it matters (DSP/protocol cores).

## 2. Dimension-by-dimension

| Dimension | OpenWebRX+ (ours) | sdroxide | Edge |
|---|---|---|---|
| Product shape | Multi-user browser WebSDR server; many users/slices per capture | Single-operator transceiver; server = 1 client per radio | Us (multi-user) / them (operator depth) |
| DSP core | C++ libcsdr via pycsdr; Python orchestration (ADR-008 measured) | Native Rust DSP, 48 kHz frame design | Them (performance ceiling, TX-grade chains) |
| NR/AI | DFN3 (opt-in, measured gates) + RNNoise-WASM + spectral subtraction; audio-stage plugin slot; LLM teacher + trained student | 5 engines (RNNoise, DFN3/tract, libspecbleach, WDSP NR2, spectral), fixed set | Them (breadth) / Us (learning loop) |
| Modes | 18 decoder plugins (in-process + subprocess) | ~40+ built-in incl. TX-capable weak-signal family | Them, decisively |
| Sources | 13 backends incl. federation clients (Kiwi stock+fork, SpyServer, SDRangel, OWRX-Link) | ~15 device backends incl. native drivers + rig protocols | Them (devices) / Us (federation) |
| Server protocol | OWRX-Link (multi-slice IQ, codecs, resume, discovery) + SpyServer-compat listener + binary WS v2/v3 with seq/index | Postcard proto (Hello negotiation), UI-state sync, WASM client | Different jobs; ours is IQ-sharing, theirs is UI-state |
| Frontend | SolidJS + WebGL2 workers, dockable multi-receiver workspace, persistent layouts | egui immediate-mode (native + WASM), single-radio tabs, wgpu panadapter w/ zoom-around-cursor + FIT auto-contrast | Them (rig ergonomics) / Us (workspace) |
| Auth/security | Implemented (tokens/invites/passkeys), pinned OFF by owner decision; hmac.compare_digest; signed-session server in sdroxide has turnstile+lockout design (see §4) | Sign-in gate: global one-at-a-time attempts + shared lockout; session cookies; secrets store | Them (deployed auth) — ours designed, deliberately dark |
| Robustness | 60 broad `except Exception` (mostly supervised boundaries), 0 TODO/FIXME, argv-list subprocess (no shell), constant-time token compare | unwrap-heavy UI layer; panic paths exist; strong core test counts | Mixed; ours cleaner at boundaries, theirs deeper in cores |
| Testing | 883 py + 340 web tests; fakes-not-mocks; headless-Chromium visual harness (slice-130+) | 6,675 Rust tests inline per crate | Them (volume) / Us (visual + live-wire verification) |
| Observability | Flight recorder (server+browser+worker beacons), per-connection traces, debug panel, audio tap | tracing logs; station-check page (borrowed slice-136) | Us (depth) / Them (onboarding UX) |
| Satellite/propagation | SGP4 pass prediction + scheduled Doppler recording; NOAA propagation data | wxsat weather-sat reception; propagation heat-map globe from decode paths | Different halves; heat-map is borrowable |
| Accessibility/control | Keyboard-first web UI; no TTS/MIDI | Local neural TTS announcements, screen-reader exposure, MIDI surfaces, rebindable keys | Them, decisively |
| License | AGPL-3.0-or-later | GPL-3.0 (+ per-vendor notices in `vendor/`) | Combinable with notices; clean-room still preferred |

## 3. Findings (severity-ordered)

1. **[Info] No architectural fault found in either.** Both pipelines
   (capture → DDC/decimate → demod/FFT → transport → render) match
   industry shape; differences are product-shape, not correctness.
2. **[Medium] Ours: frontend state fragmentation** was the recurring
   failure class in live use (slices 125–135): dead worker sockets,
   audio seq splicing, baked display ranges, history loss on
   remount. All fixed + regression-tested; the class is now covered
   by the headless visual harness. Residual risk: browser-cache
   staleness across deploys (hashed assets mitigate; index.html
   caching can still lag a deploy).
3. **[Medium] Ours: mode/device breadth vs sdroxide** is the largest
   capability gap (TX, weak-signal family, native drivers). Our
   leverage is the plugin engine + subprocess pattern — adding a
   mode is a plugin slice, not a rewrite.
4. **[Medium] sdroxide: unwrap density in UI/app layers** (3.3k
   sites) — most are startup/test paths, but UI-thread panics are
   the likely crash class; their dsp/radio cores (166 unwraps) are
   comparatively disciplined. Not directly actionable for us beyond
   reinforcing our boundary-supervision pattern.
5. **[Low] Ours: auth dark by decision** — when un-pinned, adopt
   sdroxide's turnstile+shared-lockout semantics (one attempt at a
   time server-wide; wrong guess locks everyone briefly). Our
   current per-request compare is fine for LAN tokens but lacks
   online-guessing friction for internet exposure.
6. **[Low] Ours: CI exists (.github/workflows/ci.yml: web+server
   jobs) but Docker gates remain the required local path** — keep
   both; sdroxide's reproducible-build workflow is a supply-chain
   nicety worth mirroring later (pinned base images already).
7. **[Info] DeepFilterNet parity:** both ship DFN3 (ours via
   deep-filter-rt + promotion gate from measurements; theirs via
   vendored tract build as one of five engines).

## 4. Borrow list (incorporate into ours)

Done in slice-136 (this audit's implementation slice):
- **Station-check page** (their Settings→General checklist pattern,
  adapted to our endpoints) — server-computed checks + Settings UI.
- **Bandplan strip** under the waterfall (their colour-coded
  allocation strip; ours: segment divs from the frame axis).
- **Spoken announcements** (browser SpeechSynthesis; frequency
  settle announcements; FT8-addressed follow-up needs a callsign
  setting).

Queued candidates (future slices, ordered):
- Panadapter zoom-around-cursor + drag-pan (frontend display-window
  crop over existing FFT frames; wheel zoom, drag pan, reset).
- FIT-style auto-contrast is already ours (AutoRanger, slices
  131–132); zoom completes the pair.
- WDSP-NR2 / libspecbleach as audio-stage plugins (Rust cdylib
  pattern like DFN; evaluate with scripts/eval_denoise.py gates).
- Propagation heat-map layer (decode-path midpoints on MapLibre)
  from our existing FT8/WSPR decodes + slice-62 propagation data.
- Scanner (FFT level over retune sweep; Kiwi retune exists).
- Awards/upload extension of the QSL log (DXCC/WAS tracking;
  LoTW/ClubLog uploads with env-stored credentials).
- sdroxide-proto backend spike (`sdroxide_remote` source): assess
  clean-room client against their public proto types as an
  optional engine — only if TX/mode depth becomes a goal (product
  decision, not assumed).
- Turnstile+lockout auth semantics when auth is un-pinned.

Rejected: wholesale recode (destroys multi-user hub/workspace/
OWRX-Link/AI-loop differentiators); vendoring sdroxide code
(GPL notices + maintenance drag vs. our plugin pattern); TX chain
(product decision requiring hardware/safety scope).

## 5. Addendum: Thetis (ramdor/Thetis, surveyed 2026-12-26)

C#/.NET Framework 4.8 + SharpDX (archived) PowerSDR-lineage
transceiver for Apache ANAN/HPSDR-class rigs; GPL with an additional
dual-licensing note. Archived Apr 2026, restarted Jul 2026 focused
on remote operation (TCI over WS/WSS, Opus audio, web client) —
directionally validating our Opus + link work. Borrowable:
WDSP-family NR2/NR3 + ANF algorithms (audio-stage plugin
candidates, same shortlist as sdroxide's NR ports), diversity
reception (dual-path combining — our hub taps could grow a
combiner stage), downloadable skin/themes ecosystem (our theming
tokens could adopt skin packs later), panadapter polish (zoom/
pan/auto-scale — largely converged by slices 131–132). A TCI
listener (third-party rig-control clients) is a candidate future
plugin in the same family as our SpyServer listener. TX-only
systems (PureSignal predistortion, two-receiver TX sequencing)
remain out of scope unless TX becomes a product goal.
