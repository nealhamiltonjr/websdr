// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { apertureHit, clampApertureCuts, deltaHzForDrag } from './apertureDrag';

describe('apertureHit (slice-157)', () => {
  // Passband 0.4..0.6 of a 1000px canvas.
  it('classifies centre as move', () => {
    expect(apertureHit(0.5, 0.4, 0.6, 1000)).toBe('move');
    expect(apertureHit(0.45, 0.4, 0.6, 1000)).toBe('move');
  });

  it('classifies near-edge as left/right when wide enough', () => {
    expect(apertureHit(0.402, 0.4, 0.6, 1000)).toBe('left');
    expect(apertureHit(0.598, 0.4, 0.6, 1000)).toBe('right');
  });

  it('outside the band is null', () => {
    expect(apertureHit(0.2, 0.4, 0.6, 1000)).toBeNull();
    expect(apertureHit(0.8, 0.4, 0.6, 1000)).toBeNull();
  });

  it('narrow bands fall back to move-only (no edge ambiguity)', () => {
    // 10px wide band on 1000px canvas: edges within tolerance of each
    // other — centre drag still works, edge classification disabled.
    expect(apertureHit(0.505, 0.5, 0.51, 1000)).toBe('move');
    expect(apertureHit(0.2, 0.5, 0.51, 1000)).toBeNull();
  });

  it('press just below the band (at the carrier) still grabs it', () => {
    // USB: carrier at frac 0.5, band starts at 0.50006 (150 Hz up).
    expect(apertureHit(0.5, 0.50006, 0.50119, 1312)).toBe('move');
    expect(apertureHit(0.45, 0.50006, 0.50119, 1312)).toBeNull();
  });
});

describe('deltaHzForDrag (slice-163)', () => {
  it('is pure fraction movement × press-time span (axis-independent)', () => {
    expect(deltaHzForDrag(0.6, 0.5, 29297)).toBeCloseTo(2929.7, 6);
    expect(deltaHzForDrag(0.45, 0.5, 29297)).toBeCloseTo(-1464.85, 6);
    expect(deltaHzForDrag(0.5, 0.5, 29297)).toBe(0);
  });
});

describe('clampApertureCuts (slice-158)', () => {
  const T = 14_205_000;

  it('USB edges cannot cross below the carrier', () => {
    // The reported bug: right edge dragged to carrier-8 Hz.
    expect(clampApertureCuts('USB', T, T - 2850, T - 8)).toEqual([T, T + 300]);
    expect(clampApertureCuts('USB', T, T + 150, T + 2850)).toEqual([T + 150, T + 2850]);
  });

  it('LSB edges cannot cross above the carrier', () => {
    expect(clampApertureCuts('LSB', T, T - 2850, T + 500)).toEqual([T - 2850, T]);
  });

  it('CW keeps its offset window; AM keeps valid ordering', () => {
    expect(clampApertureCuts('CW', T, T - 500, T + 900)).toEqual([T + 100, T + 900]);
    const [lo, hi] = clampApertureCuts('AM', T, T + 100, T + 150);
    expect(hi - lo).toBe(300);
  });
});
