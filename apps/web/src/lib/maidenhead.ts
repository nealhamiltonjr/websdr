/** Maidenhead grid locator → lat/lon (slice-139, propagation map).
 *
 *  4-char locator (field + square) is the heat-map cell; 6-char
 *  (sub-square) grids are folded to their 4-char cell by callers.
 *  Returns the cell centre. Pure + unit-tested.
 */

export interface LatLon {
  lat: number;
  lon: number;
}

/** Normalise a locator to its 4-char cell, or null when invalid. */
export function gridCell4(grid: string): string | null {
  const g = grid.trim().toUpperCase();
  if (g.length < 4) return null;
  const field1 = g[0];
  const field2 = g[1];
  const sq1 = g[2];
  const sq2 = g[3];
  const inRange = (c: string, lo: string, hi: string) => c >= lo && c <= hi;
  if (!inRange(field1, 'A', 'R') || !inRange(field2, 'A', 'R')) return null;
  if (!inRange(sq1, '0', '9') || !inRange(sq2, '0', '9')) return null;
  return g.slice(0, 4);
}

/** Centre lat/lon of a 4-char (or longer) Maidenhead cell. */
export function gridToLatLon(grid: string): LatLon | null {
  const cell = gridCell4(grid);
  if (!cell) return null;
  const lon =
    (cell.charCodeAt(0) - 65) * 20 - 180 + Number(cell[2]) * 2 + 1;
  const lat =
    (cell.charCodeAt(1) - 65) * 10 - 90 + Number(cell[3]) * 1 + 0.5;
  return { lat, lon };
}
