/** 3D RF spectrum scope, in the style of a transceiver's 3D band scope.
 *  Uses the same FFT frames as the 2D spectrum, so it works with any source. */

import { createSignal, onCleanup, onMount, Show } from 'solid-js';
import { receiverRegistry } from '../sessions/ReceiverSession';
import { requestTune } from '../sessions/tuneBus';
import { Spectrum3DRenderer } from '../lib/webgl2/Spectrum3DRenderer';
import { fracAt, project } from '../lib/webgl2/spectrum3dMath';
import { fractionAtFreq, freqAtFraction, inSpan, passbandAround, type FreqAxis } from './freqAxis';
import { registerViz, type VizProps } from './registry';

function Spectrum3DViz(props: VizProps): import('solid-js').JSX.Element {
  let glCanvas: HTMLCanvasElement | undefined;
  let overlay: HTMLCanvasElement | undefined;
  const [failed, setFailed] = createSignal('');

  onMount(() => {
    if (!glCanvas || !overlay) return;
    let renderer: Spectrum3DRenderer;
    try {
      renderer = new Spectrum3DRenderer(glCanvas);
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
      const at = (frac: number, depth: number) => {
        const p = project(frac, depth);
        return [((p.x + 1) / 2) * w, ((1 - p.y) / 2) * h] as const;
      };
      const meta = session.getCurrentMetadata();
      const tuned = meta?.frequency;
      if (tuned !== undefined && inSpan(axis, tuned)) {
        const [lo, hi] = passbandAround(meta?.mode, tuned);
        const l = fractionAtFreq(axis, lo);
        const r = fractionAtFreq(axis, hi);
        ctx.beginPath();
        ctx.moveTo(...at(l, 0));
        ctx.lineTo(...at(l, 1));
        ctx.lineTo(...at(r, 1));
        ctx.lineTo(...at(r, 0));
        ctx.fillStyle = 'rgba(255,170,40,0.14)';
        ctx.fill();
        ctx.beginPath();
        ctx.moveTo(...at(fractionAtFreq(axis, tuned), 0));
        ctx.lineTo(...at(fractionAtFreq(axis, tuned), 1));
        ctx.strokeStyle = 'rgba(255,170,40,0.85)';
        ctx.stroke();
      }
      ctx.fillStyle = '#8fa3bf';
      ctx.font = '10px monospace';
      ctx.textAlign = 'center';
      for (const frac of [0.1, 0.3, 0.5, 0.7, 0.9]) {
        const [x, y] = at(frac, 0);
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
      const frac = fracAt(
        ((e.clientX - box.left) / box.width) * 2 - 1,
        1 - ((e.clientY - box.top) / box.height) * 2,
      );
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
