# Streaming-core audit (slice-104, 2026-12-25)

Comprehensive audit of the current capture → hub → session → wire →
frontend streaming path, ahead of designing our own server-to-server
link protocol (`docs/owrx-link-design.md`). Findings are ordered by
impact. File references are to the tree at audit time.

## Architecture as built

```
capture devices                hub (per receiver)              session                wire (per WS subscriber)
┌──────────────────┐   ┌─────────────────────────┐   ┌──────────────────────┐   ┌────────────────────────┐
│ USB (rtl/airspy/ │   │ IqHub: ONE pump task    │   │ ReceiverSession      │   │ WRFO FFT v2 (seq+idx)  │
│  sdrplay/soapy)  │──▶│ source.spawn() → fan-out│──▶│ IQ preprocessor      │──▶│ AUDI audio v3 (Opus/   │
│ file / simulated │   │ to bounded queues       │   │ pycsdr FFT+audio     │   │  PCM, seq+idx)         │
│ rtl_tcp / spy    │   │ (drop-oldest, counted)  │   │ chains, AI denoise   │   │ metadata JSON 1 s tick │
│ kiwi (IQ spawn)  │   └─────────────────────────┘   │ decoder supervision  │   │ decoder events JSON    │
└──────────────────┘            ▲ VFO taps           └──────────────────────┘   └────────────────────────┘
┌──────────────────┐                    │
│ display sources  │   bypass hub:      │  decoder tasks tap hub.stream()
│ openwebrx_remote │ ───────────────────┘
│ sdrangel         │   repack remote FFT/audio frames only
└──────────────────┘
```

Key files: `sources/base.py` (Source/DisplayStreamSource protocols,
Remote*Frame types), `sources/wideband.py` (IqHub, VfoTapSource),
`sessions/receiver_session.py` (_run / _run_display), `api/ws.py`
(per-connection metadata pump), `dsp/` (pycsdr chains, preprocessor,
AI cascade), frontend `sessions/ReceiverSession.ts` (demux),
`lib/audio/AudioPlayer.ts` (jitter profiles slice-74).

## Strengths (keep)

1. **Single-pump hub.** `IqHub._pump` calls `source.spawn()` exactly
   once; subscribers (parent session, VFO taps, decoder tasks) share
   chunk objects via bounded drop-oldest queues. Multiple panels or
   decoders on one receiver never multiply upstream connections.
2. **Bounded everything.** Hub queues (32), WS broadcast queues,
   decoder pipes — slow consumers lose frames, never grow latency.
3. **Wire v2/v3 discipline.** FFT/audio frames carry sequence +
   sample-index + rates, so clients detect gaps and resync (slice-70);
   Opus audio has adaptive jitter profiles (slice-74).
4. **Connection honesty.** Slice-99 status (streaming/stale/error/idle
   + retained error text) surfaces dead streams instead of silent
   empty panes.
5. **Fake-first testing.** Every remote protocol has an in-repo fake
   speaking the real wire protocol (Kiwi, OpenWebRX, SpyServer,
   SDRangel, rtl_tcp) — CI never touches public servers.

## Findings

### F1 (critical, fixed slice-104) — SpyServer client was non-interoperable
Our client used guessed literals: 16-byte command headers (real: 8),
cmd numbering 1..7 (real: Hello=0/GetSetting=1/SetSetting=2/Ping=3),
an invented message set (SERVER_HELLO/SERVER_INFO/…, real:
DeviceInfo/ClientSync/Pong on stream 0, IQ msg ids 100–103 on stream
1), and an invented DeviceInfo layout. Against a real OpenSpyServer
0.2.11 simulator it died with "unrecognized protocol prefix" (its
mux expects cmd 0 + major-2 version at byte 11). The fake test server
mirrored our guesses, so the suite stayed green while the client
could not talk to any real SpyServer. Rewritten to the captured wire
format (OpenSpyServer docs/SPYSERVER_WIRE.md) and verified against
the real simulator at 768 kS/s and decimated 192 kS/s. *Lesson:
fakes must be periodically re-verified against a real implementation
— slice-104 adds the OpenSpyServer sim to the local harness for
exactly this.*

### F2 (high) — No shared capture for display remotes; duplicate connections are structural
Display sources (openwebrx_remote, sdrangel) bypass the hub: each
ReceiverSession opens its own upstream connection. Kiwi/OpenWebRX
servers enforce one connection per IP (Kiwi `badp=5` = "No multiple
connections from the same IP address" per jks-prv/kiwiclient), so two
receiver objects aimed at the same server cannibalise each other.
Slice-103 added a UI duplicate guard; the server still allows N
sessions to the same endpoint. The link protocol (design doc) fixes
this structurally: one connection per remote core, slices multiplexed.

### F3 (high) — No reconnect/resume anywhere
A dead stream is terminal: `_run`/`_run_display` log and exit;
`_stream_task` stays set (done), so even `start()` won't restart it;
status shows the retained error until the user deletes/recreates the
receiver. There is no backoff, no resume-from-cache, and no
auto-reconnect for any remote source kind. For our own core-to-core
link this is a design requirement (resume within server ring
buffer), not an afterthought.

### F4 (medium) — Hub carries bare chunks; no timestamps or per-subscriber gap signaling
Hub chunks are plain ndarrays. Sample indices exist only downstream
(session seq counters at pack time). Subscribers cannot detect loss
except via the aggregate `dropped_chunks` counter (not surfaced
per-subscriber in status), and nothing carries capture timestamps —
jitter estimation at the client is arrival-based only. OpenShannon's
block header (index + time_ns + epoch + lost-before + gap flag) is
the model to adopt at the hub/link boundary.

### F5 (medium) — No late-join cache
A new hub subscriber (VFO tap, decoder, reconnected client) starts
from live chunks only; waterfall history buffers start empty.
OpenSpyServer keeps `buffer_seconds` per client queue; our FFT
history could similarly seed late joiners. The link design includes
a server ring cache for exactly this.

### F6 (medium) — Stale UI receivers after server restart
Receiver tabs derive from persisted Dockview layout + localStorage.
After a container restart (in-memory sessions gone), the browser
re-adopts only backend-listed receivers, but layout groups for
deleted receiver IDs can linger as empty panels. Re-adoption should
prune IDs the backend no longer returns.

### F7 (low) — Capability negotiation is implicit
Sources hardcode rates/formats; mismatches surface as stream-time
RuntimeErrors with actionable text (good), but there is no
capability advertisement (supported rates/codecs/decimations) for a
client to negotiate against. The link protocol's Info/Hello exchange
addresses this.

### F8 (low, verified non-issue) — Session start is single-flight in practice
`ReceiverSession.start()` checks `_stream_task is not None` before
any await on both paths (display: immediate assignment; IQ: sync
chain builds + `hub.start()` whose body assigns the pump task before
ever suspending). Concurrent subscribes cannot double-spawn the
source in the current asyncio single-threaded model. Multiple
upstream connections traced in the field came from multiple
ReceiverSession objects (user spawns), not from panels — hence the
slice-103 endpoint guard. Keep this invariant documented; any future
await inserted before assignment reopens the race.

### F9 (info) — Security posture for a network-exposed core server
WS endpoints inherit token auth (slice-77); TLS is available
(slice-82, verified slice-92). A Pi-hosted instance exposed beyond
the LAN needs the link protocol's own auth (token in Hello over TLS)
plus per-IP limits — borrowing OpenSpyServer's budget/floor concepts
(design doc) rather than relying on perimeter assumptions.

## Simulation runbook (local, no public servers)

```bash
# 1) Fake KiwiSDR (protocol-faithful, connection-counting stats):
docker compose -f docker-compose.yml -f docker-compose.sim.yml up -d kiwi-sim
curl -s http://127.0.0.1:18074/__stats     # connections / max_concurrent / messages
# spawn via the app: source_type=kiwi host=kiwi-sim port=8073

# 2) Real OpenSpyServer simulator (SpyServer + OpenShannon protocols):
curl -L -o /tmp/oss.tar.gz https://github.com/isaacgerg/OpenSpyServer/raw/main/binaries/openspyserver-linux-x64.tar.gz
mkdir -p sim-bin && tar xzf /tmp/oss.tar.gz -C sim-bin --strip-components=1
docker compose -f docker-compose.yml -f docker-compose.sim.yml --profile spy up -d spy-sim
curl -s http://127.0.0.1:15555/            # status page
docker exec websdr-main-spy-sim-1 /oss/oss-cli 127.0.0.1 --rate 768000 --centre 7200000 --seconds 5
# spawn via the app: source_type=spyserver host=spy-sim port=5555 sample_rate=768000

# 3) Stop when done:
docker compose -f docker-compose.yml -f docker-compose.sim.yml --profile spy down
```

Verified 2026-12-25: kiwi-sim single connection + streaming
(569 FFT frames in 6 s window); spy-sim streaming via both oss-cli
(OpenShannon, 7.8 Mbit/s @ 768 kS/s sim) and our SpyServer client;
REST spawns against both show `connection.state=streaming`.
