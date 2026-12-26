import { describe, expect, it } from 'vitest';
import { EMPTY_DB as E, shiftRows } from './historyShift';

const run = (dx: number) => {
  const h = Float32Array.from([1, 2, 3, 4, 5, 6, 7, 8]);
  shiftRows(h, 4, dx);
  return Array.from(h);
};

describe('shiftRows', () => {
  it('moves right and left', () => {
    expect(run(1)).toEqual([E, 1, 2, 3, E, 5, 6, 7]);
    expect(run(-1)).toEqual([2, 3, 4, E, 6, 7, 8, E]);
  });

  it('clears rows when the jump exceeds the span', () => {
    expect(run(-9)).toEqual(Array(8).fill(E));
  });
});
