/** Auto-ranging display levels for FFT renderers (slice-131/132).
 *
 *  Reference clients (TRXdeck/KiwiSDR UI) auto-scale the spectrum/
 *  waterfall dB window to the actual signal levels ("Auto" scale).
 *  A fixed −100..−20 dB window crushes contrast when a source's
 *  noise floor sits far from mid-scale. This tracker anchors the
 *  window FLOOR near the noise (p5−6) with ≥45 dB of headroom
 *  (slice-132: symmetric p5/p99 hug put the median mid-scale and
 *  made the noise texture fill the colormap — fuzzy background).
 *  Width clamped to [45, 90] dB, EMA glide 0.08/frame.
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
    // Floor-anchored (slice-132): floor just below noise p5, at
    // least 45 dB of headroom above it, width capped at 90 dB by
    // raising the floor (peaks stay in frame, floor stays low).
    let tMin = p5 - 6;
    const tMax = Math.max(p99 + 8, tMin + 45);
    if (tMax - tMin > 90) {
      tMin = tMax - 90;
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
