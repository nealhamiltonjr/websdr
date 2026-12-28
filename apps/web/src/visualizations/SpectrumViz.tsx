/** SpectrumViz — linear plane (real-time scope).
 *  Freq on X, amplitude on Y, no time axis. Complements the waterfall.
 *
 *  Slice-4.6: crosshair sync (ADR-001 feature 11) — the crosshair is shared
 *  with the waterfall (and any other viz of the same receiver); the hover
 *  chip adds a dB readout at the cursor; click tunes.
 */

import { createEffect, createSignal, onCleanup, onMount } from 'solid-js';
import { TraceAverager, type AveragingMode } from '../lib/averaging';
import { userSettings } from '../lib/userSettingsStore';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { SpectrumRenderer } from '../lib/webgl2/SpectrumRenderer';
import { attachCrosshair } from './crosshair';
import { FULL_VIEW, type ViewWindow } from '../lib/viewWindow';
import { attachViewControl } from './viewControl';
import { getWheelStepHz } from '../lib/controlPanelModel';
import { requestTune } from '../sessions/tuneBus';
import { requestDSPPatch } from '../sessions/dspBus';
import { attachApertureDrag } from './apertureDrag';
import { passbandAround } from './freqAxis';
import { registerViz, type VizProps } from './registry';

export interface SpectrumConfig {
  minDb?: number;
  maxDb?: number;
  colorMap?: 'radio' | 'viridis' | 'turbo' | 'grayscale' | 'jet';
  /** Show peak-hold trace in addition to instantaneous. */
  peakHold?: boolean;
  /** Decay rate of peak-hold trace (0-1, lower = faster decay). */
  peakDecay?: number;
  /** Per-panel trace averaging override (default: persisted setting). */
  averaging?: AveragingMode;
  /** Slice-131: auto-scale the dB window to recent frame levels. */
  autoRange?: boolean;
}

const DEFAULTS: Required<SpectrumConfig> = {
  minDb: -100,
  maxDb: -20,
  colorMap: 'turbo',
  peakHold: true,
  peakDecay: 0.95,
  averaging: 'none',
  autoRange: true,
};

let nextVizId = 1;

function SpectrumViz(props: VizProps): import('solid-js').JSX.Element {
  // Slice-138: visible sub-window (wheel-zoom / shift-drag pan).
  const [viewSignal, setViewSignal] = createSignal<ViewWindow>({ ...FULL_VIEW });
  let canvasRef: HTMLCanvasElement | undefined;
  let chipRef: HTMLDivElement | undefined;
  let renderer: SpectrumRenderer | undefined;

  onMount(() => {
    if (!canvasRef) return;
    const panelCfg = (props.config ?? {}) as SpectrumConfig;
    const disp = userSettings()?.display;
    const cfg = {
      ...DEFAULTS,
      ...(disp
        ? { peakHold: disp.spectrum_show_peak_hold, peakDecay: disp.spectrum_decay_alpha }
        : {}),
      ...panelCfg,
    };
    renderer = new SpectrumRenderer(canvasRef, cfg);
    const averager = new TraceAverager(
      panelCfg.averaging ?? disp?.spectrum_averaging ?? 'none',
      cfg.peakDecay,
    );
    // Live-apply persisted display settings (slice-71).
    createEffect(() => {
      const d = userSettings()?.display;
      if (!d) return;
      averager.setParams(panelCfg.averaging ?? d.spectrum_averaging, d.spectrum_decay_alpha);
      renderer?.setConfig({
        peakHold: panelCfg.peakHold ?? d.spectrum_show_peak_hold,
        peakDecay: panelCfg.peakDecay ?? d.spectrum_decay_alpha,
      });
    });
    const session = receiverRegistry.getOrCreate(props.receiverId);
    const unsub = session.fftStream.subscribe((frame) => {
      const bins = averager.push(frame.bins);
      renderer?.update(bins === frame.bins ? frame : { ...frame, bins });
    });
    const detachCrosshair = chipRef
      ? attachCrosshair({
          canvas: canvasRef,
          chip: chipRef,
          renderer,
          session,
          vizId: `spectrum-${nextVizId++}`,
          formatLevel: (hz) => {
            const db = renderer?.levelAt(hz);
            return db != null ? `${db.toFixed(1)} dB` : null;
          },
          showPassband: () => userSettings()?.display.show_passband_overlay ?? true,
        })
      : null;
    const detachView = attachViewControl(canvasRef, {
      getView: () => viewSignal(),
      setView: (v) => {
        setViewSignal(v);
        renderer?.setViewWindow(v);
      },
      // Slice-149: plain wheel fine-tunes (ctrl+wheel zooms).
      tune: (_frac, steps) => {
        const meta = session.getCurrentMetadata();
        if (!meta) return;
        const hz = Math.max(0, meta.frequency + steps * getWheelStepHz(meta.mode));
        requestTune(props.receiverId, Math.round(hz));
      },
    });
    // Slice-157: draggable passband aperture (move = retune,
    // edges = filter width). Slice-163: optimistic local rect
    // while dragging (server echo lags), cleared shortly after.
    const [apertureOverride, setApertureOverride] = createSignal<{
      lo: number;
      hi: number;
    } | null>(null);
    let overrideTimer: ReturnType<typeof setTimeout> | undefined;
    const detachAperture = attachApertureDrag(canvasRef, {
      getAxis: () => renderer?.getAxis() ?? null,
      getPassband: () => {
        const ov = apertureOverride();
        if (ov) return [ov.lo, ov.hi] as const;
        if (!(userSettings()?.display.show_passband_overlay ?? true)) return null;
        const meta = session.getCurrentMetadata();
        if (!meta) return null;
        return meta.dspCuts
          ? ([meta.frequency + meta.dspCuts.low, meta.frequency + meta.dspCuts.high] as const)
          : passbandAround(meta.mode, meta.frequency);
      },
      getTunedHz: () => session.getCurrentMetadata()?.frequency ?? null,
      getMode: () => session.getCurrentMetadata()?.mode,
      onTune: (hz) => requestTune(props.receiverId, hz),
      onCuts: (lo, hi) => {
        const f = session.getCurrentMetadata()?.frequency;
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
      unsub();
      detachCrosshair?.();
      detachView();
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
    </div>
  );
}

registerViz({
  type: 'spectrum',
  displayName: 'Spectrum',
  icon: 'activity',
  defaultWidth: 800,
  defaultHeight: 200,
  minWidth: 480,
  minHeight: 120,
  live: true,
  component: SpectrumViz,
});

export default SpectrumViz;
