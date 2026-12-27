import { describe, expect, it } from 'vitest';
import { fracAt, prepareRow, project } from './spectrum3dMath';

describe('prepareRow', () => {
  const bins = [-100, -100, -100, -55, -100, -100, -100, -100];

  it('keeps a one-bin signal when decimating', () => {
    const row = prepareRow(bins, 4, 48);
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
