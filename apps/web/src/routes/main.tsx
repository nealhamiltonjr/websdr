/** Main route — the Base Station UI. Hosts the WorkspaceManager + TuningBar +
 *  AudioPlayer + spawn-receiver button.
 *
 *  Slice-4.5: per-receiver tuning. The TuningBar edits the ACTIVE receiver
 *  (click a receiver tab to switch); every receiver keeps its own
 *  {frequency, mode} learned from metadata frames. Audio follows the active
 *  receiver too — no more simultaneous demodulated streams.
 *
 *  Slice-4.6: click-to-tune from any FFT canvas (waterfall/spectrum) — the
 *  clicked receiver becomes active and the TuningBar follows (tuneBus).
 *
 *  Slice-4.7: per-receiver gain + DSP mode — same pattern as frequency/mode:
 *  optimistic control send, confirming metadata echo, TuningBar knob bound
 *  to the active receiver.
 */

import { createEffect, createSignal, onMount, onCleanup, Show, For } from 'solid-js';
import { WorkspaceManager } from '../components/WorkspaceManager';
import { TuningBar } from '../components/TuningBar';
import { ControlPanel } from '../components/ControlPanel';
import { AddReceiverModal, type Section } from '../components/AddReceiverModal';
import { SettingsPanel } from '../components/SettingsPanel';
import { DebugPanel } from '../components/DebugPanel';
import { DSPControls } from '../components/DSPControls';
import { receiverRegistry, parseFFTFrame, parseAudioFrame } from '../sessions/ReceiverSession';
import { registerTuneHandler } from '../sessions/tuneBus';
import { registerDSPHandler } from '../sessions/dspBus';
import {
  initialTuningModel,
  applyMetadata,
  applyControl,
  setActive,
  dropReceiver,
  activeTuning,
  tabLabel,
  CONTROL_DEFAULTS,
} from '../sessions/receiverTuning';
import { createAudioPlayer } from '../lib/audio/AudioPlayer';
import { reportClientEvent } from '../lib/debugBeacon';
import type { ReceiverInfo } from '../lib/api';
import { connectionDotClass } from '../lib/connectionStatus';
import { userSettings } from '../lib/userSettingsStore';
import { formatHz } from '../lib/formatFreq';
import type { DSPMode, ReceiverMetadata, ReceiverMode } from '@openwebrx-plus/shared-types';

const SLICE_1_RECEIVER_ID = 'rx-default';
const TUNING_DEFAULTS = { ...CONTROL_DEFAULTS, frequency: 14_205_000, mode: 'USB' as const };

// SharedWorker bootstrap: spin up the worker, subscribe to the default
// receiver, and route worker messages into the ReceiverSession.
// Returns the worker port so callers can send control messages.
function useSharedWorker() {
  const [tuning, setTuning] = createSignal(initialTuningModel(SLICE_1_RECEIVER_ID, TUNING_DEFAULTS));
  let port: MessagePort | null = null;

  // Audio player — must be created in the SolidJS scope so it can use onCleanup.
  // If Opus decode is unavailable in this browser, ask the server to fall
  // back to PCM for the active session (slice-74).
  const audioPlayer = createAudioPlayer({
    onCodecUnavailable: () => {
      port?.postMessage({
        type: 'control',
        receiverId: tuning().activeId,
        command: 'setAudioCodec',
        value: 'pcm',
      });
    },
  });

  // Adaptive jitter profile + master volume from persisted settings
  // (slice-74/80; master_volume was previously stored but never applied).
  createEffect(() => {
    const audio = userSettings()?.audio;
    if (!audio) return;
    audioPlayer.setJitterProfile(audio.connection_profile);
    audioPlayer.setVolume(audio.master_volume);
  });

  // Slice-125: on active-receiver switch, flush the player's queue +
  // sequence state — otherwise the old receiver's audio plays out
  // under the new one and seq tracking gap-storms (audible pops).
  let prevActiveId: string | undefined;
  createEffect(() => {
    const id = tuning().activeId;
    if (prevActiveId !== undefined && prevActiveId !== id) {
      audioPlayer.reset();
    }
    prevActiveId = id;
  });

  // Slice-136: spoken frequency announcements on tuning settle
  // (sdroxide borrow; browser SpeechSynthesis, local only).
  let prevSpeakKey = '';
  createEffect(() => {
    const a = activeTuning(tuning());
    const key = `${a.frequency}:${a.mode}`;
    if (!prevSpeakKey) {
      prevSpeakKey = key;
      return;
    }
    if (prevSpeakKey === key) return;
    prevSpeakKey = key;
    if (!userSettings()?.display.speak_announcements) return;
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) return;
    const timer = setTimeout(() => {
      try {
        window.speechSynthesis.cancel();
        const u = new SpeechSynthesisUtterance(
          `${formatHz(a.frequency, userSettings()?.display.freq_display_unit ?? 'mhz')} ${a.mode}`,
        );
        u.rate = 1.05;
        window.speechSynthesis.speak(u);
      } catch {
        /* voice output is best-effort */
      }
    }, 900);
    onCleanup(() => clearTimeout(timer));
  });

  // Active receivers — slice-149: clean slate. Nothing is opened on
  // load (no auto-subscribed test/default radio); receivers appear
  // only when the user spawns one via the AddReceiverModal (the
  // simulated/file fixture lives in its Test section now). The
  // server still pre-creates rx-default idle for tests/dev; it is
  // adopted only if explicitly spawned/reused.
  const [receiverIds, setReceiverIds] = createSignal<string[]>([]);
  // Slice-99: polled receiver infos (source identity + connection health).
  const [receiverInfos, setReceiverInfos] = createSignal<ReceiverInfo[]>([]);
  // AddReceiverModal visibility + the section it opens on ('+vfo' tab
  // shortcuts jump straight to the VFO panel).
  const [modal, setModal] = createSignal<{ open: boolean; section: Section }>({
    open: false,
    section: 'quick',
  });
  const openModal = (section: Section = 'quick') => setModal({ open: true, section });
  const closeModal = () => setModal({ open: false, section: 'quick' });

  // Slice-5.1: Settings + Debugger panel visibility.
  const [settingsOpen, setSettingsOpen] = createSignal(false);
  const [debugOpen, setDebugOpen] = createSignal(false);
  // Slice-5.2: per-receiver DSP controls panel visibility.
  const [dspControlsOpen, setDspControlsOpen] = createSignal(false);
  // The active receiver's dsp_params, learned from metadata frames (slice-5.2).
  const [activeDspParams, setActiveDspParams] = createSignal<
    import('../lib/api').DSPParams | undefined
  >(undefined);
  // Slice-151: effective DSP cuts + active denoiser engine (metadata echo).
  const [activeDspCuts, setActiveDspCuts] = createSignal<{ low: number; high: number } | undefined>(undefined);
  const [activeDenoiser, setActiveDenoiser] = createSignal<string>('off');
  // Active receiver's FFT parameters (slice-73), echoed in metadata.
  const [activeFftSize, setActiveFftSize] = createSignal(1024);
  const [activeFftFps, setActiveFftFps] = createSignal(10);
  const [activeAudioCodec, setActiveAudioCodec] = createSignal<'pcm' | 'opus'>('pcm');

  onMount(() => {
    const worker = new SharedWorker(
      new URL('../workers/sdr.shared-worker.ts', import.meta.url),
      { type: 'module', name: 'openwebrx-sdr' },
    );

    port = worker.port;
    port.start();

    // Flight-recorder audio stats: report only when counters change.
    let lastGaps = -1;
    let lastUnderruns = -1;
    const statsTimer = setInterval(() => {
      const st = audioPlayer.getStats();
      if (st.gaps !== lastGaps || st.underruns !== lastUnderruns) {
        lastGaps = st.gaps;
        lastUnderruns = st.underruns;
        reportClientEvent(
          'info',
          'audio-stats',
          `gaps=${st.gaps} underruns=${st.underruns} jitterMs=${st.jitterMs} targetMs=${st.targetLeadMs} profile=${st.profile}`,
        );
      }
    }, 5000);
    onCleanup(() => clearInterval(statsTimer));

    // Re-adopt receivers that still exist on the backend (spawned in a
    // previous page session). Without this, a reload would forget them and
    // the persisted Dockview layout would strip their panels.
    // NOTE: GET /api/receivers returns a BARE array of ReceiverInfo (see
    // api.ts listReceivers) — slice-4 shipped this reading `body.receivers`,
    // which was always undefined (re-adoption never ran; found in slice-4.5).
    void (async () => {
      try {
        const res = await fetch('/api/receivers');
        if (!res.ok) return;
        const list = (await res.json()) as ReceiverInfo[];
        setReceiverInfos(Array.isArray(list) ? list : []);
        for (const r of Array.isArray(list) ? list : []) {
          // Slice-149: clean slate — the server-pre-created test
          // default (rx-default) is NOT re-adopted on boot. Real
          // spawned receivers from a previous page session still
          // are. Test receivers spawn fresh from the Test section.
          if (r.receiver_id === SLICE_1_RECEIVER_ID) continue;
          adoptSpawned(r.receiver_id);
        }
        // Slice-150: share links (?rx=&freq=&mode= from the control
        // panel's Share button) adopt even the test default when
        // explicitly linked, and land on the shared frequency/mode.
        const params = new URLSearchParams(location.search);
        const shareRx = params.get('rx');
        if (shareRx && (list as ReceiverInfo[]).some((r) => r.receiver_id === shareRx)) {
          adoptSpawned(shareRx);
          const shareFreq = Number(params.get('freq'));
          if (Number.isFinite(shareFreq) && shareFreq > 0) {
            const hz = Math.round(shareFreq);
            port?.postMessage({
              type: 'control',
              receiverId: shareRx,
              command: 'setFrequency',
              value: hz,
            });
            setTuning((m) => applyControl(m, shareRx, { frequency: hz }));
          }
          const shareMode = params.get('mode');
          if (shareMode) {
            port?.postMessage({
              type: 'control',
              receiverId: shareRx,
              command: 'setMode',
              value: shareMode,
            });
            setTuning((m) =>
              applyControl(m, shareRx, { mode: shareMode as ReceiverMode }),
            );
          }
        }
      } catch (e) {
        console.warn('[main] failed to re-adopt receivers from the backend', e);
      }
    })();

    // Slice-99: keep connection/source identity fresh for the tuning bar
    // + receiver tabs (3 s poll; server is the truth for stream health).
    const infosTimer = setInterval(async () => {
      try {
        const res = await fetch('/api/receivers');
        if (res.ok) setReceiverInfos((await res.json()) as ReceiverInfo[]);
      } catch {
        /* transient — next poll retries */
      }
    }, 3000);
    onCleanup(() => clearInterval(infosTimer));

    // Default receiver session is created lazily when the first FFT frame
    // arrives (via `receiverRegistry.getOrCreate(msg.receiverId)`).

    port.onmessage = (ev: MessageEvent) => {
      const msg = ev.data;
      if (!msg || typeof msg !== 'object') return;
      switch (msg.type) {
        case 'fft': {
          try {
            const buf = msg.data as ArrayBuffer;
            const frame = parseFFTFrame(buf, msg.receiverId);
            // Get or create the session for this receiver (might be a
            // dynamically-spawned one, not just the default).
            const sess = receiverRegistry.getOrCreate(msg.receiverId);
            sess.ingestFFT(frame);
          } catch (e) {
            console.error('[main] failed to parse FFT frame', e);
          }
          break;
        }
        case 'audio': {
          try {
            const buf = msg.data as ArrayBuffer;
            const frame = parseAudioFrame(buf);
            const sess = receiverRegistry.getOrCreate(msg.receiverId);
            sess.ingestAudio(frame);
            // Slice-4.5: audio follows the ACTIVE receiver — the demodulated
            // stream of every other receiver is ingested into its session
            // (popouts / future mixers can still use it) but not played.
            if (msg.receiverId === tuning().activeId) {
              if (frame.codec === 'opus' && frame.packet) {
                audioPlayer.enqueueOpus(frame.packet, frame.sampleRate, frame.seq);
              } else {
                audioPlayer.enqueue(frame.samples, frame.sampleRate, frame.seq);
              }
            }
          } catch (e) {
            console.error('[main] failed to parse audio frame', e);
          }
          break;
        }
        case 'error': {
          // Slice-141: server-originated error frame (was misrouted
          // as metadata by the worker — now dispatched distinctly).
          console.error(
            `[rx ${msg.receiverId}] server error:`,
            (msg.data as { message?: string })?.message ?? msg.data,
          );
          break;
        }
        case 'metadata': {
          try {
            const env = msg.data as {
              type: string;
              receiverId: string;
              frequency: number;
              mode: string;
              gain?: number | null;
              dspMode?: string;
              source: {
                type: string;
                label: string;
                sampleRate: number;
                endpoint?: string;
                gainRange?: [number, number] | null;
                supportsAgc?: boolean;
              };
            };
            // Slice-141: defensive — a source-less envelope (future
            // partial metadata kinds) must not throw mid-dispatch.
            if (!env.source) {
              console.warn('[main] metadata without source — skipped');
              break;
            }
            const meta: ReceiverMetadata = {
              receiverId: env.receiverId,
              frequency: env.frequency,
              mode: env.mode as ReceiverMetadata['mode'],
              gain: env.gain ?? null,
              dspMode: env.dspMode as DSPMode | undefined,
              fftSize: (env as { fftSize?: number }).fftSize,
              fftFps: (env as { fftFps?: number }).fftFps,
              audioCodec: (env as { audioCodec?: 'pcm' | 'opus' }).audioCodec,
              calibration: (env as { calibration?: ReceiverMetadata['calibration'] }).calibration,
              dspCuts: (env as { dspCuts?: ReceiverMetadata['dspCuts'] }).dspCuts,
              denoiser: (env as { denoiser?: string }).denoiser,
              source: {
                type: env.source.type as ReceiverMetadata['source']['type'],
                label: env.source.label,
                sampleRate: env.source.sampleRate,
                endpoint: env.source.endpoint,
                gainRange: env.source.gainRange ?? null,
                supportsAgc: !!env.source.supportsAgc,
              },
            };
            const sess = receiverRegistry.getOrCreate(env.receiverId);
            sess.ingestMetadata(meta);
            // Slice-4.5: every receiver's tuning is tracked (not just the
            // default's) — the TuningBar shows whichever receiver is active.
            // Slice-4.7: gain + dspMode ride the same metadata frames.
            // Slice-5.2: dspParams (fine-grained DSP controls) ride too.
            const dspParamsRaw = (env as { dspParams?: import('../lib/api').DSPParams }).dspParams;
            setTuning((m) =>
              applyMetadata(m, env.receiverId, {
                frequency: meta.frequency,
                mode: meta.mode,
                gain: meta.gain,
                dspMode: env.dspMode,
                gainRange: env.source.gainRange ?? null,
                supportsAgc: !!env.source.supportsAgc,
              }),
            );
            // Update the active receiver's dsp_params when its metadata lands.
            if (dspParamsRaw && env.receiverId === tuning().activeId) {
              setActiveDspParams(dspParamsRaw);
            }
            if (env.receiverId === tuning().activeId) {
              if (meta.dspCuts) setActiveDspCuts(meta.dspCuts);
              if (meta.denoiser) setActiveDenoiser(meta.denoiser);
            }
            if (env.receiverId === tuning().activeId) {
              const fftSizeRaw = (env as { fftSize?: number }).fftSize;
              const fftFpsRaw = (env as { fftFps?: number }).fftFps;
              if (fftSizeRaw) setActiveFftSize(fftSizeRaw);
              if (fftFpsRaw) setActiveFftFps(fftFpsRaw);
              const codecRaw = (env as { audioCodec?: 'pcm' | 'opus' }).audioCodec;
              if (codecRaw) setActiveAudioCodec(codecRaw);
            }
          } catch (e) {
            console.error('[main] failed to parse metadata', e);
          }
          break;
        }
        case 'decoder': {
          // ADR-003 decoder event (ADS-B aircraft table, message feeds…).
          // The SharedWorker already parsed the JSON envelope.
          try {
            const envelope = msg.data as import('@openwebrx-plus/shared-types').DecoderEventEnvelope;
            const sess = receiverRegistry.getOrCreate(msg.receiverId);
            sess.ingestDecoder(envelope);
          } catch (e) {
            console.error('[main] failed to ingest decoder event', e);
          }
          break;
        }
        case 'open': {
          console.info(`[rx ${msg.receiverId}] WS open`);
          break;
        }
        case 'close': {
          console.info(`[rx ${msg.receiverId}] WS closed`, msg.code, msg.reason);
          break;
        }
        case 'cursor': {
          // Slice-6.3 — cursor state broadcast from another window (popout).
          // The viz that originated the cursor skips its own echo via
          // `sourceVizId === vizId` in attachCrosshair.
          const sess = receiverRegistry.get(msg.receiverId);
          if (sess) {
            sess.ingestRemoteCursor(msg.hz, msg.sourceVizId);
          }
          break;
        }
      }
    };

    // Slice-149: no default subscription at boot (clean slate).
    // Spawned receivers are subscribed + cursor-wired in
    // adoptSpawned below.

    // Slice-4.6: click-to-tune — waterfall/spectrum canvas clicks arrive via
    // the tune bus (viz components have no port access). Tuning the clicked
    // receiver also makes it ACTIVE so the TuningBar + audio follow.
    const unregisterTune = registerTuneHandler((rxId, hz) => {
      port?.postMessage({
        type: 'control',
        receiverId: rxId,
        command: 'setFrequency',
        value: hz,
      });
      setTuning((m) => setActive(applyControl(m, rxId, { frequency: hz }), rxId));
    });
    onCleanup(unregisterTune);

    // Slice-157: aperture-drag DSP patches (filter edges) — make the
    // patched receiver active (so sendSetDSPParams targets it), then
    // forward the patch. sendSetDSPParams is defined below in this
    // scope; by the time a patch arrives it is initialized.
    const unregisterDSP = registerDSPHandler((rxId, patch) => {
      setTuning((m) => setActive(m, rxId));
      sendSetDSPParams(patch);
    });
    onCleanup(unregisterDSP);
  });

  // Control message senders — called by the TuningBar. Slice-4.5: they
  // target the ACTIVE receiver (click a tab to switch), not just rx-default.
  const sendSetFrequency = (hz: number) => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setFrequency',
      value: hz,
    });
    // Optimistic update — the confirming metadata frame lands within ~1/fft_fps.
    setTuning((m) => applyControl(m, rxId, { frequency: hz }));
  };

  const sendSetMode = (newMode: ReceiverMode) => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setMode',
      value: newMode,
    });
    setTuning((m) => applyControl(m, rxId, { mode: newMode }));
  };

  // Slice-4.7: gain — null (auto) serializes as the "auto" wire value.
  const sendSetGain = (db: number | null) => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setGain',
      value: db === null ? 'auto' : db,
    });
    setTuning((m) => applyControl(m, rxId, { gain: db }));
  };

  const sendSetDSPMode = (newDspMode: DSPMode) => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setDSPMode',
      value: newDspMode,
    });
    setTuning((m) => applyControl(m, rxId, { dspMode: newDspMode }));
  };

  // Slice-5.2: send a setDSPParams patch via the SharedWorker. Only the
  // active receiver is edited.
  const sendSetDSPParams = (patch: Partial<import('../lib/api').DSPParams>) => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setDSPParams',
      value: patch,
    });
    // Optimistic local update so the panel reflects the change immediately;
    // the metadata echo will confirm a frame or two later.
    setActiveDspParams((prev) => prev ? { ...prev, ...patch } as import('../lib/api').DSPParams : prev);
  };

  // Slice-73: live FFT size/fps for the active receiver via SharedWorker.
  const sendSetFFTParams = (patch: { fft_size?: number; fft_fps?: number }) => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setFFTParams',
      value: patch,
    });
    if (patch.fft_size) setActiveFftSize(patch.fft_size);
    if (patch.fft_fps) setActiveFftFps(patch.fft_fps);
  };

  // Slice-74: session audio codec (pcm/opus) via the SharedWorker.
  const sendSetAudioCodec = (codec: 'pcm' | 'opus') => {
    const rxId = tuning().activeId;
    port?.postMessage({
      type: 'control',
      receiverId: rxId,
      command: 'setAudioCodec',
      value: codec,
    });
    setActiveAudioCodec(codec);
  };

  // Slice-4.5: select the receiver the TuningBar edits (tab click).
  const selectReceiver = (id: string) => {
    setTuning((m) => setActive(m, id));
  };

  // Adopt a freshly spawned receiver: add its tab, subscribe via the
  // SharedWorker so its FFT/audio frames get routed into a ReceiverSession,
  // and make it the ACTIVE receiver — the user spawned it to use it.
  // (The REST POST itself happened inside AddReceiverModal.)
  const adoptSpawned = (newId: string) => {
    setReceiverIds((prev) => (prev.includes(newId) ? prev : [...prev, newId]));
    port?.postMessage({ type: 'subscribe', receiverId: newId });
    // Slice-6.3 — wire the cursor forward sink so hovering over this
    // receiver's canvas broadcasts to popouts (and vice versa).
    const sess = receiverRegistry.getOrCreate(newId);
    sess.setCursorForward((hz, sourceVizId) => {
      port?.postMessage({ type: 'cursor', receiverId: newId, hz, sourceVizId });
    });
    setTuning((m) => setActive(m, newId));
  };

  const removeReceiver = async (id: string) => {
    // Slice-149: every receiver is removable, including the test
    // default if one was adopted — clean slate means clean slate.
    // Tell the backend to destroy the session.
    try {
      await fetch(`/api/receivers/${id}`, { method: 'DELETE' });
    } catch (e) {
      console.warn('[removeReceiver] REST delete failed', e);
    }
    // Unsubscribe from the SharedWorker (will close the WS if no other
    // subscribers).
    port?.postMessage({ type: 'unsubscribe', receiverId: id });
    // Slice-6.3 — detach the cursor forward sink before destroying.
    const sess = receiverRegistry.get(id);
    if (sess) sess.setCursorForward(null);
    // Drop from the list; if it was active, tuning falls back to the
    // first remaining receiver (or the placeholder id when none —
    // TuningBar hides with zero receivers).
    const remaining = receiverIds().filter((rid) => rid !== id);
    setReceiverIds(remaining);
    setTuning((m) => dropReceiver(m, id, remaining[0] ?? SLICE_1_RECEIVER_ID));
    receiverRegistry.destroy(id);
  };

  return {
    tuning,
    sendSetFrequency,
    sendSetMode,
    sendSetGain,
    sendSetDSPMode,
    selectReceiver,
    audioPlayer,
    receiverIds,
    receiverInfos,
    modal,
    openModal,
    closeModal,
    adoptSpawned,
    removeReceiver,
    settingsOpen,
    setSettingsOpen,
    debugOpen,
    setDebugOpen,
    dspControlsOpen,
    setDspControlsOpen,
    activeDspParams,
    activeDspCuts,
    activeDenoiser,
    sendSetDSPParams,
    activeFftSize,
    activeFftFps,
    sendSetFFTParams,
    activeAudioCodec,
    sendSetAudioCodec,
  };
}

export function MainRoute() {
  const {
    tuning,
    sendSetFrequency,
    sendSetMode,
    sendSetGain,
    sendSetDSPMode,
    selectReceiver,
    audioPlayer,
    receiverIds,
    receiverInfos,
    modal,
    openModal,
    closeModal,
    adoptSpawned,
    removeReceiver,
    settingsOpen,
    setSettingsOpen,
    debugOpen,
    setDebugOpen,
    dspControlsOpen,
    setDspControlsOpen,
    activeDspParams,
    activeDspCuts,
    activeDenoiser,
    sendSetDSPParams,
    activeFftSize,
    activeFftFps,
    sendSetFFTParams,
    activeAudioCodec,
    sendSetAudioCodec,
  } = useSharedWorker();

  // Active receiver's tuning — what the TuningBar shows/edits.
  const active = () => activeTuning(tuning());

  // Escape closes whichever modal is open (settings > debug > DSP > source picker).
  const onKeydown = (e: KeyboardEvent) => {
    if (e.key === 'Escape') {
      if (settingsOpen()) setSettingsOpen(false);
      else if (debugOpen()) setDebugOpen(false);
      else if (dspControlsOpen()) setDspControlsOpen(false);
      else closeModal();
    }
  };
  onMount(() => window.addEventListener('keydown', onKeydown));
  onCleanup(() => window.removeEventListener('keydown', onKeydown));

  return (
    <div class="flex h-screen w-screen flex-col bg-base-900">
      {/* Top bar — title, spawn-receiver button, audio toggle, command palette */}
      <header class="flex h-10 items-center justify-between border-b border-base-800 px-4">
        <div class="flex items-center gap-2">
          <span class="font-mono text-sm font-bold text-cyan-450">OpenWebRX+</span>
          <span class="font-mono text-xs text-base-400">v0.1.0-slice5.1</span>
        </div>
        <div class="flex items-center gap-3">
          {/* Spawn-receiver button — opens the source picker */}
          <button
            type="button"
            class="rounded bg-amber-450/20 px-2 py-0.5 font-mono text-xs text-amber-450 hover:bg-amber-450/30"
            onClick={() => openModal('quick')}
            title="Add a receiver — local hardware, IQ file, remote receiver, or VFO"
          >
            + receiver
          </button>
          {/* Slice-5.1: Settings button */}
          <button
            type="button"
            class="rounded bg-base-800 px-2 py-0.5 font-mono text-xs text-base-200 hover:bg-base-700"
            onClick={() => setSettingsOpen(true)}
            title="Open the Settings panel — display, audio, DSP, sources, decoders, debug"
          >
            ⚙ settings
          </button>
          {/* Slice-5.1: Debugger button */}
          <button
            type="button"
            class="rounded bg-base-800 px-2 py-0.5 font-mono text-xs text-base-200 hover:bg-base-700"
            onClick={() => setDebugOpen(true)}
            title="Open the Debugger — captured logs + errors, with filters + export"
          >
            🐛 debug
          </button>
          {/* Slice-5.2: per-receiver DSP controls button */}
          <button
            type="button"
            class="rounded bg-emerald-450/20 px-2 py-0.5 font-mono text-xs text-emerald-450 hover:bg-emerald-450/30"
            onClick={() => setDspControlsOpen(true)}
            title="Open the per-receiver DSP controls — bandpass width, AGC, squelch, notch (experimental), noise blanker (experimental)"
          >
            🌡 DSP
          </button>
          {/* Audio toggle */}
          <button
            type="button"
            class="rounded bg-base-800 px-2 py-0.5 font-mono text-xs text-base-200 hover:bg-base-700"
            onClick={() => audioPlayer.toggleMute()}
            title={audioPlayer.muted() ? 'Click to enable audio' : 'Audio is live — click to mute'}
          >
            {audioPlayer.muted() ? '🔇 muted' : '🔊 live'}
          </button>
          {/* Volume slider */}
          <input
            type="range"
            min={0}
            max={1}
            step={0.01}
            value={audioPlayer.volume()}
            onInput={(e) => audioPlayer.setVolume(Number((e.target as HTMLInputElement).value))}
            class="h-1 w-24 cursor-pointer appearance-none rounded-full bg-base-700 accent-cyan-450"
            title="Master volume"
          />
          <span class="font-mono text-xs text-base-400">
            Press <kbd class="rounded bg-base-800 px-1">⌘K</kbd> for command palette
          </span>
        </div>
      </header>

      {/* Tuning bar — edits the ACTIVE receiver (click a receiver tab to
          switch). The chip shows which receiver is on the knob. Row 2 carries
          the gain knob + DSP mode (slice-4.7). Hidden with zero receivers
          (slice-149 clean slate). */}
      <Show when={receiverIds().length > 0}>
      <TuningBar
        receiverLabel={tuning().activeId}
        connection={receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.connection ?? null}
        sourceLabel={receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.source.label}
        sourceEndpoint={receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.source.endpoint}
        sampleRate={receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.sample_rate ?? 250_000}
        sourceType={receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.source.type ?? ''}
        frequency={active().frequency}
        mode={active().mode}
        gain={active().gain}
        gainRange={active().gainRange}
        supportsAgc={active().supportsAgc}
        dspMode={active().dspMode}
        onSetFrequency={sendSetFrequency}
        onSetMode={sendSetMode}
        onSetGain={sendSetGain}
        onSetDSPMode={sendSetDSPMode}
      />
      </Show>

      {/* Receiver tabs — click to select the active receiver (tuning +
          audio); each chip shows the receiver's tuned frequency. */}
      <Show when={receiverIds().length > 1}>
        <div class="flex h-7 items-center gap-1 border-b border-base-800 bg-base-850 px-2 font-mono text-[11px]">
          <For each={receiverIds()}>
            {(rid) => (
              <span
                class={`flex items-center rounded px-2 py-0.5 ${
                  rid === tuning().activeId
                    ? 'bg-amber-450/20 text-amber-450 ring-1 ring-amber-450/50'
                    : 'bg-base-800 text-base-300 hover:bg-base-700'
                }`}
                title={
                  rid === tuning().activeId
                    ? 'Active receiver — the tuning bar + audio follow it'
                    : 'Click to make this the active receiver (tuning + audio)'
                }
              >
                <Show when={receiverInfos().find((r) => r.receiver_id === rid)}>
                  {(info) => (
                    <span
                      class={`mr-1 inline-block h-1.5 w-1.5 rounded-full ${connectionDotClass(info().connection?.state)}`}
                      title={`${info().source.label}${info().connection?.error ? ` — ${info().connection!.error}` : ''}`}
                    />
                  )}
                </Show>
                <button
                  type="button"
                  class="cursor-pointer"
                  onClick={() => selectReceiver(rid)}
                >
                  {tabLabel(rid, tuning().tunings[rid], TUNING_DEFAULTS)}
                </button>
                <button
                  type="button"
                  class="ml-1 text-cyan-450 hover:text-cyan-350"
                  onClick={() => openModal('vfo')}
                  title={`Spawn a VFO sub-receiver on top of ${rid}`}
                >
                  +vfo
                </button>
                <button
                  type="button"
                  class="ml-1 text-rose-450 hover:text-rose-350"
                  onClick={() => void removeReceiver(rid)}
                  title="Destroy this receiver"
                >
                  ×
                </button>
              </span>
            )}
          </For>
        </div>
      </Show>

      {/* Main workspace — slice-150: persistent control column (when a
          receiver is open) beside the dockable workspace. */}
      <div class="flex min-h-0 flex-1">
        <Show when={receiverIds().length > 0}>
          <ControlPanel
            receiverId={tuning().activeId}
            receiverIds={receiverIds()}
            frequency={active().frequency}
            mode={active().mode}
            dspMode={active().dspMode}
            dspParams={activeDspParams()}
            dspCuts={activeDspCuts()}
            denoiser={activeDenoiser()}
            rnnoiseOn={audioPlayer.clientDenoiseEnabled()}
            onToggleRNNoise={async () => {
              if (audioPlayer.clientDenoiseEnabled()) {
                audioPlayer.disableClientDenoise();
                return true;
              }
              return audioPlayer.enableClientDenoise();
            }}
            connectionState={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.connection
                ?.state ?? null
            }
            connectionDetail={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.connection
                ?.detail ?? null
            }
            reconnect={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.connection
                ?.reconnect ?? null
            }
            sourceLabel={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.source
                .label ?? ''
            }
            sourceEndpoint={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.source
                .endpoint ?? null
            }
            sampleRate={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)
                ?.sample_rate ?? 250_000
            }
            sourceType={
              receiverInfos().find((r) => r.receiver_id === tuning().activeId)?.source
                .type ?? ''
            }
            volume={audioPlayer.volume()}
            muted={audioPlayer.muted()}
            onSetFrequency={sendSetFrequency}
            onSetMode={sendSetMode}
            onSetDSPMode={sendSetDSPMode}
            onPatchDSP={sendSetDSPParams}
            onSetVolume={(v) => audioPlayer.setVolume(v)}
            onToggleMute={() => audioPlayer.toggleMute()}
            onSelectReceiver={selectReceiver}
          />
        </Show>
        <main class="min-w-0 flex-1 overflow-hidden">
          <WorkspaceManager receiverIds={receiverIds} onRemoveReceiver={removeReceiver} />
        </main>
      </div>

      {/* Source picker — quick connect / catalog / remote directory / VFO */}
      <Show when={modal().open}>
        <AddReceiverModal
          onClose={closeModal}
          onSpawned={adoptSpawned}
          onReuse={(id) => {
            selectReceiver(id);
            closeModal();
          }}
          initialSection={modal().section}
        />
      </Show>

      {/* Slice-5.1: Settings panel */}
      <Show when={settingsOpen()}>
        <SettingsPanel onClose={() => setSettingsOpen(false)} />
      </Show>

      {/* Slice-5.1: Debugger panel */}
      <Show when={debugOpen()}>
        <DebugPanel onClose={() => setDebugOpen(false)} />
      </Show>

      {/* Slice-5.2: per-receiver DSP controls panel */}
      <Show when={dspControlsOpen()}>
        <DSPControls
          receiverId={tuning().activeId}
          dspParams={activeDspParams()}
          onPatch={sendSetDSPParams}
          fftSize={activeFftSize()}
          fftFps={activeFftFps()}
          onFFTParams={sendSetFFTParams}
          audioCodec={activeAudioCodec()}
          onAudioCodec={sendSetAudioCodec}
          onClose={() => setDspControlsOpen(false)}
        />
      </Show>
    </div>
  );
}
