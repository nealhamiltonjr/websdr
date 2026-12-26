/** Pure tuning-control constants + helpers (slice-4.7).
 *
 *  Split out of TuningBar.tsx so they're unit-testable in the node vitest
 *  environment without dragging solid-js/web in (same pattern as
 *  sourceFormModel.ts).
 */

import type { DSPMode } from '@openwebrx-plus/shared-types';

/** ADR-002 DSP modes — all four modes are now LIVE end-to-end (slice-10
 *  flipped the gate). ai/cascade run the in-process AIDenoiser (Stage 2a —
 *  a real spectral-subtraction noise reducer that ships before the
 *  DeepFilterNet Rust module). */
export const DSP_MODE_OPTIONS: {
  value: DSPMode;
  label: string;
  available: boolean;
  hint: string;
}[] = [
  {
    value: 'raw',
    label: 'raw',
    available: true,
    hint: 'Demodulator output unconditioned — no DC block, no WFM de-emphasis, no limiter',
  },
  {
    value: 'classic',
    label: 'classic',
    available: true,
    hint: 'Conditioned audio (default): DC block, WFM de-emphasis, ±1.0 limiter',
  },
  {
    value: 'ai',
    label: 'ai',
    available: true,
    hint: 'AI denoiser (Stage 2a, spectral subtraction) on the raw demod path',
  },
  {
    value: 'cascade',
    label: 'cascade',
    available: true,
    hint: 'cascade: classic conditioning + Stage-2a spectral subtraction (RNNoise client denoise is a separate toggle)',
  },
];

/** Fallback slider bounds when the source advertises no gain range. */
export const DEFAULT_GAIN_RANGE: [number, number] = [0, 49];

/** Frequency-slider bounds for a receiver (slice-125).
 *
 *  KiwiSDR hardware spans 0–30 MHz (slider covers the whole range,
 *  coarse step; fine tuning via waterfall click/drag + numeric input).
 *  Everything else: ±1 capture-span around the current center — the
 *  bounds recenter as the frequency follows, giving infinite-pan VFO
 *  behaviour without a 0–2 GHz slider (which sent literal 98.5 MHz
 *  retunes to a Kiwi in the wild). */
export interface TuneSliderBounds {
  min: number;
  max: number;
  step: number;
}

export function tuneSliderBounds(
  centerHz: number,
  sampleRate: number,
  sourceType: string,
): TuneSliderBounds {
  if (sourceType === 'kiwi') {
    return { min: 0, max: 30_000_000, step: 1000 };
  }
  const span = sampleRate > 0 ? sampleRate : 250_000;
  return {
    min: Math.max(0, centerHz - span),
    max: centerHz + span,
    step: Math.max(1, Math.round(span / 200)),
  };
}

/** Format a gain value for the readout: "+6.0 dB" / "-3.5 dB" / "auto". */
export function formatGainDb(db: number | null): string {
  if (db == null) return 'auto';
  return `${db >= 0 ? '+' : ''}${db.toFixed(1)} dB`;
}
