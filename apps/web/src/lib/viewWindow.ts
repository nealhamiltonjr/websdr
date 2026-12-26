/** Scope view window (slice-138, sdroxide/Thetis panadapter borrow).
 *
 *  A view window is a sub-range of the full FFT span expressed as
 *  fractions [lo, hi] of the span (0 = left edge / lowest frequency).
 *  Wheel-zoom around the cursor and drag-pan operate on it; renderers
 *  map it to a shader uniform / vertex remap, and crosshair + bandplan
 *  derive the visible axis from it. Pure functions, unit-tested.
 */

import type { FreqAxis } from '../visualizations/freqAxis';

export interface ViewWindow {
  lo: number;
  hi: number;
}

export const FULL_VIEW: ViewWindow = { lo: 0, hi: 1 };

/** Narrowest zoom (~500×). */
export const MIN_VIEW_FRAC = 0.002;

export function isFullView(v: ViewWindow): boolean {
  return v.lo <= 0 && v.hi >= 1;
}

/** Clamp a candidate window into [0, 1] preserving width where possible. */
export function clampView(v: ViewWindow): ViewWindow {
  let width = v.hi - v.lo;
  if (!Number.isFinite(width) || width < MIN_VIEW_FRAC) width = MIN_VIEW_FRAC;
  if (width > 1) width = 1;
  let lo = v.lo;
  if (lo < 0) lo = 0;
  if (lo > 1 - width) lo = 1 - width;
  return { lo, hi: lo + width };
}

/** Zoom by `factor` (>1 in, <1 out) anchored at full-span fraction `frac`. */
export function zoomViewAt(v: ViewWindow, frac: number, factor: number): ViewWindow {
  const width = v.hi - v.lo;
  const anchor = Math.max(0, Math.min(1, frac));
  const newWidth = Math.max(MIN_VIEW_FRAC, Math.min(1, width / factor));
  // Keep the anchored frequency stationary under the cursor.
  const anchorInView = width > 0 ? (anchor - v.lo) / width : 0.5;
  const lo = anchor - anchorInView * newWidth;
  return clampView({ lo, hi: lo + newWidth });
}

/** Shift the window by `delta` full-span fractions (positive → higher freqs). */
export function panViewBy(v: ViewWindow, delta: number): ViewWindow {
  return clampView({ lo: v.lo + delta, hi: v.hi + delta });
}

/** Visible sub-axis for a view window over a full axis. */
export function visibleAxis(axis: FreqAxis, v: ViewWindow): FreqAxis {
  const loHz = axis.centerHz - axis.sampleRateHz / 2 + v.lo * axis.sampleRateHz;
  const hiHz = axis.centerHz - axis.sampleRateHz / 2 + v.hi * axis.sampleRateHz;
  return { centerHz: (loHz + hiHz) / 2, sampleRateHz: hiHz - loHz };
}
