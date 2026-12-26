// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { BAND_SEGMENTS, placeSegments } from './bandplan';

describe('BAND_SEGMENTS (slice-136)', () => {
  it('are sorted, non-overlapping, and labelled', () => {
    for (let i = 0; i < BAND_SEGMENTS.length; i++) {
      const s = BAND_SEGMENTS[i];
      expect(s.hiHz).toBeGreaterThan(s.loHz);
      expect(s.label.length).toBeGreaterThan(0);
      if (i > 0) expect(s.loHz).toBeGreaterThanOrEqual(BAND_SEGMENTS[i - 1].hiHz);
    }
  });
});

describe('placeSegments', () => {
  it('clips to the visible window', () => {
    const placed = placeSegments(BAND_SEGMENTS, 7_000_000, 7_300_000);
    expect(placed).toHaveLength(1);
    expect(placed[0].label).toBe('40m');
    expect(placed[0].leftFrac).toBeCloseTo(0, 6);
    expect(placed[0].widthFrac).toBeCloseTo(1, 6);
  });

  it('partial overlap yields fractional placement', () => {
    const placed = placeSegments(BAND_SEGMENTS, 13_900_000, 14_200_000);
    expect(placed.map((p) => p.label)).toEqual(['20m']);
    expect(placed[0].leftFrac).toBeCloseTo(100_000 / 300_000, 6);
    expect(placed[0].widthFrac).toBeCloseTo(200_000 / 300_000, 6);
  });

  it('empty window → empty result', () => {
    expect(placeSegments(BAND_SEGMENTS, 100, 50)).toEqual([]);
    expect(placeSegments(BAND_SEGMENTS, 90_000_000, 95_000_000).map((p) => p.label)).toEqual([
      'FM BC',
    ]);
  });
});
