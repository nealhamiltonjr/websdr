/** Auto-ranging display levels for FFT renderers (slice-131/132, revised 145).
 *
 *  Reference clients (TRXdeck/KiwiSDR UI) auto-scale the spectrum/
 *  waterfall dB window to the actual signal levels ("Auto" scale).
 *  A fixed −100..−20 dB window crushes contrast when a source's
 *  noise floor sits far from mid-scale.
 *
 *  Slice-145: anchor the window on the MEDIAN (noise level) at 15%
 *  of the range. The slice-132 floor anchor (p5−6, width ≥45 dB)
 *  put the median at ~38% whenever the noise spread was wide
 *  (single-frame FFT bins: p5 sits 11–19 dB below the median) —
 *  the noise texture filled the colormap as a flat teal wash,
 *  visible on Kiwi-class sources once slice-144 removed the
 *  server-side bin shift. Width comes from the p5..p99 spread
 *  clamped to [45, 90] dB, EMA glide 0.08/frame.
 *
 *  Slice-147 (TRXdeck comparison): 15% was still too high and
 *  45 dB too wide — the noise grain stayed visible across the
 *  whole fall and voice-level signals (+10–15 dB over the median)
 *  sat at dim teal (~40% LUT). Median now anchors at 8% and the
 *  width clamp tightens to [35, 80] dB: the lower noise tail
 *  clamps near-black, +15 dB signals land at ~50% LUT and strong
 *  carriers saturate bright — the reference-client look.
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
    const median = sorted[Math.floor(0.5 * (n - 1))];
    const p99 = sorted[Math.floor(0.99 * (n - 1))];
    // Median-anchored (slice-145, tightened 147): width from the
    // p5..p99 spread (+8 dB headroom, clamped [35, 80]), window
    // placed so the median — the noise level — sits at 8%.
    const width = Math.max(35, Math.min(80, p99 + 8 - (p5 - 6)));
    const tMin = median - 0.08 * width;
    const tMax = tMin + width;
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
