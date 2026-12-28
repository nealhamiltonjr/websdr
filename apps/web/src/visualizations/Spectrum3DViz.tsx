/** 3D RF spectrum scope, in the style of a transceiver's 3D band scope.
 *  Uses the same FFT frames as the 2D spectrum, so it works with any source. */

import { createSignal, onCleanup, onMount, For, Show } from 'solid-js';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { requestTune } from '../sessions/tuneBus';
import {
  Spectrum3DRenderer,
  type Spectrum3DStyle,
} from '../lib/webgl2/Spectrum3DRenderer';
import { userSettings } from '../lib/userSettingsStore';
import {
  FALL_TRANS,
  fracAt,
  fracAtFall,
  project,
  projectFall,
} from '../lib/webgl2/spectrum3dMath';
import { fractionAtFreq, freqAtFraction, inSpan, passbandAround, type FreqAxis } from './freqAxis';
import { registerViz, type VizProps } from './registry';

export interface Spectrum3DConfig {
  /** Per-panel style override (slice-162); default: user setting. */
  style?: Spectrum3DStyle;
}

const STYLE_LABELS: Record<Spectrum3DStyle, string> = {
  fall: 'Fall-through',
  tail: 'Tail',
  classic: 'Classic',
  cascade: 'Cascade',
};

function Spectrum3DViz(props: VizProps): import('solid-js').JSX.Element {
  let glCanvas: HTMLCanvasElement | undefined;
  let overlay: HTMLCanvasElement | undefined;
  let rendererRef: Spectrum3DRenderer | undefined;
  const [failed, setFailed] = createSignal('');
  // Slice-162: style = panel config > user setting > 'fall'.
  const panelCfg = (props.config ?? {}) as Spectrum3DConfig;
  const [styleSignal, setStyleSignal] = createSignal<Spectrum3DStyle>(
    panelCfg.style ?? userSettings()?.display.scope3d_style ?? 'fall',
  );
  const applyStyle = (s: Spectrum3DStyle) => {
    setStyleSignal(s);
    rendererRef?.setStyle(s);
  };

  onMount(() => {
    if (!glCanvas || !overlay) return;
    let renderer: Spectrum3DRenderer;
    try {
      renderer = new Spectrum3DRenderer(glCanvas);
      renderer.setStyle(styleSignal());
      rendererRef = renderer;
    } catch (e) {
      console.warn('[Spectrum3DViz]', e);
      setFailed(String(e));
      return;
    }
    const session = receiverRegistry.getOrCreate(props.receiverId);
    let axis: FreqAxis | null = null;

    // VFO marker, passband and frequency labels, drawn in the same perspective.
    const drawOverlay = () => {
      const ctx = overlay!.getContext('2d');
      if (!ctx || !axis) return;
      const dpr = window.devicePixelRatio || 1;
      const w = overlay!.clientWidth;
      const h = overlay!.clientHeight;
      overlay!.width = Math.floor(w * dpr);
      overlay!.height = Math.floor(h * dpr);
      ctx.scale(dpr, dpr);
      // Slice-164: fall style uses its own projection (back→front→fall).
      const sty = styleSignal();
      const proj = sty === 'fall' ? projectFall : project;
      const at = (frac: number, depth: number) => {
        const p = proj(frac, depth);
        return [((p.x + 1) / 2) * w, ((1 - p.y) / 2) * h] as const;
      };
      const meta = session.getCurrentMetadata();
      const tuned = meta?.frequency;
      const stations =
        sty === 'fall' ? [0, FALL_TRANS, 1] : sty === 'classic' ? [0, 1] : [0, 0.62];
      if (tuned !== undefined && inSpan(axis, tuned)) {
        const [lo, hi] = meta?.dspCuts
          ? ([tuned + meta.dspCuts.low, tuned + meta.dspCuts.high] as const)
          : passbandAround(meta?.mode, tuned);
        const l = fractionAtFreq(axis, lo);
        const r = fractionAtFreq(axis, hi);
        ctx.beginPath();
        ctx.moveTo(...at(l, stations[0]));
        for (const d of stations) ctx.lineTo(...at(l, d));
        for (const d of [...stations].reverse()) ctx.lineTo(...at(r, d));
        ctx.closePath();
        ctx.fillStyle = 'rgba(255,170,40,0.14)';
        ctx.fill();
        const tf = fractionAtFreq(axis, tuned);
        ctx.beginPath();
        ctx.moveTo(...at(tf, stations[0]));
        for (const d of stations) ctx.lineTo(...at(tf, d));
        ctx.strokeStyle = 'rgba(255,170,40,0.85)';
        ctx.stroke();
      }
      ctx.fillStyle = '#8fa3bf';
      ctx.font = '10px monospace';
      ctx.textAlign = 'center';
      const labelDepth = sty === 'fall' ? FALL_TRANS : 0;
      for (const frac of [0.1, 0.3, 0.5, 0.7, 0.9]) {
        const [x, y] = at(frac, labelDepth);
        ctx.fillText((freqAtFraction(axis, frac) / 1e6).toFixed(4), x, Math.min(h - 2, y + 11));
      }
    };

    const push = (f: { bins: Float32Array; centerFreq: number; sampleRate: number }) => {
      axis = { centerHz: f.centerFreq, sampleRateHz: f.sampleRate };
      renderer.push(f.bins, f.centerFreq, f.sampleRate);
    };
    session.getFftHistory().slice(-96).forEach(push);
    drawOverlay();
    const unsub = session.fftStream.subscribe((f) => {
      push(f);
      drawOverlay();
    });

    const onClick = (e: MouseEvent) => {
      if (!axis) return;
      const box = overlay!.getBoundingClientRect();
      const nx = ((e.clientX - box.left) / box.width) * 2 - 1;
      const ny = 1 - ((e.clientY - box.top) / box.height) * 2;
      const frac =
        styleSignal() === 'fall' ? fracAtFall(nx, ny) : fracAt(nx, ny);
      if (frac !== null) requestTune(props.receiverId, Math.round(freqAtFraction(axis, frac)));
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      // Affects new rows: wheel up = more gain.
      renderer.spanDb = Math.max(20, Math.min(80, renderer.spanDb + (e.deltaY < 0 ? -3 : 3)));
    };
    overlay.addEventListener('click', onClick);
    overlay.addEventListener('wheel', onWheel, { passive: false });
    const ro = new ResizeObserver(() => {
      renderer.schedule();
      drawOverlay();
    });
    ro.observe(overlay);

    onCleanup(() => {
      unsub();
      ro.disconnect();
      overlay?.removeEventListener('click', onClick);
      overlay?.removeEventListener('wheel', onWheel);
      renderer.dispose();
    });
  });

  return (
    <div class="relative h-full w-full overflow-hidden bg-base-950">
      <canvas ref={glCanvas} class="absolute inset-0 h-full w-full" />
      <canvas
        ref={overlay}
        class="absolute inset-0 h-full w-full cursor-crosshair"
        title="Click: tune · Wheel: gain"
      />
      {/* Slice-162: style quick-switch (fall-through / tail / classic). */}
      <div class="absolute right-1.5 top-1.5 z-10 flex gap-0.5">
        <For each={Object.entries(STYLE_LABELS) as [Spectrum3DStyle, string][]}>
          {([value, label]) => (
            <button
              type="button"
              class={`rounded px-1.5 py-0.5 font-mono text-[9px] ${
                styleSignal() === value
                  ? 'bg-amber-450/30 text-amber-450 ring-1 ring-amber-450/60'
                  : 'bg-base-800/80 text-base-300 hover:bg-base-700'
              }`}
              title={`3D scope style: ${label}`}
              onClick={() => applyStyle(value)}
            >
              {label}
            </button>
          )}
        </For>
      </div>
      <Show when={failed()}>
        <div class="absolute inset-0 flex items-center justify-center p-2 font-mono text-xs text-rose-300">
          3D scope unavailable: {failed()}
        </div>
      </Show>
    </div>
  );
}

registerViz({
  type: 'spectrum-3d',
  displayName: '3D RF Scope',
  icon: 'box',
  defaultWidth: 800,
  defaultHeight: 320,
  minWidth: 420,
  minHeight: 200,
  live: true,
  component: Spectrum3DViz,
});
