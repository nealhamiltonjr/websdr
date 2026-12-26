// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { blendRow, mapDbToLutIndex } from './WaterfallRenderer';

describe('mapDbToLutIndex (slice-132)', () => {
  it('maps endpoints and midpoint', () => {
    expect(mapDbToLutIndex(-100, -100, 80)).toBe(0);
    expect(mapDbToLutIndex(-60, -100, 80)).toBe(128);
    expect(mapDbToLutIndex(-20, -100, 80)).toBe(255);
  });

  it('clamps outside the range', () => {
    expect(mapDbToLutIndex(-160, -100, 80)).toBe(0);
    expect(mapDbToLutIndex(40, -100, 80)).toBe(255);
  });
});

describe('blendRow (slice-132)', () => {
  it('copies bins verbatim without a previous row', () => {
    const out = new Float32Array(4);
    blendRow(out, 0, new Float32Array([1, 2, 3, 4]), null, 0.6);
    expect(Array.from(out)).toEqual([1, 2, 3, 4]);
  });

  it('blends toward the previous row at (1-alpha)', () => {
    const out = new Float32Array(4);
    const prev = new Float32Array([10, 10, 10, 10]);
    blendRow(out, 0, new Float32Array([0, 10, 20, 30]), prev, 0.6);
    expect(Array.from(out)).toEqual([4, 10, 16, 22]);
  });

  it('respects the output offset', () => {
    const out = new Float32Array(8).fill(-1);
    blendRow(out, 4, new Float32Array([5, 6]), null, 0.5);
    expect(Array.from(out)).toEqual([-1, -1, -1, -1, 5, 6, -1, -1]);
  });
});
