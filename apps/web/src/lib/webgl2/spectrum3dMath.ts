/** Pure maths for the 3D RF spectrum scope: row preparation and the
 *  fixed radio-style perspective shared by the shader and the overlay. */

export const VIEW = { back: 0.38, side: 0.96, base: -0.92, rise: 1.3, height: 0.55, shrink: 0.4 };

/** Turn one FFT frame into `cols` levels (0..255) above its own noise floor.
 *  Peak-decimates so narrow signals survive, and subtracts the row's median
 *  so server AGC pumping cannot stripe the display.
 *  Slice-160: floor at median−1.5 (was −3) so the noise carpet sits
 *  LOW — with spanDb≈30 the surface reads as dark floor + peaks
 *  (sdroxide look) instead of a uniform noisy plateau. */
export function prepareRow(
  bins: ArrayLike<number>,
  cols: number,
  spanDb: number,
  floorOffsetDb = 1.5,
): Uint8Array {
  const n = bins.length;
  const out = new Uint8Array(cols);
  if (n === 0) return out;
  const floor = Float32Array.from(bins).sort()[n >> 1] - floorOffsetDb;
  for (let x = 0; x < cols; x++) {
    const a = Math.floor((x * n) / cols);
    const b = Math.max(a + 1, Math.floor(((x + 1) * n) / cols));
    let peak = -Infinity;
    for (let i = a; i < b && i < n; i++) peak = Math.max(peak, bins[i]);
    out[x] = Math.round(Math.max(0, Math.min(1, (peak - floor) / spanDb)) * 255);
  }
  return out;
}

/** Screen position (clip space) of a point: frac across, depth 0 (front) to 1. */
export function project(frac: number, depth: number, level = 0): { x: number; y: number } {
  return {
    x: (frac * 2 - 1) * (1 - VIEW.back * depth) * VIEW.side,
    y: VIEW.base + VIEW.rise * depth + level * VIEW.height * (1 - VIEW.shrink * depth),
  };
}

/** Inverse of `project` on the floor plane, for click-to-tune. */
export function fracAt(x: number, y: number): number | null {
  const depth = Math.max(0, Math.min(1, (y - VIEW.base) / VIEW.rise));
  const frac = (x / ((1 - VIEW.back * depth) * VIEW.side) + 1) / 2;
  return frac >= 0 && frac <= 1 ? frac : null;
}
