/** Frequency formatting honoring the persisted freq_display_unit setting.
 *
 *  'mhz' (default) is the historical auto-scaling display (GHz/MHz/kHz/Hz
 *  by magnitude). 'hz' / 'khz' pin the unit explicitly. Used by the
 *  TuningBar readout; directory listings keep the auto formatter in
 *  lib/api.ts.
 */

export type FreqDisplayUnit = 'hz' | 'khz' | 'mhz';

export function formatHz(hz: number, unit: FreqDisplayUnit = 'mhz'): string {
  if (unit === 'hz') return `${Math.round(hz)} Hz`;
  if (unit === 'khz') return `${(hz / 1e3).toFixed(3)} kHz`;
  if (hz >= 1_000_000_000) return `${(hz / 1e9).toFixed(6)} GHz`;
  if (hz >= 1_000_000) return `${(hz / 1e6).toFixed(4)} MHz`;
  if (hz >= 1_000) return `${(hz / 1e3).toFixed(3)} kHz`;
  return `${hz.toFixed(0)} Hz`;
}
