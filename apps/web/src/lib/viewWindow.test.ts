// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  FULL_VIEW,
  clampView,
  isFullView,
  panViewBy,
  visibleAxis,
  zoomViewAt,
} from './viewWindow';

describe('viewWindow (slice-138)', () => {
  it('zoom in at centre keeps centre anchored', () => {
    const v = zoomViewAt(FULL_VIEW, 0.5, 2);
    expect(v.lo).toBeCloseTo(0.25, 6);
    expect(v.hi).toBeCloseTo(0.75, 6);
  });

  it('zoom at cursor keeps that frequency stationary', () => {
    const v0 = { lo: 0.2, hi: 0.6 };
    const frac = 0.3; // 25% into the view
    const v1 = zoomViewAt(v0, frac, 2);
    expect(v1.hi - v1.lo).toBeCloseTo(0.2, 6);
    expect((frac - v1.lo) / (v1.hi - v1.lo)).toBeCloseTo(0.25, 6);
  });

  it('zoom respects min width and full bounds', () => {
    const v = zoomViewAt(FULL_VIEW, 0.5, 1e9);
    expect(v.hi - v.lo).toBeCloseTo(0.002, 6);
    expect(v.lo).toBeGreaterThanOrEqual(0);
    expect(v.hi).toBeLessThanOrEqual(1);
    expect(isFullView(zoomViewAt(v, 0.5, 1e-9))).toBe(true);
  });

  it('pan shifts and clamps at edges', () => {
    expect(panViewBy({ lo: 0.4, hi: 0.6 }, 0.1)).toEqual({ lo: 0.5, hi: 0.7 });
    const clamped = panViewBy({ lo: 0.4, hi: 0.6 }, 5);
    expect(clamped.hi).toBe(1);
    expect(panViewBy({ lo: 0.4, hi: 0.6 }, -5).lo).toBe(0);
  });

  it('clampView repairs degenerate windows', () => {
    const v = clampView({ lo: 0.5, hi: 0.5 });
    expect(v.hi - v.lo).toBeCloseTo(0.002, 6);
  });

  it('visibleAxis maps fractions onto the full axis', () => {
    const ax = { centerHz: 14_200_000, sampleRateHz: 12_000 };
    const vis = visibleAxis(ax, { lo: 0.25, hi: 0.75 });
    expect(vis.centerHz).toBe(14_200_000);
    expect(vis.sampleRateHz).toBe(6_000);
    const full = visibleAxis(ax, FULL_VIEW);
    expect(full.centerHz).toBe(ax.centerHz);
    expect(full.sampleRateHz).toBe(ax.sampleRateHz);
  });
});
