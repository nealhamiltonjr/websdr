/** Draggable passband aperture (slice-157, TRXdeck-style).
 *
 *  The spectrum/waterfall passband rectangle is a live control:
 *    - drag inside           → move the carrier (retune)
 *    - drag either edge      → widen/narrow that filter edge
 *  Click-to-tune still works everywhere else (crosshair suppresses
 *  the click that follows a drag). Hit-testing is pure + tested;
 *  the pointer wiring is a thin DOM layer over it.
 */

import {
  fractionAtFreq,
  freqAtFraction,
  type FreqAxis,
} from './freqAxis';

export type ApertureHit = 'left' | 'right' | 'move';

const EDGE_TOL_PX = 10;
const MIN_WIDTH_PX = 24;
const MIN_WIDTH_HZ = 300;
const MAX_EDGE_OFFSET_HZ = 6000;

/** Classify a pointer position (axis fraction) against the passband
 *  [loFrac, hiFrac] on a canvas of `widthPx` pixels. */
export function apertureHit(
  frac: number,
  loFrac: number,
  hiFrac: number,
  widthPx: number,
): ApertureHit | null {
  const x = frac * widthPx;
  const loX = loFrac * widthPx;
  const hiX = hiFrac * widthPx;
  if (hiX - loX > MIN_WIDTH_PX) {
    if (Math.abs(x - loX) <= EDGE_TOL_PX) return 'left';
    if (Math.abs(x - hiX) <= EDGE_TOL_PX) return 'right';
  }
  // Inside, or within tolerance of an edge: the carrier itself sits
  // just BELOW the USB aperture (low cut = carrier+150 Hz), and a
  // press there must still grab the aperture (slice-157 diag).
  if (x >= loX - EDGE_TOL_PX && x <= hiX + EDGE_TOL_PX) return 'move';
  return null;
}

/** Clamp absolute edges to values meaningful for the mode
 *  (slice-158): USB edges stay at/above the carrier, LSB at/below,
 *  CW in its offset window; minimum width always enforced. Mirrors
 *  the server-side clamp_cuts in dsp/audio.py. */
export function clampApertureCuts(
  mode: string | undefined | null,
  tunedHz: number,
  loHz: number,
  hiHz: number,
): readonly [number, number] {
  const m = (mode ?? '').toUpperCase();
  let lo = loHz;
  let hi = hiHz;
  if (m === 'USB') {
    lo = Math.max(tunedHz, lo);
    hi = Math.max(hi, lo + MIN_WIDTH_HZ);
  } else if (m === 'LSB') {
    hi = Math.min(tunedHz, hi);
    lo = Math.min(lo, hi - MIN_WIDTH_HZ);
  } else if (m === 'CW') {
    lo = Math.max(tunedHz + 100, lo);
    hi = Math.max(hi, lo + 200);
  } else if (hi - lo < MIN_WIDTH_HZ) {
    const mid = (lo + hi) / 2;
    lo = mid - MIN_WIDTH_HZ / 2;
    hi = mid + MIN_WIDTH_HZ / 2;
  }
  return [lo, hi] as const;
}

export interface ApertureHost {
  /** Visible axis (zoom-aware), or null before frames land. */
  getAxis: () => FreqAxis | null;
  /** Current effective passband [loHz, hiHz] absolute, or null. */
  getPassband: () => readonly [number, number] | null;
  /** Currently tuned (carrier) frequency Hz, or null. */
  getTunedHz: () => number | null;
  /** Demod mode label for edge clamping (slice-158). */
  getMode?: () => string | undefined;
  onTune: (hz: number) => void;
  /** New absolute passband edges after an edge drag. */
  onCuts: (loHz: number, hiHz: number) => void;
}

export function attachApertureDrag(
  canvas: HTMLCanvasElement,
  host: ApertureHost,
): () => void {
  let drag: {
    kind: ApertureHit;
    startHz: number;
    startTuned: number;
    loHz: number;
    hiHz: number;
    lastSent: number;
    lastHz: number;
  } | null = null;

  const fracAt = (ev: PointerEvent): number =>
    canvas.clientWidth > 0 ? ev.offsetX / canvas.clientWidth : 0.5;

  const region = (ev: PointerEvent): ApertureHit | null => {
    const axis = host.getAxis();
    const pb = host.getPassband();
    if (!axis || !pb) return null;
    return apertureHit(
      fracAt(ev),
      fractionAtFreq(axis, pb[0]),
      fractionAtFreq(axis, pb[1]),
      canvas.clientWidth || 1,
    );
  };

  const onDown = (ev: PointerEvent) => {
    if (ev.button !== 0) return;
    const hit = region(ev);
    const axis = host.getAxis();
    const pb = host.getPassband();
    const tuned = host.getTunedHz();
    if (!hit || !axis || !pb || tuned == null) return;
    drag = {
      kind: hit,
      startHz: freqAtFraction(axis, fracAt(ev)),
      startTuned: tuned,
      loHz: pb[0],
      hiHz: pb[1],
      lastSent: 0,
      lastHz: freqAtFraction(axis, fracAt(ev)),
    };
    canvas.setPointerCapture?.(ev.pointerId);
    canvas.style.cursor = hit === 'move' ? 'grabbing' : 'ew-resize';
    // NOTE: no preventDefault here — canceling pointerdown would
    // suppress the compatibility mousedown the crosshair uses to
    // detect drag-vs-click (slice-157: the trailing click retuned
    // to the drop point despite suppression).
  };

  const onMove = (ev: PointerEvent) => {
    if (!drag) {
      const hit = region(ev);
      canvas.style.cursor =
        hit === 'move' ? 'grab' : hit ? 'ew-resize' : '';
      return;
    }
    const axis = host.getAxis();
    if (!axis) return;
    const hz = freqAtFraction(axis, fracAt(ev));
    drag.lastHz = hz;
    const now = performance.now();
    if (now - drag.lastSent < 80) return;
    drag.lastSent = now;
    if (drag.kind === 'move') {
      host.onTune(Math.round(drag.startTuned + (hz - drag.startHz)));
    } else if (drag.kind === 'left') {
      const rawLo = Math.max(
        drag.startTuned - MAX_EDGE_OFFSET_HZ,
        Math.min(hz, drag.hiHz - MIN_WIDTH_HZ),
      );
      const [lo, hi] = clampApertureCuts(host.getMode?.(), drag.startTuned, rawLo, drag.hiHz);
      drag.loHz = lo;
      drag.hiHz = hi;
      host.onCuts(lo, hi);
    } else {
      const rawHi = Math.min(
        drag.startTuned + MAX_EDGE_OFFSET_HZ,
        Math.max(hz, drag.loHz + MIN_WIDTH_HZ),
      );
      const [lo, hi] = clampApertureCuts(host.getMode?.(), drag.startTuned, drag.loHz, rawHi);
      drag.loHz = lo;
      drag.hiHz = hi;
      host.onCuts(lo, hi);
    }
  };

  const onUp = () => {
    // Flush the final position so fast drags land exactly.
    if (drag) {
      const hz = drag.lastHz;
      if (drag.kind === 'move') {
        host.onTune(Math.round(drag.startTuned + (hz - drag.startHz)));
      } else if (drag.kind === 'left') {
        const rawLo = Math.max(
          drag.startTuned - MAX_EDGE_OFFSET_HZ,
          Math.min(hz, drag.hiHz - MIN_WIDTH_HZ),
        );
        const [lo, hi] = clampApertureCuts(host.getMode?.(), drag.startTuned, rawLo, drag.hiHz);
        host.onCuts(lo, hi);
      } else {
        const rawHi = Math.min(
          drag.startTuned + MAX_EDGE_OFFSET_HZ,
          Math.max(hz, drag.loHz + MIN_WIDTH_HZ),
        );
        const [lo, hi] = clampApertureCuts(host.getMode?.(), drag.startTuned, drag.loHz, rawHi);
        host.onCuts(lo, hi);
      }
    }
    drag = null;
    canvas.style.cursor = '';
  };

  canvas.addEventListener('pointerdown', onDown);
  canvas.addEventListener('pointermove', onMove);
  canvas.addEventListener('pointerup', onUp);
  canvas.addEventListener('pointercancel', onUp);

  return () => {
    canvas.removeEventListener('pointerdown', onDown);
    canvas.removeEventListener('pointermove', onMove);
    canvas.removeEventListener('pointerup', onUp);
    canvas.removeEventListener('pointercancel', onUp);
  };
}
