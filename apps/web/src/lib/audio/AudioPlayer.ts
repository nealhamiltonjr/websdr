/** AudioPlayer — plays back PCM audio frames received from the SharedWorker
 *  via the Web Audio API.
 *
 *  Strategy: maintain a schedule of upcoming AudioBufferSourceNodes, each
 *  holding one PCM frame. Schedule them back-to-back starting at the next
 *  available time. If we fall behind (listener's clock > scheduled end time),
 *  drop frames to catch up.
 *
 *  Slice-24 (2026-08-28): added optional client-side RNNoise denoise via
 *  AudioWorklet. When `enableClientDenoise()` is called and the WASM is
 *  available (loader from slice-19), the AudioPlayer registers the worklet
 *  at `/worklets/rnnoise-processor.js` and inserts an AudioWorkletNode
 *  between the BufferSourceNodes and the GainNode. The worklet buffers
 *  128-sample render quanta into 480-sample frames for RNNoise, then
 *  drains its output ring back to 128-sample quanta. Initial latency
 *  is ~10 ms (one frame at 48 kHz). When the WASM is not deployed, the
 *  method returns false and audio continues through the direct path.
 */

import { createSignal, onCleanup } from 'solid-js';
import { reportClientEvent } from '../debugBeacon';
import { loadRNNoiseModule } from '../denoise/RNNoiseLoader';

/** URL of the worklet processor. Vite serves public/ verbatim under the
 *  configured base, so prefix with BASE_URL (dev "/" → /worklets/...,
 *  prod "/app/" → /app/worklets/...). */
const RNNOISE_WORKLET_URL = `${import.meta.env.BASE_URL}worklets/rnnoise-processor.js`;

export type JitterProfile = 'lan' | 'internet' | 'lowbandwidth';

export interface AudioPlayerStats {
  gaps: number;
  underruns: number;
  jitterMs: number;
  targetLeadMs: number;
  profile: JitterProfile;
}

export interface AudioPlayerOptions {
  /** Called when Opus decode is unavailable/fails so the app can ask the
   *  server to fall back to PCM (slice-74). */
  onCodecUnavailable?: () => void;
}

export interface AudioPlayer {
  /** Whether audio is currently muted. UI binding. */
  readonly muted: () => boolean;
  /** Current master volume (0..1). UI binding. */
  readonly volume: () => number;
  /** Whether client-side denoise (RNNoise WASM) is active. UI binding. */
  readonly clientDenoiseEnabled: () => boolean;
  /** Enable audio output. Must be called from a user gesture (browser autoplay policy). */
  enable: () => Promise<void>;
  /** Disable audio output. */
  disable: () => void;
  /** Toggle mute state. */
  toggleMute: () => void;
  /** Set master volume (0..1). */
  setVolume: (v: number) => void;
  /** Push a new PCM frame into the playback queue. No-op if disabled.
   *  `seq` (protocol v2) enables gap detection → resync + flight-recorder
   *  warning instead of a silent click/glitch. */
  enqueue: (samples: Int16Array, sampleRate: number, seq?: number) => void;
  /** Queue one Opus packet for WebCodecs decode. Returns false when decode
   *  is unavailable (caller should fall back to PCM on the server). */
  enqueueOpus: (packet: Uint8Array, sampleRate: number, seq?: number) => boolean;
  /** Drop queued audio + sequence state (receiver switch, slice-125). */
  reset: () => void;
  /** Set the adaptive jitter-buffer profile (persisted connection_profile). */
  setJitterProfile: (profile: JitterProfile) => void;
  /** Playback health counters for the flight recorder / stream stats. */
  getStats: () => AudioPlayerStats;
  /** Enable client-side RNNoise denoise. Loads the WASM module (slice-19
   *  loader), registers the worklet, inserts an AudioWorkletNode between
   *  source and gain. Returns false if the WASM isn't deployed (caller
   *  can show a UI hint). Idempotent — calling twice is a no-op. */
  enableClientDenoise: () => Promise<boolean>;
  /** Disable client-side denoise. Disconnects the worklet node, returns
   *  to the direct BufferSourceNode → GainNode path. Idempotent. */
  disableClientDenoise: () => void;
}

const JITTER_PROFILES: Record<JitterProfile, { base: number; max: number }> = {
  lan: { base: 0.04, max: 0.08 },
  internet: { base: 0.12, max: 0.3 },
  lowbandwidth: { base: 0.2, max: 0.5 },
};

export function createAudioPlayer(opts: AudioPlayerOptions = {}): AudioPlayer {
  const [muted, setMuted] = createSignal(true);
  const [volume, setVolume] = createSignal(0.5);
  const [clientDenoiseEnabled, setClientDenoiseEnabled] = createSignal(false);

  let ctx: AudioContext | null = null;
  let gainNode: GainNode | null = null;
  let denoiseNode: AudioWorkletNode | null = null;
  /** Where sources connect to. Either `gainNode` (direct path) or
   *  `denoiseNode` (worklet path, which itself connects to `gainNode`). */
  let sinkNode: AudioNode | null = null;
  let nextStartTime = 0;
  let lastSeq = -1;
  /** Scheduled-but-not-yet-played sources (slice-125 reset support). */
  const liveSources = new Set<AudioBufferSourceNode>();
  let workletRegistered = false;
  let jitterProfile: JitterProfile = 'lan';
  let jitterEmaMs = 0;
  let lastArrivalMs: number | null = null;
  let gapCount = 0;
  let underrunCount = 0;
  let opusDecoder: { decode: (c: unknown) => void; configure: (c: unknown) => void } | null = null;
  let opusFailed = false;

  function leadSeconds(): number {
    const p = JITTER_PROFILES[jitterProfile];
    return Math.min(p.max, Math.max(p.base, p.base + (jitterEmaMs / 1000) * 2));
  }

  /** Returns true when a sequence gap was detected (caller resyncs). */
  function noteSeq(seq?: number): boolean {
    if (seq === undefined) return false;
    if (lastSeq >= 0 && seq !== lastSeq + 1) {
      gapCount++;
      reportClientEvent('warning', 'audio', `audio seq gap: expected ${lastSeq + 1} got ${seq}`, {
        expected: lastSeq + 1,
        got: seq,
      });
      lastSeq = seq;
      nextStartTime = 0;
      return true;
    }
    lastSeq = seq;
    return false;
  }
  let workletRegistrationFailed = false;

  // Cleanup on scope disposal.
  onCleanup(() => {
    disable();
  });

  async function enable() {
    if (ctx) {
      // Already enabled — just unmute.
      setMuted(false);
      gainNode!.gain.value = volume();
      return;
    }
    // Browser autoplay policy: AudioContext must be created in response to
    // a user gesture. The TuningBar's audio toggle button calls this from a
    // click handler, so we're safe. `globalThis` resolves to `window` in
    // browsers (and to the node global in tests where we stubGlobal the
    // AudioContext constructor — avoids a `window is not defined` failure
    // in the node-environment vitest runs).
    const Ctor =
      globalThis.AudioContext ??
      (globalThis as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    ctx = new Ctor();
    gainNode = ctx.createGain();
    gainNode.gain.value = volume();
    gainNode.connect(ctx.destination);
    sinkNode = gainNode;
    nextStartTime = ctx.currentTime;
    setMuted(false);
    // If the context was created in a suspended state (browser policy),
    // resume it.
    if (ctx.state === 'suspended') {
      try {
        await ctx.resume();
      } catch (e) {
        console.warn('[AudioPlayer] could not resume AudioContext', e);
      }
    }
  }

  function disable() {
    if (denoiseNode) {
      try {
        denoiseNode.port.postMessage({ type: 'dispose' });
      } catch {
        // Best-effort — node may already be disconnected.
      }
      try {
        denoiseNode.disconnect();
      } catch {
        // Ignore.
      }
      denoiseNode = null;
      sinkNode = gainNode;
    }
    if (ctx) {
      ctx.close().catch(() => {});
      ctx = null;
      gainNode = null;
      sinkNode = null;
      nextStartTime = 0;
      lastSeq = -1;
      jitterEmaMs = 0;
      lastArrivalMs = null;
      gapCount = 0;
      underrunCount = 0;
      opusDecoder = null;
      opusFailed = false;
      workletRegistered = false;
      workletRegistrationFailed = false;
    }
    setMuted(true);
    setClientDenoiseEnabled(false);
  }

  function toggleMute() {
    if (muted()) {
      void enable();
    } else {
      setMuted(true);
      if (gainNode) gainNode.gain.value = 0;
    }
  }

  function setVol(v: number) {
    setVolume(v);
    if (gainNode && !muted()) gainNode.gain.value = v;
  }

  async function ensureWorkletRegistered(): Promise<boolean> {
    if (!ctx) return false;
    if (workletRegistered) return true;
    if (workletRegistrationFailed) return false;
    // Feature-detect AudioWorklet (Safari 16.x doesn't have it).
    if (typeof ctx.audioWorklet === 'undefined') {
      workletRegistrationFailed = true;
      return false;
    }
    try {
      await ctx.audioWorklet.addModule(RNNOISE_WORKLET_URL);
      workletRegistered = true;
      return true;
    } catch (e) {
      console.warn('[AudioPlayer] worklet registration failed', e);
      workletRegistrationFailed = true;
      return false;
    }
  }

  async function enableClientDenoise(): Promise<boolean> {
    if (clientDenoiseEnabled()) return true;
    if (!ctx || !gainNode) {
      // AudioContext not yet enabled — caller should call enable() first.
      return false;
    }
    // Slice-19 loader: probe for /pkg/rnnoise_wasm.js. If not deployed,
    // bail out gracefully (operator hasn't built the WASM yet).
    const mod = await loadRNNoiseModule();
    if (mod == null) {
      return false;
    }
    // Register the worklet (idempotent).
    const ok = await ensureWorkletRegistered();
    if (!ok) return false;
    // Create + insert the worklet node between source and gain.
    try {
      denoiseNode = new AudioWorkletNode(ctx, 'rnnoise-processor', {
        processorOptions: {
          frameSize: 480,
          rnnoisePath: `${import.meta.env.BASE_URL}pkg/rnnoise_wasm.js`,
        },
      });
      denoiseNode.connect(gainNode);
      sinkNode = denoiseNode;
      setClientDenoiseEnabled(true);
      return true;
    } catch (e) {
      console.warn('[AudioPlayer] AudioWorkletNode creation failed', e);
      try {
        denoiseNode?.disconnect();
      } catch {
        // Ignore.
      }
      denoiseNode = null;
      return false;
    }
  }

  function disableClientDenoise() {
    if (!denoiseNode) return;
    try {
      denoiseNode.port.postMessage({ type: 'dispose' });
    } catch {
      // Best-effort.
    }
    try {
      denoiseNode.disconnect();
    } catch {
      // Ignore.
    }
    denoiseNode = null;
    sinkNode = gainNode;
    setClientDenoiseEnabled(false);
  }

  function schedulePcm(f32: Float32Array<ArrayBuffer>, sampleRate: number): void {
    if (!ctx || !sinkNode) return;
    const buf = ctx.createBuffer(1 /* mono */, f32.length, sampleRate);
    buf.copyToChannel(f32, 0);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(sinkNode);
    liveSources.add(src);
    src.onended = () => liveSources.delete(src);
    // Schedule back-to-back with an adaptive lead (jitter buffer depth).
    // Behind schedule → count an underrun and re-prime after the lead.
    const now = ctx.currentTime;
    if (nextStartTime === 0) {
      nextStartTime = now + leadSeconds();
    } else if (nextStartTime < now) {
      if (nextStartTime < now - 0.05) underrunCount++;
      nextStartTime = now + leadSeconds();
    }
    src.start(nextStartTime);
    nextStartTime += buf.duration;
  }

  function enqueue(samples: Int16Array, sampleRate: number, seq?: number) {
    if (!ctx || !sinkNode || muted()) return;
    const gapped = noteSeq(seq);
    // Arrival jitter EMA (consecutive seq only; gaps reset the estimate).
    const nowMs = performance.now();
    if (!gapped && seq !== undefined && lastArrivalMs !== null) {
      const expectedMs = (samples.length / sampleRate) * 1000;
      const jitter = Math.abs(nowMs - lastArrivalMs - expectedMs);
      jitterEmaMs = jitterEmaMs * 0.9 + jitter * 0.1;
    }
    lastArrivalMs = nowMs;
    const f32 = new Float32Array(samples.length);
    for (let i = 0; i < samples.length; i++) {
      f32[i] = samples[i] / 32768;
    }
    schedulePcm(f32, sampleRate);
  }

  function enqueueOpus(packet: Uint8Array, sampleRate: number, seq?: number): boolean {
    if (!ctx || !sinkNode || muted()) return false;
    noteSeq(seq);
    if (opusFailed) return false;
    const g = globalThis as unknown as Record<string, unknown>;
    const DecoderCtor = g.AudioDecoder as
      | (new (init: { output: (d: unknown) => void; error: (e: unknown) => void }) => {
          configure: (c: unknown) => void;
          decode: (c: unknown) => void;
        })
      | undefined;
    const ChunkCtor = g.EncodedAudioChunk as
      | (new (init: { type: string; timestamp: number; data: Uint8Array }) => unknown)
      | undefined;
    if (typeof DecoderCtor !== 'function' || typeof ChunkCtor !== 'function') {
      opusFailed = true;
      opts.onCodecUnavailable?.();
      return false;
    }
    try {
      if (!opusDecoder) {
        opusDecoder = new DecoderCtor({
          output: (data: unknown) => {
            const d = data as {
              format: string | null;
              sampleRate: number;
              numberOfFrames: number;
              copyTo: (dest: unknown, o: { planeIndex: number; format: string }) => void;
              close: () => void;
            };
            try {
              const frames = d.numberOfFrames;
              const f32 = new Float32Array(frames);
              if (d.format === 'f32-planar') {
                d.copyTo(f32, { planeIndex: 0, format: 'f32-planar' });
              } else {
                const i16 = new Int16Array(frames);
                d.copyTo(i16, { planeIndex: 0, format: 's16-planar' });
                for (let i = 0; i < frames; i++) f32[i] = i16[i] / 32768;
              }
              schedulePcm(f32, d.sampleRate);
            } catch {
              // Format surprise — treat as codec unavailable (PCM fallback).
              opusFailed = true;
              opts.onCodecUnavailable?.();
            } finally {
              d.close();
            }
          },
          error: (e: unknown) => {
            reportClientEvent('error', 'opus', `AudioDecoder error: ${String(e)}`);
            opusFailed = true;
            opusDecoder = null;
            opts.onCodecUnavailable?.();
          },
        });
        opusDecoder.configure({ codec: 'opus', sampleRate, numberOfChannels: 1 });
      }
      opusDecoder.decode(
        new ChunkCtor({ type: 'opus', timestamp: (seq ?? 0) * 20000, data: packet }),
      );
      return true;
    } catch (e) {
      reportClientEvent('error', 'opus', `enqueueOpus failed: ${String(e)}`);
      opusFailed = true;
      opts.onCodecUnavailable?.();
      return false;
    }
  }

  function setJitterProfile(profile: JitterProfile): void {
    jitterProfile = profile;
    nextStartTime = 0; // re-prime at the new lead on the next frame
    lastArrivalMs = null;
  }

  /** Drop all scheduled audio + sequence state (slice-125).
   *
   *  Called when the ACTIVE receiver changes: without this, the old
   *  receiver's queued buffers play out under the new one and the
   *  sequence tracker gap-storms (expected N got M from the other
   *  receiver) — audible as splice pops. Telemetry counters
   *  (gaps/underruns) intentionally keep accumulating. */
  function reset(): void {
    for (const src of liveSources) {
      try {
        src.stop();
      } catch {
        /* already ended */
      }
    }
    liveSources.clear();
    lastSeq = -1;
    nextStartTime = 0;
    lastArrivalMs = null;
    jitterEmaMs = 0;
  }

  function getStats(): AudioPlayerStats {
    return {
      gaps: gapCount,
      underruns: underrunCount,
      jitterMs: Math.round(jitterEmaMs * 10) / 10,
      targetLeadMs: Math.round(leadSeconds() * 1000),
      profile: jitterProfile,
    };
  }

  return {
    muted,
    volume,
    clientDenoiseEnabled,
    enable,
    disable,
    toggleMute,
    setVolume: setVol,
    enqueue,
    enqueueOpus,
    reset,
    setJitterProfile,
    getStats,
    enableClientDenoise,
    disableClientDenoise,
  };
}
