/** Move waterfall history sideways after a retune. */

/** Fill value for columns that have no data yet. */
export const EMPTY_DB = -200;

/** Shift every row by `dx` bins (positive = right), filling the gap. */
export function shiftRows(history: Float32Array, binCount: number, dx: number): void {
  if (dx === 0) return;
  for (let off = 0; off + binCount <= history.length; off += binCount) {
    const row = history.subarray(off, off + binCount);
    if (Math.abs(dx) >= binCount) {
      row.fill(EMPTY_DB);
    } else if (dx > 0) {
      row.copyWithin(dx, 0);
      row.fill(EMPTY_DB, 0, dx);
    } else {
      row.copyWithin(0, -dx);
      row.fill(EMPTY_DB, binCount + dx);
    }
  }
}
