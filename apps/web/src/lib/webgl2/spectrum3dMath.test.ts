import { describe, expect, it } from 'vitest';
import {
  FALL_SEAM_Y,
  FALL_TRANS,
  fracAt,
  fracAtFall,
  prepareRow,
  project,
  projectFall,
} from './spectrum3dMath';

describe('prepareRow', () => {
  const bins = [-100, -100, -100, -55, -100, -100, -100, -100];

  it('keeps a one-bin signal when decimating', () => {
    // Floor = median-1.5 (slice-160): peak (46.5 dB over floor) saturates at span 45.
    const row = prepareRow(bins, 4, 45);
    expect(row[1]).toBe(255);
    expect(row[0]).toBeLessThan(20);
  });

  it('ignores a level change across the whole row', () => {
    const louder = bins.map((v) => v + 20);
    expect(prepareRow(louder, 4, 48)).toEqual(prepareRow(bins, 4, 48));
  });
});

describe('perspective', () => {
  it('round-trips floor points at any depth', () => {
    for (const depth of [0, 0.5, 1]) {
      const p = project(0.8, depth);
      expect(fracAt(p.x, p.y)).toBeCloseTo(0.8, 6);
    }
  });

  it('rejects clicks beside the floor', () => {
    expect(fracAt(0.99, 0.3)).toBeNull();
  });
});

describe('fall-through projection (slice-164)', () => {
  it('newest (depth 0) sits at the back-top, front/seam at TRANS', () => {
    expect(projectFall(0.5, 0).y).toBeCloseTo(0.38, 6);
    expect(projectFall(0.5, FALL_TRANS).y).toBeCloseTo(FALL_SEAM_Y, 6);
    expect(projectFall(0.5, 1).y).toBeCloseTo(-1, 6);
  });

  it('round-trips fracAtFall in both zones', () => {
    for (const [frac, depth] of [
      [0.2, 0.1],
      [0.8, 0.3],
      [0.3, 0.7],
      [0.9, 0.95],
    ] as const) {
      const p = projectFall(frac, depth);
      expect(fracAtFall(p.x, p.y)).toBeCloseTo(frac, 6);
    }
    expect(fracAtFall(0.99, 0.3)).toBeNull();
  });
});
