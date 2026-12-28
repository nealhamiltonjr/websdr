/** ControlPanel — persistent left configuration column (slice-150).
 *
 *  TRXdeck-style always-visible controls for the ACTIVE receiver:
 *  digit readout + step tune, band buttons, mode grid, filter
 *  presets, AGC, interference (NB / NR / notch / squelch), audio
 *  (volume, mute, IQ record), bookmarks and share links. Every
 *  control is wired to the same APIs the TuningBar/DSP modal use
 *  (setFrequency/setMode/setDSPMode/setDSPParams + recordings REST);
 *  nothing here is decorative — AGC speed buttons beyond on/off
 *  map to the boolean the server exposes today.
 */

import {
  createEffect,
  createSignal,
  onCleanup,
  For,
  Show,
  type JSX,
} from 'solid-js';
import type { DSPMode, ReceiverMode } from '@openwebrx-plus/shared-types';
import { api, type DSPParams } from '../lib/api';
import { BAND_PRESETS, parseFreqHz } from './TuningBar';
import { tuneSliderBounds } from './tuningControls';
import {
  DECODER_BUTTONS,
  DEMOD_MODES,
  FILTER_PRESETS,
  WHEEL_STEP_OPTIONS,
  addBookmark,
  currentFilterWidth,
  filterWidthToCuts,
  formatFreqDigits,
  getStoredWheelStepHz,
  loadBookmarks,
  modeDefaultWidthHz,
  saveBookmarks,
  setStoredWheelStepHz,
  type Bookmark,
} from '../lib/controlPanelModel';
import { formatHz } from '../lib/formatFreq';
import { workspaceContext } from './WorkspaceManager';

export interface ControlPanelProps {
  receiverId: string;
  receiverIds: readonly string[];
  frequency: number;
  mode: ReceiverMode;
  dspMode: DSPMode;
  dspParams: DSPParams | undefined;
  /** Effective server cuts (slice-151 metadata echo), if landed. */
  dspCuts?: { low: number; high: number };
  /** Active server denoiser engine name (slice-151 metadata echo). */
  denoiser?: string;
  /** Browser RNNoise state + toggle (slice-153; resolves false when
   *  the WASM module is unavailable in this browser/build). */
  rnnoiseOn?: boolean;
  onToggleRNNoise?: () => Promise<boolean>;
  connectionState: string | null;
  /** Slice-161: server-composed explanation (stage/retry/errors). */
  connectionDetail?: string | null;
  reconnect?: { attempt: number; next_in_s: number } | null;
  sourceLabel: string;
  sourceEndpoint: string | null;
  sampleRate: number;
  sourceType: string;
  volume: number;
  muted: boolean;
  onSetFrequency: (hz: number) => void;
  onSetMode: (m: ReceiverMode) => void;
  onSetDSPMode: (m: DSPMode) => void;
  onPatchDSP: (patch: Partial<DSPParams>) => void;
  onSetVolume: (v: number) => void;
  onToggleMute: () => void;
  onSelectReceiver: (id: string) => void;
}

const btn =
  'rounded bg-base-800 px-2 py-1.5 font-mono text-[11px] text-base-200 hover:bg-base-700';
const btnActive =
  'rounded bg-amber-450/25 px-2 py-1.5 font-mono text-[11px] text-amber-450 ring-1 ring-amber-450/60';

function Section(props: {
  title: string;
  right?: string;
  children: JSX.Element;
}): JSX.Element {
  return (
    <details open class="border-b border-base-800 px-3 py-2">
      <summary class="flex cursor-pointer items-center justify-between font-mono text-[10px] uppercase tracking-widest text-base-400">
        <span>
          <span class="text-amber-450">▾</span> {props.title}
        </span>
        <Show when={props.right}>
          <span class="normal-case tracking-normal text-base-300">{props.right}</span>
        </Show>
      </summary>
      <div class="mt-2 space-y-2">{props.children}</div>
    </details>
  );
}

export function ControlPanel(props: ControlPanelProps): JSX.Element {
  const [freqText, setFreqText] = createSignal(formatHz(props.frequency, 'mhz'));
  const [wheelStep, setWheelStep] = createSignal<number>(getStoredWheelStepHz() ?? 0);
  const [recording, setRecording] = createSignal(false);
  const [recordError, setRecordError] = createSignal('');
  const [bookmarks, setBookmarks] = createSignal<Bookmark[]>(loadBookmarks());
  const [copied, setCopied] = createSignal(false);
  const [rnnoiseError, setRnnoiseError] = createSignal('');
  const [attachedDecoders, setAttachedDecoders] = createSignal<string[]>([]);
  const [decoderError, setDecoderError] = createSignal('');

  // Slice-154: attached-decoder state for THIS receiver (polled;
  // the server is truth — attach/detach may come from other panels).
  const refreshDecoders = async (rx: string) => {
    try {
      const list = await api.listReceiverDecoders(rx);
      setAttachedDecoders(list.map((d) => d.name));
    } catch {
      /* transient — next poll retries */
    }
  };
  createEffect(() => {
    const rx = props.receiverId;
    void refreshDecoders(rx);
    const t = setInterval(() => void refreshDecoders(rx), 5000);
    onCleanup(() => clearInterval(t));
  });

  const toggleDecoder = async (plugin: string, dialHz?: number, demodMode?: string) => {
    setDecoderError('');
    try {
      if (attachedDecoders().includes(plugin)) {
        await api.detachDecoder(props.receiverId, plugin);
      } else {
        await api.attachDecoder(props.receiverId, plugin);
        if (dialHz) props.onSetFrequency(dialHz);
        if (demodMode) props.onSetMode(demodMode as ReceiverMode);
      }
      await refreshDecoders(props.receiverId);
    } catch (e) {
      setDecoderError(e instanceof Error ? e.message : String(e));
    }
  };

  createEffect(() => {
    setFreqText(formatHz(props.frequency, 'mhz'));
  });

  const applyFreqText = () => {
    const hz = parseFreqHz(freqText());
    if (hz != null && hz > 0) props.onSetFrequency(Math.round(hz));
    else setFreqText(formatHz(props.frequency, 'mhz'));
  };

  const stepHz = () => wheelStep() || 25;
  const nudge = (dir: number) =>
    props.onSetFrequency(Math.max(0, Math.round(props.frequency + dir * stepHz())));

  const bounds = () =>
    tuneSliderBounds(props.frequency, props.sampleRate, props.sourceType);
  const bands = () =>
    BAND_PRESETS.filter((b) => b.freqHz >= bounds().min && b.freqHz <= bounds().max);

  const filterWidth = () => currentFilterWidth(props.dspParams);
  // Slice-152: mode-anchored widths (symmetric cuts were wrong for SSB).
  const applyFilter = (w: number) => props.onPatchDSP(filterWidthToCuts(w, props.mode));
  const hasManualCuts = () =>
    props.dspParams?.low_cut_hz != null || props.dspParams?.high_cut_hz != null;
  const effectiveWidth = () =>
    props.dspCuts
      ? props.dspCuts.high - props.dspCuts.low
      : (filterWidth() ?? modeDefaultWidthHz(props.mode));

  const agcOn = () => props.dspParams?.agc_enabled === true;

  const nrValue = (): 'off' | 'nr1' | 'nr2' =>
    props.dspMode === 'ai' ? 'nr1' : props.dspMode === 'cascade' ? 'nr2' : 'off';
  const setNr = (v: 'off' | 'nr1' | 'nr2') =>
    props.onSetDSPMode(v === 'off' ? 'classic' : v === 'nr1' ? 'ai' : 'cascade');

  const squelch = () => props.dspParams?.squelch_db ?? null;

  const toggleRecord = async () => {
    setRecordError('');
    try {
      if (recording()) {
        await api.stopRecording(props.receiverId);
        setRecording(false);
      } else {
        await api.startRecording(props.receiverId);
        setRecording(true);
      }
    } catch (e) {
      setRecordError(e instanceof Error ? e.message : String(e));
    }
  };

  const saveBookmark = () => {
    const bm: Bookmark = {
      receiverId: props.receiverId,
      frequencyHz: Math.round(props.frequency),
      mode: props.mode,
      label: `${formatHz(props.frequency, 'mhz')} ${props.mode}`,
      savedAt: Date.now(),
    };
    const next = addBookmark(bookmarks(), bm);
    setBookmarks(next);
    saveBookmarks(next);
  };

  const jumpBookmark = (bm: Bookmark) => {
    if (!props.receiverIds.includes(bm.receiverId)) return;
    props.onSelectReceiver(bm.receiverId);
    props.onSetFrequency(bm.frequencyHz);
    props.onSetMode(bm.mode as ReceiverMode);
  };

  const deleteBookmark = (bm: Bookmark) => {
    const next = bookmarks().filter(
      (b) =>
        !(
          b.receiverId === bm.receiverId &&
          b.frequencyHz === bm.frequencyHz &&
          b.mode === bm.mode
        ),
    );
    setBookmarks(next);
    saveBookmarks(next);
  };

  const share = async () => {
    const url = `${location.origin}/app/?rx=${encodeURIComponent(props.receiverId)}&freq=${Math.round(props.frequency)}&mode=${encodeURIComponent(props.mode)}`;
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      /* clipboard unavailable — fall through to the copied hint anyway */
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const dotClass = () =>
    props.connectionState === 'streaming'
      ? 'bg-emerald-400'
      : props.connectionState === 'connecting'
        ? 'bg-amber-400'
        : props.connectionState
          ? 'bg-rose-500'
          : 'bg-slate-500';

  return (
    <aside class="flex w-72 shrink-0 flex-col overflow-y-auto border-r border-base-800 bg-base-900">
      {/* Frequency readout + step tuning */}
      <div class="border-b border-base-800 px-3 py-3">
        <div class="flex items-baseline justify-between">
          <button
            type="button"
            class="rounded bg-base-800 px-2 py-1 font-mono text-sm text-base-200 hover:bg-base-700"
            onClick={() => nudge(-1)}
            title="Step down"
          >
            −
          </button>
          <span class="font-mono text-[26px] leading-none tracking-wide text-amber-450">
            {formatFreqDigits(props.frequency)}
          </span>
          <button
            type="button"
            class="rounded bg-base-800 px-2 py-1 font-mono text-sm text-base-200 hover:bg-base-700"
            onClick={() => nudge(1)}
            title="Step up"
          >
            +
          </button>
        </div>
        <div class="mt-2 flex gap-1.5">
          <input
            class="min-w-0 flex-1 rounded border border-base-700 bg-base-950 px-2 py-1 font-mono text-xs text-base-100 focus:border-cyan-450 focus:outline-none"
            value={freqText()}
            onInput={(e) => setFreqText(e.currentTarget.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') applyFreqText();
            }}
            onBlur={applyFreqText}
            placeholder="kHz or MHz, e.g. 14.205"
            title="Type a frequency (kHz/MHz/Hz) and press Enter"
          />
          <select
            class="rounded border border-base-700 bg-base-950 px-1 py-1 font-mono text-[11px] text-base-100"
            value={String(wheelStep())}
            onChange={(e) => {
              const v = Number(e.currentTarget.value);
              setWheelStep(v);
              setStoredWheelStepHz(v || null);
            }}
            title="Step size for +/− buttons and mouse-wheel fine-tuning (0 = auto by mode)"
          >
            <option value="0">Auto</option>
            <For each={WHEEL_STEP_OPTIONS}>
              {(s) => <option value={String(s)}>{s} Hz</option>}
            </For>
          </select>
        </div>
      </div>

      <Section
        title="Receiver"
        right={props.connectionState ?? undefined}
      >
        <div class="flex items-center gap-2 font-mono text-[11px] text-base-300">
          <span class={`h-2 w-2 rounded-full ${dotClass()}`} />
          <span class="truncate">
            {props.sourceLabel}
            <Show when={props.sourceEndpoint}>
              {' · '}
              {props.sourceEndpoint}
            </Show>
          </span>
        </div>
        <div class="font-mono text-[10px] text-base-500">
          {props.receiverId} · {formatHz(props.sampleRate, 'mhz')} span
        </div>
        <Show when={props.connectionDetail}>
          <div class="break-words font-mono text-[10px] leading-snug text-amber-450/90">
            {props.connectionDetail}
          </div>
        </Show>
        <Show when={props.reconnect}>
          {(rc) => (
            <div class="font-mono text-[10px] text-base-400">
              Reconnecting… attempt {rc().attempt} (next try in{' '}
              {Math.ceil(rc().next_in_s)}s)
            </div>
          )}
        </Show>
        <div class="flex flex-wrap gap-1">
          <For each={bands()}>
            {(b) => (
              <button
                type="button"
                class={
                  Math.abs(props.frequency - b.freqHz) <
                  Math.max(50_000, props.sampleRate * 0.05)
                    ? btnActive
                    : btn
                }
                onClick={() => {
                  props.onSetFrequency(b.freqHz);
                  props.onSetMode(b.mode);
                }}
                title={`${b.label} — ${formatHz(b.freqHz, 'mhz')} ${b.mode}`}
              >
                {b.label}
              </button>
            )}
          </For>
        </div>
      </Section>

      <Section title="Mode">
        <div class="font-mono text-[10px] text-base-500">Demodulator</div>
        <div class="flex flex-wrap gap-1">
          <For each={DEMOD_MODES}>
            {(m) => (
              <button
                type="button"
                class={props.mode === m ? btnActive : btn}
                onClick={() => props.onSetMode(m as ReceiverMode)}
              >
                {m}
              </button>
            )}
          </For>
        </div>
        <div class="font-mono text-[10px] text-base-500">
          Decoders <span class="text-base-600">(attach + tune to dial)</span>
        </div>
        <div class="flex flex-wrap gap-1">
          <For each={DECODER_BUTTONS}>
            {(d) => (
              <button
                type="button"
                class={attachedDecoders().includes(d.plugin) ? btnActive : btn}
                title={
                  attachedDecoders().includes(d.plugin)
                    ? `${d.plugin} attached — click to detach`
                    : `Attach ${d.plugin} decoder${d.dialHz ? ` and tune ${formatHz(d.dialHz, 'mhz')}` : ''}`
                }
                onClick={() => void toggleDecoder(d.plugin, d.dialHz, d.demodMode)}
              >
                {d.label}
              </button>
            )}
          </For>
        </div>
        <Show when={decoderError()}>
          <div class="font-mono text-[10px] text-rose-400">{decoderError()}</div>
        </Show>
      </Section>

      <Section title="Displays">
        <div class="flex flex-wrap gap-1">
          <For
            each={[
              { type: 'waterfall', label: 'Waterfall 2D' },
              { type: 'spectrum', label: 'Spectrum 2D' },
              { type: 'spectrum-3d', label: '3D RF Scope' },
              { type: 'spectrum-3d-cascade', label: '3D Cascade' },
              { type: 'audio-terrain-3d', label: 'Audio Terrain 3D' },
              { type: 'propagation-map', label: 'Propagation Map' },
            ]}
          >
            {(v) => (
              <button
                type="button"
                class={btn}
                onClick={() => workspaceContext.addVizPanel(v.type, props.receiverId)}
                title={`Add a ${v.label} panel for this receiver`}
              >
                + {v.label}
              </button>
            )}
          </For>
        </div>
      </Section>

      <Section
        title="Filter"
        right={`${(effectiveWidth() / 1000).toFixed(1)} kHz${hasManualCuts() ? '' : ' (mode default)'}`}
      >
        <input
          type="range"
          min={300}
          max={6000}
          step={100}
          value={Math.max(300, Math.min(6000, effectiveWidth()))}
          class="w-full accent-amber-450"
          title="Channel filter width — anchored to the mode's passband edge"
          onInput={(e) => applyFilter(Number(e.currentTarget.value))}
        />
        <div class="grid grid-cols-3 gap-1">
          <For each={FILTER_PRESETS}>
            {(w) => (
              <button
                type="button"
                class={filterWidth() === w ? btnActive : btn}
                onClick={() => applyFilter(w)}
              >
                {(w / 1000).toFixed(1)} k
              </button>
            )}
          </For>
          <button
            type="button"
            class={!hasManualCuts() ? btnActive : btn}
            onClick={() => props.onPatchDSP({ low_cut_hz: null, high_cut_hz: null })}
            title="Clear manual cuts — back to the mode profile filter"
          >
            Default
          </button>
        </div>
      </Section>

      <Section title="AGC" right={agcOn() ? 'On' : 'Off'}>
        <div class="grid grid-cols-4 gap-1">
          <button
            type="button"
            class={!agcOn() ? btnActive : btn}
            onClick={() => props.onPatchDSP({ agc_enabled: false })}
          >
            Off
          </button>
          <For each={['Fast', 'Medium', 'Slow']}>
            {(label) => (
              <button
                type="button"
                class={label === 'Medium' && agcOn() ? btnActive : btn}
                onClick={() => props.onPatchDSP({ agc_enabled: true })}
                title="Server exposes AGC on/off today; speed presets arrive with a DSP param"
              >
                {label}
              </button>
            )}
          </For>
        </div>
      </Section>

      <details open class="border-b border-base-800 px-3 py-2">
        <summary class="flex cursor-pointer items-center justify-between font-mono text-[10px] uppercase tracking-widest text-base-400">
          <span>
            <span class="text-amber-450">▾</span> Interference
          </span>
          <span class="normal-case tracking-normal text-base-300">
            {nrValue() === 'off' ? 'NR off' : nrValue().toUpperCase()}
          </span>
        </summary>
        <div class="mt-2 space-y-2.5">
          <label class="flex items-center gap-2 font-mono text-[11px] text-base-200">
            <input
              type="checkbox"
              class="h-3.5 w-3.5 accent-amber-450"
              checked={props.dspParams?.noise_blanker_enabled === true}
              onChange={(e) =>
                props.onPatchDSP({ noise_blanker_enabled: e.currentTarget.checked })
              }
            />
            Noise blanker <span class="text-base-500">(NB)</span>
          </label>
          <div>
            <div class="mb-1 flex items-center justify-between font-mono text-[10px] text-base-400">
              <span>Noise reduction</span>
              <span class="text-base-500">{props.denoiser ?? 'off'}</span>
            </div>
            <div class="grid grid-cols-3 gap-1">
              <For each={['off', 'nr1', 'nr2'] as const}>
                {(v) => (
                  <button
                    type="button"
                    class={nrValue() === v ? btnActive : btn}
                    onClick={() => setNr(v)}
                    title={
                      v === 'off'
                        ? 'Classic conditioning only'
                        : v === 'nr1'
                          ? 'Server AI denoise (spectral subtraction)'
                          : 'Classic conditioning + server AI denoise'
                    }
                  >
                    {v === 'off' ? 'Off' : v.toUpperCase()}
                  </button>
                )}
              </For>
            </div>
          </div>
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono text-[10px] text-base-400">
              Browser denoise (RNNoise)
            </span>
            <button
              type="button"
              class={props.rnnoiseOn ? btnActive : btn}
              title="RNNoise in your browser (runs on the decoded audio, stacks with server AI modes)"
              onClick={async () => {
                setRnnoiseError('');
                const ok = (await props.onToggleRNNoise?.()) ?? false;
                if (!ok && !props.rnnoiseOn) {
                  setRnnoiseError('RNNoise unavailable in this browser/build');
                }
              }}
            >
              {props.rnnoiseOn ? 'RNNoise on' : 'RNNoise off'}
            </button>
          </div>
          <Show when={rnnoiseError()}>
            <div class="font-mono text-[10px] text-rose-400">{rnnoiseError()}</div>
          </Show>
          <label class="flex items-center gap-2 font-mono text-[11px] text-base-200">
            <input
              type="checkbox"
              class="h-3.5 w-3.5 accent-amber-450"
              checked={props.dspParams?.notch_enabled === true}
              onChange={(e) =>
                props.onPatchDSP({ notch_enabled: e.currentTarget.checked })
              }
            />
            Notch
            <span class="text-base-500">
              ({props.dspParams?.notch_freq_hz ?? 1000} Hz — set in DSP panel)
            </span>
          </label>
          <div>
            <div class="mb-1 flex items-center justify-between font-mono text-[10px] text-base-400">
              <span>Squelch</span>
              <span>{squelch() != null ? `${squelch()} dB` : 'off'}</span>
            </div>
            <input
              type="range"
              min={-60}
              max={0}
              step={1}
              value={squelch() ?? -60}
              class="w-full accent-amber-450"
              onInput={(e) => {
                const v = Number(e.currentTarget.value);
                props.onPatchDSP({ squelch_db: v <= -60 ? undefined : v });
              }}
            />
          </div>
        </div>
      </details>

      <Section title="Audio" right={`${Math.round(props.volume * 100)} %`}>
        <input
          type="range"
          min={0}
          max={1}
          step={0.01}
          value={props.volume}
          class="w-full accent-amber-450"
          onInput={(e) => props.onSetVolume(Number(e.currentTarget.value))}
        />
        <div class="grid grid-cols-2 gap-1">
          <button
            type="button"
            class={props.muted ? btnActive : btn}
            onClick={props.onToggleMute}
          >
            {props.muted ? 'Unmute' : 'Mute'}
          </button>
          <button
            type="button"
            class={recording() ? btnActive : btn}
            onClick={() => void toggleRecord()}
            title="Record raw IQ to the server recordings folder"
          >
            {recording() ? '■ Stop IQ rec' : '● Record IQ'}
          </button>
          <button type="button" class={btn} onClick={saveBookmark} title="Save this frequency/mode as a bookmark">
            ★ Bookmark
          </button>
          <button type="button" class={btn} onClick={() => void share()} title="Copy a link that reopens this receiver at this frequency">
            {copied() ? 'Link copied ✓' : 'Share'}
          </button>
        </div>
        <Show when={recordError()}>
          <div class="font-mono text-[10px] text-rose-400">{recordError()}</div>
        </Show>
        <Show when={bookmarks().length > 0}>
          <div class="space-y-1">
            <For each={bookmarks()}>
              {(bm) => (
                <div class="flex items-center gap-1">
                  <button
                    type="button"
                    class="min-w-0 flex-1 truncate rounded bg-base-800 px-2 py-1 text-left font-mono text-[11px] text-base-200 hover:bg-base-700"
                    disabled={!props.receiverIds.includes(bm.receiverId)}
                    title={
                      props.receiverIds.includes(bm.receiverId)
                        ? 'Jump to bookmark'
                        : 'Receiver no longer open'
                    }
                    onClick={() => jumpBookmark(bm)}
                  >
                    {bm.label}
                    <span class="text-base-500"> · {bm.receiverId.slice(0, 12)}</span>
                  </button>
                  <button
                    type="button"
                    class="rounded bg-base-800 px-1.5 py-1 font-mono text-[11px] text-rose-450 hover:bg-base-700"
                    onClick={() => deleteBookmark(bm)}
                    title="Delete bookmark"
                  >
                    ×
                  </button>
                </div>
              )}
            </For>
          </div>
        </Show>
      </Section>

      <div class="mt-auto px-3 py-2 font-mono text-[10px] text-base-500">
        <span class={`mr-1 inline-block h-1.5 w-1.5 rounded-full ${dotClass()}`} />
        {props.connectionState ?? '—'} · {props.sourceLabel}
      </div>
    </aside>
  );
}
