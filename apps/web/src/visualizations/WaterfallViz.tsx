/** WaterfallViz — time × freq × intensity scrolling waterfall.
 *  WebGL2-powered via WaterfallRenderer. Subscribes to fftStream.
 *
 *  Slice-4.6: crosshair sync (ADR-001 feature 11) — hover moves a shared
 *  crosshair across every linked viz of the same receiver; click tunes.
 *
 *  Slice-11: OffscreenCanvas + Web Worker thread-off. When the browser
 *  supports `canvas.transferControlToOffscreen()`, the FFT feed + render
 *  loop move to a dedicated Worker (render-worker.ts) so the main thread
 *  only pays the cost of one postMessage per frame. Falls back to the
 *  main-thread WaterfallRenderer when OffscreenCanvas is missing (Safari
 *  iOS, jsdom) — the API is identical to keep the fallback transparent.
 */

import { createMemo, onCleanup, onMount, Show, createSignal, For } from 'solid-js';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { userSettings } from '../lib/userSettingsStore';
import { WaterfallRenderer } from '../lib/webgl2/WaterfallRenderer';
import { reportClientEvent } from '../lib/debugBeacon';
import type { VizOverlays } from '../lib/webgl2/overlay';
import { attachCrosshair } from './crosshair';
import type { FreqAxis } from './freqAxis';
import { getWheelStepHz } from '../lib/controlPanelModel';
import { requestDSPPatch } from '../sessions/dspBus';
import { attachApertureDrag } from './apertureDrag';
import { passbandAround } from './freqAxis';
import { requestTune } from '../sessions/tuneBus';
import { BAND_SEGMENTS, placeSegments } from '../lib/bandplan';
import {
  FULL_VIEW,
  visibleAxis,
  type ViewWindow,
} from '../lib/viewWindow';
import { attachViewControl } from './viewControl';
import { registerViz, type VizProps } from './registry';

export interface WaterfallConfig {
  minDb?: number;
  maxDb?: number;
  colorMap?: 'radio' | 'viridis' | 'turbo' | 'grayscale' | 'jet';
  historyRows?: number; // height of the scrolling history texture
  /** Slice-131: auto-scale the dB window to recent frame levels. */
  autoRange?: boolean;
}

const DEFAULTS: Required<WaterfallConfig> = {
  minDb: -100,
  maxDb: -20,
  colorMap: 'radio',
  historyRows: 1024,
  autoRange: true,
};

let nextVizId = 1;

function WaterfallViz(props: VizProps): import('solid-js').JSX.Element {
  // Slice-136: latest frame axis for the bandplan strip.
  const [axisSignal, setAxisSignal] = createSignal<FreqAxis | null>(null);
  // Slice-138: visible sub-window (wheel-zoom / shift-drag pan).
  const [viewSignal, setViewSignal] = createSignal<ViewWindow>({ ...FULL_VIEW });
  const placedSegments = createMemo(() => {
    const ax = axisSignal();
    if (!ax) return [];
    const vis = visibleAxis(ax, viewSignal());
    return placeSegments(
      BAND_SEGMENTS,
      vis.centerHz - vis.sampleRateHz / 2,
      vis.centerHz + vis.sampleRateHz / 2,
    );
  });
  let canvasRef: HTMLCanvasElement | undefined;
  let chipRef: HTMLDivElement | undefined;
  let renderer: WaterfallRenderer | undefined;
  // Worker state — when present, the worker hosts the renderer and we
  // only forward FFT frames + lifecycle commands via postMessage.
  let worker: Worker | undefined;
  // Track whether the worker accepted the OffscreenCanvas transfer.
  // Browsers without OffscreenCanvas support fall back to main-thread.
  const [usingWorker, setUsingWorker] = createSignal(false);

  onMount(() => {
    if (!canvasRef) return;
    const panelCfg = (props.config ?? {}) as WaterfallConfig;
    const disp = userSettings()?.display;
    // Persisted colormap sits under per-panel config (applied at mount;
    // live colormap switching recreates the panel — documented in SDK).
    const cfg = {
      ...DEFAULTS,
      ...(disp ? { colorMap: disp.waterfall_colormap } : {}),
      ...panelCfg,
    };

    // Slice-11: prefer the worker when the canvas can be transferred
    // (OffscreenCanvas support + Worker module construction succeed).
    const canTransfer = typeof canvasRef.transferControlToOffscreen === 'function';
    if (canTransfer) {
      try {
        const offscreen = canvasRef.transferControlToOffscreen();
        worker = new Worker(
          new URL('../workers/render-worker.ts', import.meta.url),
          { type: 'module', name: 'openwebrx-render' },
        );
        worker.postMessage(
          { kind: 'init', canvas: offscreen, config: cfg },
          [offscreen],
        );
        // Slice-107: worker crashes land in the flight recorder too
        // (they don't reach window.onerror on their own).
        worker.onerror = (ev) => {
          reportClientEvent(
            'error',
            'worker.render',
            ev.message || 'render worker error',
          );
        };
      } catch (e) {
        // Worker construction can fail in environments without ESM worker
        // support; fall back to main-thread WaterfallRenderer.
        console.warn('[WaterfallViz] render worker init failed, falling back to main thread', e);
        worker = undefined;
      }
    }

    if (worker) {
      setUsingWorker(true);
      // Slice-143 (external review): the worker can't see layout, so
      // send it the real pixel size — previously nothing ever posted
      // 'resize' and dockview panel drags stretched the worker canvas.
      const ro = new ResizeObserver(() => {
        const dpr = window.devicePixelRatio || 1;
        const width = Math.floor(canvasRef!.clientWidth * dpr);
        const height = Math.floor(canvasRef!.clientHeight * dpr);
        if (width > 0 && height > 0) {
          worker?.postMessage({ kind: 'resize', width, height });
        }
      });
      ro.observe(canvasRef);
      onCleanup(() => ro.disconnect());
      // Worker path: forward FFT frames as transferable Float32Arrays.
      const session = receiverRegistry.getOrCreate(props.receiverId);
      // Latest axis for the crosshair lookup (mirrors what the worker-side
      // WaterfallRenderer derives from the same frames).
      let lastAxis: FreqAxis | null = null;
      const unsub = session.fftStream.subscribe((frame) => {
        lastAxis = { centerHz: frame.centerFreq, sampleRateHz: frame.sampleRate };
        setAxisSignal(lastAxis);
        // Copy the bins into a transferable buffer — the source Float32Array
        // is owned by the session and may be reused after we return.
        const bins = frame.bins.slice(0);
        worker?.postMessage(
          {
            kind: 'fft',
            bins,
            centerFreq: frame.centerFreq,
            sampleRate: frame.sampleRate,
          },
          [bins.buffer],
        );
      });
      // Slice-135: hydrate from the session frame ring so remounts
      // (tab switches) restore history instead of regrowing from 0.
      const hist = session.getFftHistory();
      if (hist.length > 0) {
        worker?.postMessage({ kind: 'hydrate', frames: [...hist] });
      }
      onCleanup(() => {
        unsub();
        worker?.postMessage({ kind: 'dispose' });
        worker?.terminate();
        worker = undefined;
      });
      // Crosshair sync stays main-thread (mouse → Hz math + chip), but
      // overlay drawing is forwarded into the worker. The stub must
      // implement the full CrosshairRenderer surface: getAxis from the
      // latest frame, setOverlays via postMessage (slice-98 — a bare
      // {getAxis} stub crashed attachCrosshair at mount).
      const detachCrosshair = chipRef
        ? attachCrosshair({
            canvas: canvasRef,
            chip: chipRef,
            renderer: {
              getAxis: () =>
                lastAxis ? visibleAxis(lastAxis, viewSignal()) : null,
              setOverlays: (ov: VizOverlays) =>
                worker?.postMessage({ kind: 'overlays', overlays: ov }),
            } as unknown as WaterfallRenderer,
            session,
            vizId: `waterfall-${nextVizId++}`,
            showPassband: () => userSettings()?.display.show_passband_overlay ?? true,
          })
        : null;
      onCleanup(() => detachCrosshair?.());
    } else {
      // Main-thread path (original slice-1 behavior).
      renderer = new WaterfallRenderer(canvasRef, cfg);
      const session = receiverRegistry.getOrCreate(props.receiverId);
      const unsub = session.fftStream.subscribe((frame) => {
        setAxisSignal({ centerHz: frame.centerFreq, sampleRateHz: frame.sampleRate });
        renderer?.pushFrame(frame);
      });
      // Slice-135: hydrate history from the session ring (see worker path).
      renderer.hydrate([...session.getFftHistory()]);
      const detachCrosshair = chipRef
        ? attachCrosshair({
            canvas: canvasRef,
            chip: chipRef,
            renderer,
            session,
            vizId: `waterfall-${nextVizId++}`,
            showPassband: () => userSettings()?.display.show_passband_overlay ?? true,
          })
        : null;
      onCleanup(() => {
        unsub();
        detachCrosshair?.();
      });
    }

    // Slice-138: zoom/pan gestures on the canvas (both render paths —
    // DOM events still fire on the placeholder canvas in worker mode).
    const applyView = (v: ViewWindow) => {
      setViewSignal(v);
      renderer?.setViewWindow(v);
      worker?.postMessage({ kind: 'view', lo: v.lo, hi: v.hi });
    };
    const detachView = attachViewControl(canvasRef, {
      getView: () => viewSignal(),
      setView: applyView,
      // Slice-149: plain wheel fine-tunes the current frequency by
      // mode-sized steps (ctrl+wheel still zooms).
      tune: (_frac, steps) => {
        const sess = receiverRegistry.getOrCreate(props.receiverId);
        const meta = sess.getCurrentMetadata();
        if (!meta) return;
        const hz = Math.max(0, meta.frequency + steps * getWheelStepHz(meta.mode));
        requestTune(props.receiverId, Math.round(hz));
      },
    });
    onCleanup(() => detachView());
    // Slice-157: draggable passband aperture (move = retune,
    // edges = filter width), same host shape as the spectrum.
    // Slice-163: optimistic local rect while dragging.
    const [apertureOverride, setApertureOverride] = createSignal<{
      lo: number;
      hi: number;
    } | null>(null);
    let overrideTimer: ReturnType<typeof setTimeout> | undefined;
    const detachAperture = attachApertureDrag(canvasRef, {
      getAxis: () => {
        const ax = axisSignal();
        return ax ? visibleAxis(ax, viewSignal()) : null;
      },
      getPassband: () => {
        const ov = apertureOverride();
        if (ov) return [ov.lo, ov.hi] as const;
        if (!(userSettings()?.display.show_passband_overlay ?? true)) return null;
        const meta = receiverRegistry
          .getOrCreate(props.receiverId)
          .getCurrentMetadata();
        if (!meta) return null;
        return meta.dspCuts
          ? ([meta.frequency + meta.dspCuts.low, meta.frequency + meta.dspCuts.high] as const)
          : passbandAround(meta.mode, meta.frequency);
      },
      getTunedHz: () =>
        receiverRegistry.getOrCreate(props.receiverId).getCurrentMetadata()
          ?.frequency ?? null,
      getMode: () =>
        receiverRegistry.getOrCreate(props.receiverId).getCurrentMetadata()?.mode,
      onTune: (hz) => requestTune(props.receiverId, hz),
      onCuts: (lo, hi) => {
        const f = receiverRegistry
          .getOrCreate(props.receiverId)
          .getCurrentMetadata()?.frequency;
        if (f == null) return;
        requestDSPPatch(props.receiverId, {
          low_cut_hz: Math.round(lo - f),
          high_cut_hz: Math.round(hi - f),
        });
      },
      onLocalCuts: (lo, hi) => setApertureOverride({ lo, hi }),
      onDragEnd: () => {
        clearTimeout(overrideTimer);
        overrideTimer = setTimeout(() => setApertureOverride(null), 800);
      },
    });
    onCleanup(() => {
      detachAperture();
      clearTimeout(overrideTimer);
    });
  });

  onCleanup(() => {
    renderer?.dispose();
    renderer = undefined;
  });

  return (
    <div
      class="relative h-full w-full bg-base-950"
      title="Wheel: fine-tune · Ctrl+wheel: zoom · Shift-drag: pan · Drag passband: tune/resize filter · Double-click: reset view · Click: tune"
    >
      <canvas ref={canvasRef} class="viz-canvas" />
      <div
        ref={chipRef}
        class="pointer-events-none absolute z-10 hidden rounded bg-base-950/90 px-1.5 py-0.5 font-mono text-[10px] leading-tight text-cyan-350 ring-1 ring-cyan-450/40"
        style={{ display: 'none' }}
      />
      <Show when={usingWorker()}>
        <div class="pointer-events-none absolute right-1 top-1 rounded bg-base-950/80 px-1 py-0.5 font-mono text-[9px] text-cyan-350">
          worker
        </div>
      </Show>
      {/* Slice-136: bandplan strip (allocation segments under the fall) */}
      <Show when={placedSegments().length > 0}>
        <div class="pointer-events-none absolute bottom-0 left-0 right-0 h-[14px] overflow-hidden">
          <For each={placedSegments()}>
            {(seg) => (
              <div
                class="absolute top-0 flex h-full items-center justify-center overflow-hidden font-mono text-[9px] leading-none text-white/85"
                style={{
                  left: `${seg.leftFrac * 100}%`,
                  width: `${Math.max(seg.widthFrac * 100, 0.4)}%`,
                  background: seg.color,
                }}
              >
                <Show when={seg.widthFrac > 0.06}>{seg.label}</Show>
              </div>
            )}
          </For>
        </div>
      </Show>
    </div>
  );
}

registerViz({
  type: 'waterfall',
  displayName: 'Waterfall',
  icon: 'waves',
  defaultWidth: 800,
  defaultHeight: 400,
  minWidth: 480,
  minHeight: 240,
  live: true,
  component: WaterfallViz,
});

export default WaterfallViz;
