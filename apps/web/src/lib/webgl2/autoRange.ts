/** Auto-ranging display levels for FFT renderers (slice-131).
 *
 *  Reference clients (TRXdeck/KiwiSDR UI) auto-scale the spectrum/
 *  waterfall dB window to the actual signal levels ("Auto" scale).
 *  A fixed −100..−20 dB window crushes contrast when a source's
 *  noise floor sits far from mid-scale. This tracker glides the
 *  window toward [p5−4, p99+4] of recent frames, width-clamped to
 *  [30, 90] dB so it neither strobes nor zooms to nothing.
 */

export interface DbRange {
  minDb: number;
  maxDb: number;
}

export class AutoRanger {
  private range: DbRange;
  private ready = false;

  constructor(fallbackMin: number, fallbackMax: number) {
    this.range = { minDb: fallbackMin, maxDb: fallbackMax };
  }

  /** Current (smoothed) range. */
  current(): DbRange {
    return this.range;
  }

  /** Fold one frame's bins in; returns the smoothed range to display. */
  update(bins: ArrayLike<number>): DbRange {
    const n = bins.length;
    if (n === 0) return this.range;
    const sorted = Float32Array.from(bins as ArrayLike<number>).sort();
    const p5 = sorted[Math.floor(0.05 * (n - 1))];
    const p99 = sorted[Math.floor(0.99 * (n - 1))];
    let tMin = p5 - 4;
    let tMax = p99 + 4;
    // Width clamp: expand narrow windows around the midpoint,
    // shrink over-wide ones symmetrically.
    const width = tMax - tMin;
    if (width < 30) {
      const mid = (tMin + tMax) / 2;
      tMin = mid - 15;
      tMax = mid + 15;
    } else if (width > 90) {
      const mid = (tMin + tMax) / 2;
      tMin = mid - 45;
      tMax = mid + 45;
    }
    if (!this.ready) {
      this.range = { minDb: tMin, maxDb: tMax };
      this.ready = true;
    } else {
      const k = 0.08;
      this.range = {
        minDb: this.range.minDb + (tMin - this.range.minDb) * k,
        maxDb: this.range.maxDb + (tMax - this.range.maxDb) * k,
      };
    }
    return this.range;
  }
}
