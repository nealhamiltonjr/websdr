// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  aggregateSpots,
  cellRadius,
  spotFromEnvelope,
  spotFeatures,
} from './spotsHeat';
import type { DecoderEventEnvelope } from '@openwebrx-plus/shared-types';

function env(decoder: string, event: Record<string, unknown>): DecoderEventEnvelope {
  return {
    type: 'decoder',
    decoder,
    receiverId: 'rx-test',
    event: { kind: 'spot', ...event },
  } as DecoderEventEnvelope;
}

describe('spotsHeat (slice-139)', () => {
  it('extracts wspr grid spots', () => {
    const p = spotFromEnvelope(env('wspr', { grid: 'JO22', ts: 100 }));
    expect(p).toEqual({ grid: 'JO22', ts: 100 });
  });

  it('extracts ft8 grid_locator (6-char folds to 4)', () => {
    const p = spotFromEnvelope(env('ft8', { grid_locator: 'IO91wm' }));
    expect(p?.grid).toBe('IO91');
    expect(typeof p?.ts).toBe('number');
  });

  it('rejects other decoders, missing grids, reports', () => {
    expect(spotFromEnvelope(env('cw', { grid: 'JO22' }))).toBeNull();
    expect(spotFromEnvelope(env('ft8', { grid_locator: null }))).toBeNull();
    expect(spotFromEnvelope(env('ft8', { grid_locator: '-12' }))).toBeNull();
    expect(spotFromEnvelope(env('wspr', { ts: 1 }))).toBeNull();
  });

  it('aggregates counts per cell with latest ts', () => {
    const cells = aggregateSpots([
      { grid: 'JO22', ts: 10 },
      { grid: 'JO22', ts: 30 },
      { grid: 'IO91', ts: 20 },
    ]);
    expect(cells).toHaveLength(2);
    expect(cells[0]).toMatchObject({ grid: 'JO22', count: 2, lastSeen: 30 });
    expect(cells[1]).toMatchObject({ grid: 'IO91', count: 1 });
  });

  it('radius grows with count but is capped; features carry props', () => {
    expect(cellRadius(1)).toBe(8);
    expect(cellRadius(10000)).toBe(26);
    const feats = spotFeatures([{ grid: 'JO22', lat: 52.5, lon: 5, count: 4, lastSeen: 1 }]);
    expect(feats[0].geometry.coordinates).toEqual([5, 52.5]);
    expect(feats[0].properties).toMatchObject({ grid: 'JO22', count: 4 });
  });
});
