/** Signal power inside a passband, from FFT bins in dB.
 *
 *  Server FFT bins are unnormalised: a full-scale tone, summed over its
 *  bins, reads 20*log10(fftSize) - 14 dB (measured through FftChain:
 *  Hamming window plus add_db=-10).
 */

/** True for frames whose bins are already dBm (a server waterfall feed). */
export function isDbmFrame(minDb: number, maxDb: number): boolean {
  return minDb === -137 && maxDb === -13;
}

export function fullScaleRefDb(fftSize: number): number {
  return 20 * Math.log10(fftSize) - 14;
}

/** Summed power of the bins between loHz and hiHz, in the bins' dB scale.
 *  Returns null when the passband lies outside the captured span. */
export function bandPowerDb(
  bins: ArrayLike<number>,
  centerHz: number,
  sampleRateHz: number,
  loHz: number,
  hiHz: number,
): number | null {
  const n = bins.length;
  if (n === 0 || sampleRateHz <= 0) return null;
  const binHz = sampleRateHz / n;
  const start = centerHz - sampleRateHz / 2;
  const first = Math.max(0, Math.floor((loHz - start) / binHz));
  const end = Math.min(n, Math.ceil((hiHz - start) / binHz));
  if (end <= first) return null;
  let power = 0;
  for (let i = first; i < end; i++) power += 10 ** (bins[i] / 10);
  return 10 * Math.log10(power);
}
