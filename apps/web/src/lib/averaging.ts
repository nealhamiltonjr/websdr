/** Trace averaging for the spectrum scope (slice-71).
 *
 *  Implements the persisted spectrum_averaging setting, which was
 *  previously stored by the Settings panel but never consumed:
 *    - 'none'        → trace passes through untouched
 *    - 'linear'      → mean of the last 4 frames (moving average)
 *    - 'exponential' → EMA per bin: out = decay*prev + (1-decay)*raw,
 *                      decay = spectrum_decay_alpha (0.95 default)
 *  Averaging is done on dB values for simplicity at scope frame rates;
 *  a future precision pass can average in linear power instead.
 */

export type AveragingMode = 'none' | 'linear' | 'exponential';

const LINEAR_WINDOW = 4;

export class TraceAverager {
  private mode: AveragingMode;
  private decay: number;
  private ema: Float32Array | null = null;
  private history: Float32Array[] = [];

  constructor(mode: AveragingMode = 'none', decay = 0.95) {
    this.mode = mode;
    this.decay = decay;
  }

  setParams(mode: AveragingMode, decay: number): void {
    if (mode !== this.mode || decay !== this.decay) {
      this.mode = mode;
      this.decay = decay;
      this.reset();
    }
  }

  reset(): void {
    this.ema = null;
    this.history = [];
  }

  push(bins: Float32Array): Float32Array {
    if (this.mode === 'none') return bins;
    if (this.mode === 'linear') {
      this.history.push(bins);
      if (this.history.length > LINEAR_WINDOW) this.history.shift();
      const out = new Float32Array(bins.length);
      for (const frame of this.history) {
        for (let i = 0; i < bins.length; i++) out[i] += frame[i];
      }
      const n = this.history.length;
      for (let i = 0; i < out.length; i++) out[i] /= n;
      return out;
    }
    // exponential
    if (!this.ema || this.ema.length !== bins.length) {
      this.ema = new Float32Array(bins);
      return this.ema;
    }
    const d = this.decay;
    for (let i = 0; i < bins.length; i++) {
      this.ema[i] = d * this.ema[i] + (1 - d) * bins[i];
    }
    return this.ema;
  }
}
