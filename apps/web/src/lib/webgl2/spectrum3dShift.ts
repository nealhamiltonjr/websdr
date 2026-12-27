/** Shift every row of an 8-bit history by `dx` columns, clearing the gap. */
export function shiftColumns(history: Uint8Array, cols: number, dx: number): void {
  for (let off = 0; off < history.length; off += cols) {
    const row = history.subarray(off, off + cols);
    if (Math.abs(dx) >= cols) row.fill(0);
    else if (dx > 0) {
      row.copyWithin(dx, 0);
      row.fill(0, 0, dx);
    } else if (dx < 0) {
      row.copyWithin(0, -dx);
      row.fill(0, cols + dx);
    }
  }
}
