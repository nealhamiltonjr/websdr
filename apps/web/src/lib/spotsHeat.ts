/** Propagation spot aggregation (slice-139, sdroxide heat-map borrow).
 *
 *  Folds WSPR/FT8 decoder events into 4-char Maidenhead cells with
 *  spot counts for the propagation map. Colour follows volume
 *  (WSPR v1 SNR is a placeholder 0.0 and FT8 v1 reports none —
 *  count is the honest signal we have today).
 */

import type { DecoderEventEnvelope } from '@openwebrx-plus/shared-types';
import { gridCell4, gridToLatLon } from './maidenhead';

export interface SpotCell {
  grid: string;
  lat: number;
  lon: number;
  count: number;
  lastSeen: number;
}

export interface SpotPoint {
  grid: string;
  ts: number;
}

/** Extract a (grid, ts) spot from a decoder envelope, or null.
 *  Accepts wspr `grid` and ft8 `grid_locator` payloads. */
export function spotFromEnvelope(env: DecoderEventEnvelope): SpotPoint | null {
  if (env.decoder !== 'wspr' && env.decoder !== 'ft8') return null;
  const ev = env.event as Record<string, unknown>;
  const raw =
    (typeof ev.grid === 'string' ? ev.grid : null) ??
    (typeof ev.grid_locator === 'string' ? ev.grid_locator : null);
  if (!raw) return null;
  const grid = gridCell4(raw);
  if (!grid) return null;
  const ts =
    typeof ev.ts === 'number' && Number.isFinite(ev.ts) ? ev.ts : Date.now() / 1000;
  return { grid, ts };
}

/** Aggregate spot points into map cells (latest ts wins per cell). */
export function aggregateSpots(points: readonly SpotPoint[]): SpotCell[] {
  const byGrid = new Map<string, SpotCell>();
  for (const p of points) {
    const ll = gridToLatLon(p.grid);
    if (!ll) continue;
    const cur = byGrid.get(p.grid);
    if (cur) {
      cur.count += 1;
      cur.lastSeen = Math.max(cur.lastSeen, p.ts);
    } else {
      byGrid.set(p.grid, {
        grid: p.grid,
        lat: ll.lat,
        lon: ll.lon,
        count: 1,
        lastSeen: p.ts,
      });
    }
  }
  return [...byGrid.values()].sort((a, b) => b.count - a.count);
}

/** Circle radius (px at paint time) for a cell count. */
export function cellRadius(count: number): number {
  return Math.min(26, 5 + Math.sqrt(Math.max(0, count)) * 3);
}

/** GeoJSON features for the heat layer. */
export function spotFeatures(cells: readonly SpotCell[]) {
  return cells.map((c) => ({
    type: 'Feature' as const,
    geometry: { type: 'Point' as const, coordinates: [c.lon, c.lat] },
    properties: {
      grid: c.grid,
      count: c.count,
      radius: cellRadius(c.count),
    },
  }));
}
