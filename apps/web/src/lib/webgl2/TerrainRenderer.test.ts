// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { buildTerrainGeometry } from './TerrainRenderer';

describe('buildTerrainGeometry (slice-133)', () => {
  it('flat grid → unit heights at mid-range, up normals', () => {
    const data = new Float32Array(3 * 3).fill(-50);
    const g = buildTerrainGeometry(data, 3, 3, -100, 0);
    expect(g.positions.length).toBe(27);
    expect(g.heights[4]).toBeCloseTo(0.5, 6); // (-50 - -100)/100
    expect(g.normals[4 * 3 + 1]).toBeCloseTo(1, 6);
    expect(g.normals[4 * 3]).toBeCloseTo(0, 6);
    expect(g.normals[4 * 3 + 2]).toBeCloseTo(0, 6);
  });

  it('centre peak → max height at centre, normals tilt away', () => {
    const data = new Float32Array(9).fill(-100);
    data[4] = 0;
    const g = buildTerrainGeometry(data, 3, 3, -100, 0);
    expect(g.heights[4]).toBe(1);
    expect(g.heights[0]).toBe(0);
    // Normal at centre stays up (symmetric), neighbour tilts.
    expect(Math.abs(g.normals[4 * 3])).toBeLessThan(1e-6);
    expect(g.normals[3 * 3]).not.toBeCloseTo(0, 3); // corner normal tilts
  });

  it('clamps out-of-range dB to [0,1] heights', () => {
    const data = new Float32Array([-200, 50, -100, 0]);
    const g = buildTerrainGeometry(data, 2, 2, -100, 0);
    expect(Array.from(g.heights)).toEqual([0, 1, 0, 1]);
  });

  it('newest row (last) sits at front z=+1, oldest at z=−1', () => {
    const data = new Float32Array(6).fill(-50);
    const g = buildTerrainGeometry(data, 2, 3, -100, 0);
    expect(g.positions[0 * 3 + 2]).toBe(-1); // row 0 oldest → back
    expect(g.positions[4 * 3 + 2]).toBe(1); // row 2 newest → front
  });
});
