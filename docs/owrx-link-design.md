# OWRX-Link design — our own streaming/connection core (slice-104, Proposed)

> **Status update (slice-109):** v1 (slice-106), multi-DDC slices
> (slice-108), and quality/Rice/transform codecs + resume seeding
> (slice-109) are implemented and loopback-verified. M5
> (SpyServer-compatible listener, slice-110), link limits, and UDP
> discovery (slice-111) have shipped. Remaining proposed polish:
> QR pairing UX.

Design for the server-to-server link at the heart of the streaming
engine: a Pi/NUC at the antenna runs this app; the house instance
connects to it over **one** multiplexed connection and receives
multiple band slices, with caching, jitter control, and negotiated
processing placement. Third-party servers (KiwiSDR, stock OpenWebRX,
SpyServer, SDRangel) remain fallback adapters feeding the same
capture abstraction.

Status: **proposed**. Implementation is phased (see Migration);
nothing here is wired yet except the local simulation harness
(`docker-compose.sim.yml`, slice-104) and the corrected SpyServer
client that the compatibility listener will reuse.

## Inspiration (read, measured, clean-room)

| Source | What we take | Provenance |
| --- | --- | --- |
| **SpyServer** (stock Airspy server) | Minimal TCP command model (Hello/Get/Set/Ping), DeviceInfo+ClientSync push, decimation stages, FFT+IQ modes | Wire format per OpenSpyServer's clean-room capture (`docs/SPYSERVER_WIRE.md` in isaacgerg/OpenSpyServer, AGPL-3.0); our client verified against their simulator |
| **OpenShannon** (OpenSpyServer's own protocol) | Single-connection multiplexing, Hello/caps negotiation, epoch/State snapshots, 48-byte IQ block header (index, time_ns, epoch, step, noise floor, clipped, lost), quality-as-noise-floor-offset quantization (`floor:N`), Rice/transform codecs, Dropped gap signaling, 1 s Status telemetry, buffer_seconds client queues, floor control (first client owns the radio), per-IP budgets/limits, server health in Status | `docs/PROTOCOL.md` + headers in isaacgerg/OpenSpyServer (AGPL-3.0-only — we reimplement from the specification in our own words/code; no source copied) |
| **SDRconnect WebSocket API** (SDRplay) | JSON property get/set/notify control plane over WSS; typed streams (IQ/audio/spectrum); device enumeration; server runs headless on the device host (nRSP-ST) or PC | SDRplay WebSocket API page + specification PDF (sdrplay.com/websocket-api) |
| **Our own hub/wire formats** | Single-pump fan-out with bounded drop-oldest queues; seq+sample-index framing; Opus audio with adaptive jitter profiles; connection-status surface | `sources/wideband.py`, `sessions/receiver_session.py`, slice-70/74 |

Explicit non-goals: wire compatibility with SpyServer/OpenShannon/
SDRconnect as the *core* protocol (a SpyServer-compatible listener is
a later plugin, phase 5); shipping DSP/plugin code over the wire;
supporting third-party servers’ native protocols inside the link
(they remain adapters at the edge).

## Architecture

```
 antenna Pi/NUC (remote core)                     house instance (client)
 ┌─────────────────────────────┐                  ┌──────────────────────────────┐
 │ Capture (hub + ring cache)  │   OWRX-Link v1   │ owrx_link source backend     │
 │  device → protective IQ     │◀════════════════▶│  slices become VFO taps of a │
 │  (DC/notch/NB) → DDC+decim  │  one connection  │  remote hub (local IqHub     │
 │  FFT · demod:audiopath opt. │  slices muxed    │  semantics survive the link) │
 │  link server (auth/TLS)     │                  │  local chains: demod/audio/  │
 └─────────────────────────────┘                  │  AI exactly as local radios  │
                                                  └──────────────────────────────┘
 third-party servers (Kiwi/OpenWebRX/SpyServer/SDRangel/rtl_tcp)
        └─► existing adapters ─► same Capture abstraction (fallback ladder)
```

The capture abstraction is the existing `Source`/`IqHub` pair,
hardened with timestamps and cache (audit F4/F5). A remote core is a
hub whose pump is the link client; slices on the far side are VFO
taps whose `spawn()` is replaced by link subscriptions.

## Processing placement (negotiated, not baked into framing)

| Stage | Owner | Why |
| --- | --- | --- |
| DC offset, persistent notch, impulse blanker, anti-alias, DDC/decimation, FFT, overload telemetry | capture side | must precede clipping/aliasing/decimation loss |
| Demodulation, passband, audio AGC/squelch/EQ, AI denoise, audio-stage plugins | listening client (default) | operator preference; identical to local-radio experience |
| Demodulation + audio chain server-side | capture side (fallback mode) | when the link cannot carry decimated IQ; UI badges reduced local control |

Negotiation: Hello caps advertise placements; each slice subscription
carries a processing profile ID + parameters; State echoes the
*applied* profile. Plugins are referenced by ID — both ends run the
same codebase, so identical plugin implementations exist on each side
(same constraint as today’s in-process plugins). The UI must label
the placement honestly (“IQ slices — local DSP” vs “remote demod”).

## Wire format (v1 sketch)

TCP, little-endian, TLS optional-but-recommended:

```
frame := magic 'OW' | type u8 | flags u8 | payload_len u32 | payload
```
Unknown types/keys are ignored (forward growth, OpenShannon rule).

| Type | Dir | Payload |
| --- | --- | --- |
| Hello | C→S | text: `name=`, `proto_min=1`, `proto_max=1`, `caps=<hex>` |
| Info | S→C | text: `server=`, `device=`, `rates=`, `min_hz/max_hz`, `att_db=`, `buffer_seconds=`, `kind=`, `station/antenna/lat/lon` |
| State | S→C | text snapshot per (epoch, slice): `epoch=`, `slice=`, `centre_hz=`, `rate=`, `quality=`, `coding=`, `control=`, `processing=` |
| Set | C→S | text keys: `streaming=`, `centre_hz=`, `rate=`, `att_db=`, `quality=floor:N|bits:N`, `coding=`, slice ops `subscribe=<id>:<centre>:<bw>:<decim>`, `unsubscribe=<id>` |
| IqBlock | S→C | 48-byte header (below) + coded samples |
| FftBlock | S→C | epoch/slice header + float32 dB bins |
| AudioBlock | S→C | Opus/PCM frames for remote-demod slices |
| Dropped | S→C | binary: first_index u64, count u64, epoch u32, slice u16, cause u8 |
| Status | S→C | text, 1 s: `time_ns=`, `queue_ms=`, `queue_bytes=`, `queue_dropped=`, `radio_lost=`, `bits_per_sample=`, `stream_bps=`, `sent_bps=`, `cpu_temp_c=`, `wifi_dbm=`, `clock_synced=` |
| Notice | S→C | text: `level=info|warning|error`, `text=` (one sentence, UI-bound) |
| Ping/Pong | both | 8-byte timestamp echo (RTT + keepalive) |

IqBlock header (adapted from OpenShannon’s, fields we need):

```
0   u64  index        first sample index at this slice rate (loss-inclusive)
8   i64  time_ns      capture timestamp of first sample (server clock)
16  u32  epoch        settings snapshot this block belongs to
20  u16  slice_id     multiplexed slice (CapMultiDdc)
22  u16  samples      block sample count
24  f32  step         quantization step (decoded = int × step)
28  f32  noise_floor_db  band noise power re full scale
32  u32  clipped      samples at/above full scale in block
36  u32  lost_before  samples lost immediately before this block
40  u8   codec        1=samples(Rice) 2=transform 0=raw16/float
41  u8   flags        bit0 gap-before, bit1 lost-before
42  u8   transform_log2 (codec 2)
43  u8   reserved
```

Caps (negotiated bitmask): `Tlv`, `FftStream`, `MultiDdc`,
`Ping`, `TransformCodec`, `CacheResume`, `RemoteDemod`.

### Quality / coding (borrowed concepts, original implementation)

- `quality=floor:N`: quantize I/Q to a step N dB below the measured
  band noise floor (N=6 ⇒ ~0.09 dB floor rise — inaudible, ~5–7
  bits/sample on HF). `bits:N`: fixed step (16 = int16 equivalence).
- Codec 1 (samples): Rice-coded integers in 256-sample chunks.
- Codec 2 (transform): scaled-DFT pieces + Rice coding — strong
  carriers collapse into few bins; strictly better on HF, optional
  in v1 (`coding=auto` picks smaller).
- `coding=raw`: uncompressed int16/float32 passthrough for loopback
  and debugging.

### Multiplexing, floor control, cache

- One connection; slices addressed by `slice_id`. The server performs
  per-slice DDC+decimation; the client sees each slice as a tap.
- **Capture ownership:** the first link client controls capture-level
  tuning (center/rate/gain); later clients are listeners (their
  slice subscriptions still honored within the current capture span).
  Control passes to the longest-connected listener on disconnect
  (OpenShannon rule). Our own instances normally avoid contention by
  design (one link per endpoint identity — see Security).
- **Cache/resume:** server keeps `buffer_seconds` of per-slice stream;
  `Subscribe` may carry `resume_from=<epoch>:<index>`; gaps that
  expired come back as Dropped with cause. Late joiners receive the
  newest FFT history burst first.
- **Flow control:** per-slice byte credits; server queues up to
  `buffer_seconds` per client, then drops oldest with Dropped
  notices — never unbounded memory, never silent loss.

### Security & discovery

- Auth: pre-shared token presented in Hello (hashed comparison),
  required whenever the listener binds beyond loopback; TLS strongly
  recommended (same cert settings as slice-82). One active link per
  client identity (the badp=5 lesson): a second Hello with the same
  identity supersedes or is refused with a Notice — never silent
  cannibalisation.
- Optional per-IP budgets/rate limits (samples/day, max slices,
  retune rate) modeled on OpenSpyServer’s budget/floor modules.
- Discovery: mDNS `_owrx-link._tcp` on LAN + manual host:port +
  QR pairing payload (`host`, `port`, `name`, token hint). Public
  directory listing is out of scope for v1.

## Fallback ladder (client source selection)

1. `owrx_link` (IQ slices — full local DSP)
2. `owrx_link` display mode (remote demod — low bandwidth)
3. `openwebrx_remote` (stock OpenWebRX/+, display)
4. `kiwi` (IQ spawn, single-connection enforced)
5. `spyserver` (real protocol, slice-104)
6. `sdrangel`, `rtl_tcp`, local devices

The UI badges the negotiated mode per receiver (existing
connection-status surface): placement, effective rate, bitrate.

## Migration plan

| Phase |Deliverable | Gate |
|---|---|---|
| M1 | Hub hardening: per-chunk timestamps + sample indices at the hub boundary, per-subscriber drop counters, late-join FFT cache ring | unit tests; no behavior change for local sources |
| M2 | Link v1 codec-raw + samples(Rice), single slice, fake link server in tests | loopback test: frames + gap signaling exact |
| M3 | Multi-DDC slices + floor control + credits | two-container test: 3 slices, one connection (sim compose) |
| M4 | Adaptive quality (`floor:N`) + transform codec + resume/cache | bandwidth/loss measurements vs OpenSpyServer sim baseline |
| M5 | SpyServer-compatible listener plugin (reuse slice-104 client knowledge, reversed) | oss-cli + SDR# would connect; our client against it |
| M6 | Pairing/discovery polish, budgets, directory | security review pass |

## Testing strategy (no public servers)

- In-repo fakes for every protocol generation (exists for
  Kiwi/OpenWebRX/SpyServer/SDRangel/rtl_tcp; add link fake in M2).
- Real-implementation smoke: OpenSpyServer `--device sim` binary
  (slice-104 harness) for SpyServer compatibility; a second
  container of this app for link loopback.
- Public servers: at most one final smoke per protocol per release.
