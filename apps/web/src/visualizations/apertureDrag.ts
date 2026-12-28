/** Draggable passband aperture (slice-157, TRXdeck-style).
 *
 *  The spectrum/waterfall passband rectangle is a live control:
 *    - drag inside           → move the carrier (retune)
 *    - drag either edge      → widen/narrow that filter edge
 *  Click-to-tune still works everywhere else (crosshair suppresses
 *  the click that follows a drag). Hit-testing is pure + tested;
 *  the pointer wiring is a thin DOM layer over it.
 */

import { fractionAtFreq, type FreqAxis } from './freqAxis';

export type ApertureHit = 'left' | 'right' | 'move';

const MIN_WIDTH_PX = 24;
const MIN_WIDTH_HZ = 300;
const MAX_EDGE_OFFSET_HZ = 6000;

/** Classify a pointer position (axis fraction) against the passband
 *  [loFrac, hiFrac] on a canvas of `widthPx` pixels.
 *  Slice-163: tolerance scales with canvas width (10–26 px) so
 *  narrow-span apertures stay grabbable. */
export function apertureHit(
  frac: number,
  loFrac: number,
  hiFrac: number,
  widthPx: number,
): ApertureHit | null {
  const tol = Math.max(10, Math.min(26, widthPx * 0.015));
  const x = frac * widthPx;
  const loX = loFrac * widthPx;
  const hiX = hiFrac * widthPx;
  if (hiX - loX > MIN_WIDTH_PX) {
    if (Math.abs(x - loX) <= tol) return 'left';
    if (Math.abs(x - hiX) <= tol) return 'right';
  }
  // Inside, or within tolerance of an edge: the carrier itself sits
  // just BELOW the USB aperture (low cut = carrier+150 Hz), and a
  // press there must still grab the aperture (slice-157 diag).
  if (x >= loX - tol && x <= hiX + tol) return 'move';
  return null;
}

/** Drag delta in Hz from axis-fraction movement (slice-163).
 *  Deltas are computed from the axis captured at press — never from
 *  the live axis, which recentres mid-drag on retuning sources
 *  (that double-counting was the "screws up the offsets" bug). */
export function deltaHzForDrag(fracNow: number, fracStart: number, spanHz: number): number {
  return (fracNow - fracStart) * spanHz;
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
  /** Slice-163: optimistic local edges during a drag (display only,
   *  no server patch) so the rectangle tracks the pointer instead
   *  of lagging the metadata echo. */
  onLocalCuts?: (loHz: number, hiHz: number) => void;
  /** Slice-163: drag ended — host clears its optimistic override
   *  once the server echo has had time to land. */
  onDragEnd?: () => void;
}

export function attachApertureDrag(
  canvas: HTMLCanvasElement,
  host: ApertureHost,
): () => void {
  // Slice-163: all drag math is fraction-space anchored at press —
  // the live axis may recentre mid-drag (Kiwi retunes), and mixing
  // axes corrupted deltas ("screws up the offsets", user report).
  let drag: {
    kind: ApertureHit;
    startFrac: number;
    startSpanHz: number;
    startTuned: number;
    startLoHz: number;
    startHiHz: number;
    loHz: number;
    hiHz: number;
    appliedTuned: number;
    lastDeltaHz: number;
    lastSent: number;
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

  const applyDelta = (d: (typeof drag) & object, deltaHz: number) => {
    if (d.kind === 'move') {
      const newTuned = d.startTuned + deltaHz;
      const applied = newTuned - d.appliedTuned;
      d.appliedTuned = newTuned;
      d.loHz += applied;
      d.hiHz += applied;
      host.onTune(Math.round(newTuned));
      host.onLocalCuts?.(d.loHz, d.hiHz);
    } else if (d.kind === 'left') {
      const rawLo = Math.max(
        d.startTuned - MAX_EDGE_OFFSET_HZ,
        Math.min(d.startLoHz + deltaHz, d.hiHz - MIN_WIDTH_HZ),
      );
      const [lo, hi] = clampApertureCuts(host.getMode?.(), d.startTuned, rawLo, d.hiHz);
      d.loHz = lo;
      d.hiHz = hi;
      host.onCuts(lo, hi);
      host.onLocalCuts?.(lo, hi);
    } else {
      const rawHi = Math.min(
        d.startTuned + MAX_EDGE_OFFSET_HZ,
        Math.max(d.startHiHz + deltaHz, d.loHz + MIN_WIDTH_HZ),
      );
      const [lo, hi] = clampApertureCuts(host.getMode?.(), d.startTuned, d.loHz, rawHi);
      d.loHz = lo;
      d.hiHz = hi;
      host.onCuts(lo, hi);
    }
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
      startFrac: fracAt(ev),
      startSpanHz: axis.sampleRateHz,
      startTuned: tuned,
      startLoHz: pb[0],
      startHiHz: pb[1],
      loHz: pb[0],
      hiHz: pb[1],
      appliedTuned: tuned,
      lastDeltaHz: 0,
      lastSent: 0,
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
      canvas.style.cursor = hit === 'move' ? 'grab' : hit ? 'ew-resize' : '';
      return;
    }
    drag.lastDeltaHz = deltaHzForDrag(fracAt(ev), drag.startFrac, drag.startSpanHz);
    const now = performance.now();
    if (now - drag.lastSent < 80) return;
    drag.lastSent = now;
    applyDelta(drag, drag.lastDeltaHz);
  };

  const onUp = () => {
    if (drag) {
      applyDelta(drag, drag.lastDeltaHz);
      host.onDragEnd?.();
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
