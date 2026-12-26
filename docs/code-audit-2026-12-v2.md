# Code audit v2 — OpenWebRX+ (2026-12-26, post slices 136–139)

Follow-up to `docs/code-audit-2026-12.md`. Scope: re-audit of THIS
codebase after the sdroxide/Thetis incorporation slices (136
station-check/bandplan/spoken, 137 FFT prime, 138 zoom/pan, 139
propagation heat-map), with fresh pattern sweeps, live E2E,
simulated peer loopback, one sparing real-data check (heppen.be),
and flight-recorder forensics. Two real bugs found and fixed
(F1/F2); both were visible only through live/client telemetry —
the test suites were green throughout, which is itself a finding
about where our blind spots live (worker/main-thread glue).

## 1. Evidence (fresh counts)

| Metric | v1 audit (slice-136) | Now |
|---|---|---|
| Non-test LOC (py+ts+tsx) | 45,566 | 46,557 |
| Server tests | 883+1 skip | 885+1 skip (full run) |
| Web tests | 340 (32 files) | 358 (36 files) |
| `except Exception` sites | 60 | 61 (+1 station-check advisory, noqa'd + commented) |
| Bare `pass` except bodies | 6 | 7 — all specific-exception guards (`StopAsyncIteration`, `QueueEmpty`, `WebSocketDisconnect` ×3, link read-close, defaults-overlay noqa) — reviewed, legitimate |
| TODO/FIXME/XXX | 0 | 0 |
| shell=True/os.system/eval | 0 | 0 (argv-list `create_subprocess_exec` only) |
| Live E2E harness | 19/19 | 19/19 (re-run tonight) |
| Simulated peer | loopback verified | discovery probe reachable (main→peer OWDX1), peer health ok |
| Real remote | heppen streaming | heppen single connection: streaming, prime-fix visually confirmed, deleted after |

## 2. Findings

### F1 [Fixed slice-141] Server error frames misrouted as metadata
The SharedWorker forwarded ANY non-decoder JSON text frame as
`metadata`. Server `{"type":"error",...}` frames (invalid JSON,
bad command, receiver-not-found) therefore hit main.tsx's metadata
case, which dereferenced `env.source.type` and beaconed
`[main] failed to parse metadata TypeError...` per frame.
**Fix:** worker dispatches `type==='error'` as its own fanout;
main logs `[rx …] server error: <message>`; defensive `env.source`
guards in main + popout metadata cases.

### F2 [Fixed slice-142] Terminal-close reconnect loop (1 s forever)
A tab subscribed to a deleted receiver gets server
`RECEIVER_NOT_FOUND` + close **4401** every retry. `ws.onopen`
reset the backoff counter, so the slice-125 auto-reconnect looped
at ~1 s intervals indefinitely, beacoming a warning per cycle.
**Fix:** 4401 treated as terminal in the worker — no reconnect;
explicit resubscribe revives. (Transient codes keep the
1 s→10 s backoff.)

### F3 [Open — UX] Long-lived tabs run stale JS across redeploys
Hashed assets protect new loads only; an open tab (and its
SharedWorker) keeps the old bundle indefinitely, which is how
F1/F2 stayed live after their fixes deployed. Cheap mitigation
queued: poll `/api/version` (plus a build stamp) from main.tsx
and banner "new version available — reload" on mismatch.

### F4 [Info] Double-click view-reset also click-tunes
Byproduct of two click events firing before dblclick (slice-138).
Documented in panel tooltips; harmless.

### F5 [Info] Per-panel view windows (v1) do not sync
Zooming one panel does not zoom its sibling spectrum/waterfall.
Session-level shared view is the natural follow-up if wanted.

### F6 [Info] Heat-map populates only with decodable spots
FT8 live decode still needs Costas sync (known blocker,
slice-121) and WSPR v1 lacks FEC/SNR. The pipeline is complete;
data density follows those decoder upgrades.

## 3. Borrow roadmap — status after tonight

| Item | Status |
|---|---|
| Station-check page | ✅ slice-136 |
| Bandplan strip | ✅ slice-136 |
| Spoken announcements | ✅ slice-136 |
| Panadapter zoom/pan | ✅ slice-138 |
| Propagation heat-map | ✅ slice-139 (data-limited, F6) |
| WDSP-NR2 / SpecBleach | Queued: sdroxide carries them as in-crate Rust (`nr2`, `sbnr::SpecBleachNr`) — port via our ai-rust cdylib + eval harness; GPL notices required |
| Scanner | Deferred: capture-centre sweeps are expensive under hub ownership on remote captures; needs a local-capture-only design |
| Awards/LoTW upload | Deferred: LoTW requires TQSL signing; DXCC entity tables are a data project |
| sdroxide-proto backend | Product decision (TX/mode depth); clean-room client possible from public proto types |
| Turnstile+lockout auth | With auth un-pin (docs/AUTH.md) |
| TCI listener (Thetis) | Future plugin in SpyServer-listener family |
| Diversity combiner (Thetis) | Future hub-tap stage |

## 4. Verdict

No new architectural faults. The two bugs found were both in
worker↔main glue — exactly the layer the headless visual harness
and flight recorder exist to cover, and both were in fact caught
by them (beacon forensics), not by unit tests. Recommendation:
keep the Docker gates + headless harness mandatory per slice;
treat worker-lifecycle paths (reconnect/terminal/subscribe) as
the highest-risk surface for the next audit round.
